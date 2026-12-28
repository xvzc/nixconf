import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { WriteQueue, recordPath } from "./files.ts";
import {
	INBOX_TOOL,
	MAX_MESSAGE_BYTES,
	MeshMessaging,
	type MeshNoticeMessage,
	type MeshNoticeOptions,
	formatTime,
	parseAddress,
	stripControl,
} from "./messaging.ts";
import type { Identity } from "./record.ts";
import { makeUlid, nextUlid } from "./ulid.ts";

function makeTempRoot(): string {
	return mkdtempSync(join(tmpdir(), "agent-mesh-pi-msg-test-"));
}

function writeJson(filePath: string, value: unknown): void {
	mkdirSync(join(filePath, ".."), { recursive: true });
	writeFileSync(filePath, `${JSON.stringify(value)}\n`, "utf8");
}

function makeIdentity(root: string, device = "mac-01", now = 1_795_711_500_000): Identity {
	return {
		device,
		root,
		agentId: makeUlid(now),
		startedAt: now,
		pid: 12345,
	};
}

test("helpers: stripControl, parseAddress, and formatTime", () => {
	assert.equal(stripControl("hello\x1b[31m\nworld\x00!"), "hello[31mworld!");
	const id = makeUlid(1_795_711_500_000);
	assert.deepEqual(parseAddress(`mac-01/${id}`), { device: "mac-01", agentId: id });
	assert.equal(parseAddress("bad/not-ulid"), undefined);
	assert.equal(parseAddress("BAD_DEV/" + id), undefined);
	assert.equal(formatTime(Date.UTC(2026, 0, 1, 9, 36, 20), 540), "18:36:20+09:00");
	assert.equal(formatTime(Date.UTC(2026, 0, 1, 9, 36, 20), -300), "04:36:20-05:00");
});

test("agent_mesh_agents lists both pi and claude-code agents, sorts by address, strips control chars, escapes <", async () => {
	const root = makeTempRoot();
	const now = 1_795_711_500_000;
	try {
		const selfId = makeUlid(now);
		const claudeId = nextUlid(now, selfId);
		const remoteId = nextUlid(now, claudeId);
		const endedId = nextUlid(now, remoteId);
		const identity: Identity = { device: "mac-01", root, agentId: selfId, startedAt: now, pid: 100 };

		writeJson(join(root, "daemon.json"), { pid: 999, run: makeUlid(now), connected: true, updated_at: now - 1000 });
		writeJson(join(root, "devices", "linux-02.json"), { device: "linux-02", alive: true, last_beat_at: now - 500 });

		writeJson(recordPath(root, "mac-01", selfId), {
			v: 1,
			client_type: "pi",
			device: "mac-01",
			agent_id: selfId,
			name: "self-pi",
			state: "idle",
			cwd: "/Users/alice/nixconf",
			pid: 100,
			updated_at: now,
		});
		writeJson(recordPath(root, "mac-01", claudeId), {
			v: 1,
			client_type: "claude-code",
			device: "mac-01",
			agent_id: claudeId,
			name: "claude\n<tag>",
			state: "busy",
			cwd: "/Users/alice/app\x1b[0m",
			pid: 101,
			updated_at: now,
		});
		writeJson(recordPath(root, "mac-01", endedId), {
			v: 1,
			client_type: "pi",
			device: "mac-01",
			agent_id: endedId,
			name: "gone",
			state: "ended",
			cwd: "/tmp",
			pid: 102,
			updated_at: now,
		});
		writeJson(recordPath(root, "linux-02", remoteId), {
			v: 1,
			client_type: "claude-code",
			device: "linux-02",
			agent_id: remoteId,
			name: "remote-box",
			state: "future-state",
			cwd: "/home/alice/work",
			pid: 200,
			updated_at: now,
		});

		const messaging = new MeshMessaging({
			getIdentity: () => identity,
			isBusy: () => false,
			writeQueue: new WriteQueue(),
			sendMessage: () => undefined,
			now: () => now,
			pollMs: 0,
		});
		await messaging.start();

		const res = await messaging.listAgents();
		assert.ok("data" in res);
		assert.ok(!res.text.includes("<"), "expected `<` to be escaped as \\u003c");
		assert.ok(res.text.includes("\\u003ctag>"));

		const agents = res.data.agents as Record<string, unknown>[];
		assert.equal(agents.length, 3);
		assert.equal(agents[0]!.address, `linux-02/${remoteId}`);
		assert.equal(agents[0]!.client_type, "claude-code");
		assert.equal(agents[0]!.state, "unknown");
		assert.equal(agents[0]!.device_online, true);

		assert.equal(agents[1]!.address, `mac-01/${selfId}`);
		assert.equal(agents[1]!.client_type, "pi");
		assert.equal(agents[1]!.is_self, true);
		assert.equal(agents[1]!.device_online, true);

		assert.equal(agents[2]!.address, `mac-01/${claudeId}`);
		assert.equal(agents[2]!.client_type, "claude-code");
		assert.equal(agents[2]!.name, "claude<tag>");
		assert.equal(agents[2]!.cwd, "/Users/alice/app[0m");

		messaging.stop();
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("agent_mesh_send validates inputs, checks daemon freshness and size limit, and resolves delivered/undeliverable/pending/late outcomes", async () => {
	const root = makeTempRoot();
	let now = 1_795_711_500_000;
	const notices: { message: MeshNoticeMessage; options: MeshNoticeOptions }[] = [];

	try {
		const identity = makeIdentity(root, "mac-01", now);
		const targetId = makeUlid(now + 10);
		const targetAddr = `linux-02/${targetId}`;
		const daemonRun = makeUlid(now);

		const messaging = new MeshMessaging({
			getIdentity: () => identity,
			isBusy: () => false,
			writeQueue: new WriteQueue(),
			sendMessage: (message, options) => notices.push({ message, options }),
			now: () => now,
			pollMs: 0,
			sendWaitMs: 60,
			sendWaitStepMs: 15,
			outcomeDeadlineMs: 20_000,
			utcOffsetMinutes: 0,
		});
		await messaging.start();

		// Validation failures
		assert.ok("error" in (await messaging.send({ to: "bad-address", body: "hi" })));
		assert.ok("error" in (await messaging.send({ to: targetAddr, body: "hi", reply_to: "bad" })));
		// Missing daemon.json
		assert.ok("error" in (await messaging.send({ to: targetAddr, body: "hi" })));

		// Fresh daemon
		writeJson(join(root, "daemon.json"), { pid: 1, run: daemonRun, connected: true, updated_at: now });

		// Oversized message (> 65536 UTF-8 bytes)
		const big = await messaging.send({ to: targetAddr, body: "a".repeat(MAX_MESSAGE_BYTES) });
		assert.ok("error" in big);

		// Delivered outcome arriving while send() waits
		const sendPromise = messaging.send({ to: targetAddr, body: "hello peer", steer: true });
		await new Promise((r) => setTimeout(r, 10));
		const outboxDir = join(root, "outbox", identity.agentId);
		const outFiles = readdirSync(outboxDir).filter((f) => f.endsWith(".json"));
		assert.equal(outFiles.length, 1);
		const outMsg = JSON.parse(readFileSync(join(outboxDir, outFiles[0]!), "utf8")) as Record<string, unknown>;
		assert.equal(outMsg.kind, "text");
		assert.equal(outMsg.to, targetAddr);
		assert.equal(outMsg.body, "hello peer");
		assert.equal(outMsg.steer, true);

		const inboxKey1 = makeUlid(now + 20);
		writeJson(join(root, "inbox", identity.agentId, `${inboxKey1}.json`), {
			v: 1,
			id: makeUlid(now + 21),
			from: targetAddr,
			to: `${identity.device}/${identity.agentId}`,
			ts: now + 20,
			kind: "delivered",
			body: {},
			reply_to: outMsg.id,
		});
		await messaging.poll();

		const deliveredRes = await sendPromise;
		assert.ok("data" in deliveredRes);
		assert.deepEqual(deliveredRes.data, { outcome: "delivered", id: outMsg.id });

		// Pending timeout, followed by late undeliverable outcome
		const pendingRes = await messaging.send({ to: targetAddr, body: "will be late" });
		assert.ok("data" in pendingRes);
		assert.equal(pendingRes.data.outcome, "pending");
		const lateId = pendingRes.data.id as string;

		const inboxKey2 = nextUlid(now + 100, inboxKey1);
		writeJson(join(root, "inbox", identity.agentId, `${inboxKey2}.json`), {
			v: 1,
			id: makeUlid(now + 101),
			from: targetAddr,
			to: `${identity.device}/${identity.agentId}`,
			ts: now + 100,
			kind: "undeliverable",
			body: { reason: "agent-not-found" },
			reply_to: lateId,
		});
		await messaging.poll();
		assert.equal(notices.length, 1);
		assert.equal(notices[0]!.options.triggerTurn, false);
		assert.match(notices[0]!.message.content, /was not delivered: agent-not-found/);

		// Daemon restart expires pending message with unknown outcome
		const expRes = await messaging.send({ to: targetAddr, body: "daemon restarts" });
		assert.ok("data" in expRes);
		assert.equal(expRes.data.outcome, "pending");
		writeJson(join(root, "daemon.json"), { pid: 2, run: nextUlid(now + 200, daemonRun), connected: true, updated_at: now + 200 });
		now += 200;
		await messaging.poll();
		assert.equal(notices.length, 2);
		assert.equal(notices[1]!.options.triggerTurn, false);
		assert.match(notices[1]!.message.content, /unknown outcome/);

		// Read receipt for the first sent message
		const inboxKey3 = nextUlid(now + 300, inboxKey2);
		writeJson(join(root, "inbox", identity.agentId, `${inboxKey3}.json`), {
			v: 1,
			id: makeUlid(now + 301),
			from: targetAddr,
			to: `${identity.device}/${identity.agentId}`,
			ts: now + 300,
			kind: "read",
			body: {},
			reply_to: outMsg.id,
		});
		await messaging.poll();
		assert.equal(notices.length, 3);
		assert.equal(notices[2]!.options.triggerTurn, false);
		assert.match(notices[2]!.message.content, /was read/);

		messaging.stop();
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("agent_mesh_inbox drains oldest messages, advances .cursor atomically, and writes read receipts", async () => {
	const root = makeTempRoot();
	const now = 1_795_711_500_000;
	const notices: { message: MeshNoticeMessage; options: MeshNoticeOptions }[] = [];

	try {
		const identity = makeIdentity(root, "mac-01", now);
		const senderId = makeUlid(now + 5);
		const senderAddr = `linux-02/${senderId}`;
		writeJson(recordPath(root, "linux-02", senderId), {
			v: 1,
			client_type: "claude-code",
			device: "linux-02",
			agent_id: senderId,
			name: "peer-claude",
			state: "idle",
			cwd: "/home/alice",
			pid: 222,
			updated_at: now,
		});

		const messaging = new MeshMessaging({
			getIdentity: () => identity,
			isBusy: () => false,
			writeQueue: new WriteQueue(),
			sendMessage: (message, options) => notices.push({ message, options }),
			now: () => now,
			pollMs: 0,
			utcOffsetMinutes: 0,
		});
		await messaging.start();

		// Put 6 messages in inbox: poll caps notices at 5 per poll, then second poll picks up the 6th
		const keys: string[] = [];
		const msgIds: string[] = [];
		let prevKey = makeUlid(now + 10);
		let prevMsgId = makeUlid(now + 10);
		for (let i = 0; i < 6; i++) {
			prevKey = nextUlid(now + 10 + i, prevKey);
			prevMsgId = nextUlid(now + 10 + i, prevMsgId);
			keys.push(prevKey);
			msgIds.push(prevMsgId);
			writeJson(join(root, "inbox", identity.agentId, `${prevKey}.json`), {
				v: 1,
				id: prevMsgId,
				from: senderAddr,
				to: `${identity.device}/${identity.agentId}`,
				ts: now + 10 + i,
				kind: "text",
				body: `secret-body-${i}`,
				reply_to: null,
			});
		}

		await messaging.poll();
		assert.equal(notices.length, 5);
		for (const n of notices) {
			assert.equal(n.options.triggerTurn, true);
			assert.equal(n.options.deliverAs, "followUp");
			assert.ok(n.message.content.includes(INBOX_TOOL));
			assert.ok(!n.message.content.includes("secret-body-"), "notice must never leak remote message body");
		}

		// Second poll picks up the 6th message
		await messaging.poll();
		assert.equal(notices.length, 6);

		// First inbox read drains 5 oldest messages and leaves 1 remaining
		const firstRead = await messaging.readInbox();
		assert.ok("data" in firstRead);
		const firstMsgs = firstRead.data.messages as Record<string, unknown>[];
		assert.equal(firstMsgs.length, 5);
		assert.equal(firstRead.data.remaining, 1);
		assert.equal(firstMsgs[0]!.id, msgIds[0]);
		assert.equal(firstMsgs[0]!.name, "peer-claude");
		assert.equal(firstMsgs[0]!.body, "secret-body-0");

		// Cursor advances to keys[4] (before the remaining unread keys[5])
		const cursor1 = readFileSync(join(root, "inbox", identity.agentId, ".cursor"), "utf8").trim();
		assert.equal(cursor1, keys[4]);

		// 5 read receipts written to outbox
		const outboxFiles = readdirSync(join(root, "outbox", identity.agentId)).filter((f) => f.endsWith(".json"));
		assert.equal(outboxFiles.length, 5);
		const receipt = JSON.parse(readFileSync(join(root, "outbox", identity.agentId, outboxFiles[0]!), "utf8")) as Record<
			string,
			unknown
		>;
		assert.equal(receipt.kind, "read");
		assert.equal(receipt.to, senderAddr);

		// Second inbox read drains the 6th message and advances cursor to keys[5]
		const secondRead = await messaging.readInbox();
		assert.ok("data" in secondRead);
		assert.equal((secondRead.data.messages as unknown[]).length, 1);
		assert.equal(secondRead.data.remaining, 0);
		const cursor2 = readFileSync(join(root, "inbox", identity.agentId, ".cursor"), "utf8").trim();
		assert.equal(cursor2, keys[5]);

		messaging.stop();
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("busy buffering, steer interruption, and agent_end combined follow-up wake-up", async () => {
	const root = makeTempRoot();
	const now = 1_795_711_500_000;
	const notices: { message: MeshNoticeMessage; options: MeshNoticeOptions }[] = [];
	let busy = true;

	try {
		const identity = makeIdentity(root, "mac-01", now);
		const senderAddr = `linux-02/${makeUlid(now + 1)}`;

		const messaging = new MeshMessaging({
			getIdentity: () => identity,
			isBusy: () => busy,
			writeQueue: new WriteQueue(),
			sendMessage: (message, options) => notices.push({ message, options }),
			now: () => now,
			pollMs: 0,
			utcOffsetMinutes: 0,
		});
		await messaging.start();

		const key1 = makeUlid(now + 10);
		const key2 = nextUlid(now + 11, key1);
		const key3 = nextUlid(now + 12, key2);

		// Two normal (non-steer) messages while busy -> buffered, no immediate sendMessage
		writeJson(join(root, "inbox", identity.agentId, `${key1}.json`), {
			v: 1,
			id: makeUlid(now + 10),
			from: senderAddr,
			to: `${identity.device}/${identity.agentId}`,
			ts: now + 10,
			kind: "text",
			body: "normal-1",
			reply_to: null,
		});
		writeJson(join(root, "inbox", identity.agentId, `${key2}.json`), {
			v: 1,
			id: makeUlid(now + 11),
			from: senderAddr,
			to: `${identity.device}/${identity.agentId}`,
			ts: now + 11,
			kind: "text",
			body: "normal-2",
			reply_to: null,
		});
		await messaging.poll();
		assert.equal(notices.length, 0);

		// Urgent steer message while busy -> immediate steer notice
		writeJson(join(root, "inbox", identity.agentId, `${key3}.json`), {
			v: 1,
			id: makeUlid(now + 12),
			from: senderAddr,
			to: `${identity.device}/${identity.agentId}`,
			ts: now + 12,
			kind: "text",
			body: "stop-now",
			reply_to: null,
			steer: true,
		});
		await messaging.poll();
		assert.equal(notices.length, 1);
		assert.equal(notices[0]!.options.triggerTurn, true);
		assert.equal(notices[0]!.options.deliverAs, "steer");
		assert.match(notices[0]!.message.content, /urgent message/);
		assert.ok(!notices[0]!.message.content.includes("stop-now"));

		// Turn ends -> followUpUnread sends ONE combined followUp notice for all 3 unread messages
		busy = false;
		await messaging.followUpUnread();
		assert.equal(notices.length, 2);
		assert.equal(notices[1]!.options.triggerTurn, true);
		assert.equal(notices[1]!.options.deliverAs, "followUp");
		assert.match(notices[1]!.message.content, /2 more unread\./);

		// Calling followUpUnread again does not duplicate
		await messaging.followUpUnread();
		assert.equal(notices.length, 2);

		messaging.stop();
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});
