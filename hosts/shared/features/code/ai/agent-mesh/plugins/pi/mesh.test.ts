import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync, statSync, utimesSync, writeFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
	WriteQueue,
	fallbackPath,
	isDeviceName,
	recordPath,
	resolveConfigPath,
	resolveRoot,
} from "./files.ts";
import { AgentMeshSession, defaultName } from "./record.ts";
import { isUlid, makeUlid, nextUlid } from "./ulid.ts";

function makeTempRoot(): string {
	return mkdtempSync(join(tmpdir(), "agent-mesh-pi-test-"));
}

function writeTestConfig(root: string, device: string, name = "config.json"): Record<string, string> {
	const cfgPath = join(root, name);
	writeFileSync(cfgPath, JSON.stringify({ device, dir: root }), "utf8");
	return { AGENT_MESH_CONFIG: cfgPath };
}

function readRecord(root: string, device: string, agentId: string): Record<string, unknown> {
	return JSON.parse(readFileSync(recordPath(root, device, agentId), "utf8")) as Record<string, unknown>;
}

test("ulid helpers validate and stay monotonic within the same millisecond", () => {
	const first = makeUlid(1_795_711_500_000);
	assert.equal(isUlid(first), true);
	assert.equal(isUlid("not-a-ulid"), false);
	assert.equal(isUlid("01JDV1Z4R8C2B7K9M3N5P7Q1SI"), false); // I is not in Crockford base32

	let prev = first;
	for (let i = 0; i < 20; i++) {
		const next = nextUlid(1_795_711_500_000, prev);
		assert.equal(isUlid(next), true);
		assert.ok(next > prev, `expected ${next} > ${prev}`);
		prev = next;
	}
});

test("resolveRoot and isDeviceName follow agent-mesh conventions", () => {
	assert.equal(resolveRoot("", "/Users/alice"), "/Users/alice/.cache/agent-mesh");
	assert.equal(resolveRoot("~", "/Users/alice"), "/Users/alice");
	assert.equal(resolveRoot("~/mesh-dir", "/Users/alice"), "/Users/alice/mesh-dir");
	assert.equal(resolveRoot("/tmp/custom-mesh", "/Users/alice"), "/tmp/custom-mesh");

	assert.equal(isDeviceName("macbook-air-m2"), true);
	assert.equal(isDeviceName("nixos-desktop-01"), true);
	assert.equal(isDeviceName("Bad_Host"), false);
	assert.equal(isDeviceName(""), false);
	assert.equal(resolveConfigPath({ AGENT_MESH_CONFIG: "~/custom.json" }, "/Users/alice"), "/Users/alice/custom.json");
	assert.equal(resolveConfigPath({ XDG_CONFIG_HOME: "/tmp/xdg" }, "/Users/alice"), "/tmp/xdg/agent-mesh/config.json");
	assert.equal(resolveConfigPath({}, "/Users/alice"), "/Users/alice/.config/agent-mesh/config.json");
	assert.equal(defaultName("/Users/alice/nixconf", "abcdef123456"), "nixconf-f123456");
	assert.equal(defaultName("/Users/alice/nixconf", "01a2bb2e-c1b7-71e7-b812-e1b0a769d754"), "nixconf-769d754");
});

test("non-TUI sessions, subagents, and missing/invalid config.json do not activate", async () => {
	const root = makeTempRoot();
	try {
		const validEnv = writeTestConfig(root, "mac-01", "valid.json");
		const emptyDevEnv = writeTestConfig(root, "", "empty.json");
		const invalidDevEnv = writeTestConfig(root, "INVALID_NAME", "invalid.json");
		const cases = [
			{ env: validEnv, ctx: { hasUI: false, mode: "tui" } },
			{ env: validEnv, ctx: { hasUI: false, mode: "rpc" } },
			{ env: validEnv, ctx: { hasUI: true, mode: "print" } },
			{ env: validEnv, ctx: { hasUI: true, mode: "json" } },
			{ env: emptyDevEnv, ctx: { hasUI: true, mode: "tui" } },
			{ env: invalidDevEnv, ctx: { hasUI: true, mode: "tui" } },
			{ env: { AGENT_MESH_CONFIG: join(root, "missing.json") }, ctx: { hasUI: true, mode: "tui" } },
		];

		for (const c of cases) {
			const session = new AgentMeshSession({
				env: c.env,
				pid: 4242,
				detectTmux: async () => undefined,
			});
			const activated = await session.sessionStart({
				...c.ctx,
				cwd: "/Users/alice/project",
				sessionId: "sess-0001",
			});
			assert.equal(activated, false);
			assert.equal(session.identity, undefined);
		}
		assert.equal(existsSync(join(root, "agents")), false);
		assert.equal(existsSync(join(root, "clients")), false);

		// Interactive RPC host (e.g. T3 Code) with hasUI: true activates cleanly,
		// labels as pi:rpc, and uses defaultName (ignoring T3 Code's thread title)
		const rpcSession = new AgentMeshSession({
			env: validEnv,
			pid: 4243,
			refreshMs: 60_000,
			detectTmux: async () => undefined,
		});
		const rpcActivated = await rpcSession.sessionStart({
			hasUI: true,
			mode: "rpc",
			cwd: "/Users/alice/nixconf",
			sessionId: "01a2bb2e-c1b7-71e7-b812-e1b0a769d754",
			title: "하이",
		});
		assert.equal(rpcActivated, true);
		assert.ok(rpcSession.identity !== undefined);
		await rpcSession.writeQueue.settled();
		const rpcRec = readRecord(root, "mac-01", rpcSession.identity!.agentId);
		assert.equal(rpcRec.name, "nixconf-769d754");
		assert.deepEqual(rpcRec.data, { title: null, mode: "rpc" });
		await rpcSession.sessionShutdown();
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("lifecycle transitions: idle -> busy -> waiting -> busy -> idle -> ended", async () => {
	const root = makeTempRoot();
	let nowMs = 1_795_711_500_000;
	let agentEndCallbacks = 0;

	try {
		const session = new AgentMeshSession({
			env: writeTestConfig(root, "mac-01"),
			pid: 57274,
			now: () => nowMs,
			refreshMs: 60_000,
			detectTmux: async () => ({ socket: "/tmp/tmux-501/default", session: "main", window: "2", pane: "%7" }),
			onAgentEnd: () => {
				agentEndCallbacks++;
			},
		});

		const ok = await session.sessionStart({
			hasUI: true,
			mode: "tui",
			cwd: "/Users/alice/nixconf",
			sessionId: "d49d075b-ef2f-48ba",
			title: "",
		});
		assert.equal(ok, true);
		await session.writeQueue.settled();

		const identity = session.identity;
		assert.ok(identity);
		assert.equal(isUlid(identity.agentId), true);
		assert.equal(existsSync(fallbackPath(root, 57274)), true);

		let rec = readRecord(root, "mac-01", identity.agentId);
		assert.equal(rec.v, 1);
		assert.equal(rec.client_type, "pi");
		assert.equal(rec.device, "mac-01");
		assert.equal(rec.agent_id, identity.agentId);
		assert.equal(rec.session_id, "d49d075b-ef2f-48ba");
		assert.equal(rec.started_at, 1_795_711_500_000);
		assert.equal(rec.name, "nixconf-f2f48ba");
		assert.equal(rec.state, "idle");
		assert.equal(rec.cwd, "/Users/alice/nixconf");
		assert.equal(rec.pid, 57274);
		assert.deepEqual(rec.data, {
			title: null,
			mode: "tui",
			tmux: { socket: "/tmp/tmux-501/default", session: "main", window: "2", pane: "%7" },
		});

		nowMs += 1000;
		await session.agentStart("Fix build");
		await session.writeQueue.settled();
		rec = readRecord(root, "mac-01", identity.agentId);
		assert.equal(rec.state, "busy");
		assert.equal(rec.name, "Fix build");
		assert.equal((rec.data as Record<string, unknown>).title, "Fix build");

		// Non-ask_user tools do not trigger waiting
		nowMs += 500;
		await session.toolCall("bash", "call-bash-1");
		await session.writeQueue.settled();
		rec = readRecord(root, "mac-01", identity.agentId);
		assert.equal(rec.state, "busy");

		// ask_user triggers waiting until matching tool_result arrives
		nowMs += 500;
		await session.toolCall("ask_user", "call-ask-1");
		await session.writeQueue.settled();
		rec = readRecord(root, "mac-01", identity.agentId);
		assert.equal(rec.state, "waiting");

		nowMs += 500;
		await session.toolResult("call-ask-1");
		await session.writeQueue.settled();
		rec = readRecord(root, "mac-01", identity.agentId);
		assert.equal(rec.state, "busy");

		nowMs += 500;
		await session.agentEnd();
		await session.writeQueue.settled();
		rec = readRecord(root, "mac-01", identity.agentId);
		assert.equal(rec.state, "idle");
		assert.equal(agentEndCallbacks, 1);

		nowMs += 500;
		await session.sessionShutdown();
		rec = readRecord(root, "mac-01", identity.agentId);
		assert.equal(rec.state, "ended");
		assert.equal(existsSync(fallbackPath(root, 57274)), false);
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("session_switch keeps agent_id and started_at while updating session_id, cwd, title, and clearing waiting", async () => {
	const root = makeTempRoot();
	let nowMs = 1_795_711_500_000;

	try {
		const session = new AgentMeshSession({
			env: writeTestConfig(root, "mac-01"),
			pid: 12345,
			now: () => nowMs,
			refreshMs: 60_000,
			detectTmux: async () => undefined,
		});

		await session.sessionStart({
			hasUI: true,
			cwd: "/Users/alice/repo-a",
			sessionId: "sess-111111",
			title: "First",
		});
		await session.toolCall("ask_user", "ask-1");
		await session.writeQueue.settled();

		const identity = session.identity!;
		let rec = readRecord(root, "mac-01", identity.agentId);
		assert.equal(rec.state, "waiting");
		assert.equal((rec.data as Record<string, unknown>).mode, "tui");
		assert.equal((rec.data as Record<string, unknown>).tmux, undefined);

		nowMs += 2000;
		await session.sessionSwitch({
			cwd: "/Users/alice/repo-b",
			sessionId: "sess-222222",
			title: "",
		});
		await session.writeQueue.settled();

		rec = readRecord(root, "mac-01", identity.agentId);
		assert.equal(rec.agent_id, identity.agentId);
		assert.equal(rec.started_at, 1_795_711_500_000);
		assert.equal(rec.session_id, "sess-222222");
		assert.equal(rec.cwd, "/Users/alice/repo-b");
		assert.equal(rec.name, "repo-b-s222222");
		assert.equal(rec.state, "idle");

		await session.sessionShutdown();
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("PID fallback preserves agent_id and started_at across /reload in same process, but not after ended", async () => {
	const root = makeTempRoot();
	try {
		const env = writeTestConfig(root, "mac-01");
		const first = new AgentMeshSession({
			env,
			pid: 88888,
			now: () => 1_795_711_500_000,
			refreshMs: 60_000,
			detectTmux: async () => undefined,
		});
		await first.sessionStart({ hasUI: true, mode: "tui", cwd: "/tmp/a", sessionId: "s1" });
		await first.writeQueue.settled();
		const originalId = first.identity!.agentId;
		const originalStart = first.identity!.startedAt;

		// Simulate /reload: new session object with same pid before shutdown
		const reloaded = new AgentMeshSession({
			env,
			pid: 88888,
			now: () => 1_795_711_600_000,
			refreshMs: 60_000,
			detectTmux: async () => undefined,
		});
		await reloaded.sessionStart({ hasUI: true, mode: "tui", cwd: "/tmp/a", sessionId: "s1" });
		await reloaded.writeQueue.settled();
		assert.equal(reloaded.identity!.agentId, originalId);
		assert.equal(reloaded.identity!.startedAt, originalStart);

		// End the process, then start again with the same pid -> must mint a new agent_id
		await reloaded.sessionShutdown();
		const restarted = new AgentMeshSession({
			env,
			pid: 88888,
			now: () => 1_795_711_700_000,
			refreshMs: 60_000,
			detectTmux: async () => undefined,
		});
		await restarted.sessionStart({ hasUI: true, mode: "tui", cwd: "/tmp/a", sessionId: "s2" });
		await restarted.writeQueue.settled();
		assert.notEqual(restarted.identity!.agentId, originalId);
		assert.equal(restarted.identity!.startedAt, 1_795_711_700_000);
		await restarted.sessionShutdown();
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("processExitSync writes ended synchronously and removes fallback file", async () => {
	const root = makeTempRoot();
	try {
		const session = new AgentMeshSession({
			env: writeTestConfig(root, "mac-01"),
			pid: 77777,
			now: () => 1_795_711_500_000,
			refreshMs: 60_000,
			detectTmux: async () => undefined,
		});
		await session.sessionStart({ hasUI: true, mode: "tui", cwd: "/tmp/p", sessionId: "s1" });
		await session.writeQueue.settled();
		const id = session.identity!.agentId;
		assert.equal(existsSync(fallbackPath(root, 77777)), true);

		session.processExitSync();
		const rec = readRecord(root, "mac-01", id);
		assert.equal(rec.state, "ended");
		assert.equal(existsSync(fallbackPath(root, 77777)), false);
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("write serialization keeps writes strictly ordered and refresh updates mtime without overwriting ended", async () => {
	const root = makeTempRoot();
	try {
		const order: number[] = [];
		const q = new WriteQueue();
		void q.enqueue(async () => {
			await new Promise((r) => setTimeout(r, 25));
			order.push(1);
		});
		void q.enqueue(async () => {
			order.push(2);
		});
		await q.settled();
		assert.deepEqual(order, [1, 2]);

		const session = new AgentMeshSession({
			env: writeTestConfig(root, "mac-01"),
			pid: 66666,
			now: () => 1_795_711_500_000,
			refreshMs: 40,
			detectTmux: async () => undefined,
		});
		await session.sessionStart({ hasUI: true, mode: "tui", cwd: "/tmp/r", sessionId: "s1" });
		await session.writeQueue.settled();
		const file = recordPath(root, "mac-01", session.identity!.agentId);
		const past = new Date(Date.now() - 60_000);
		utimesSync(file, past, past);
		const beforeMtime = statSync(file).mtimeMs;

		await new Promise((r) => setTimeout(r, 90));
		await session.writeQueue.settled();
		const afterMtime = statSync(file).mtimeMs;
		assert.ok(afterMtime > beforeMtime, "expected refresh timer to update mtime");

		await session.sessionShutdown();
		await new Promise((r) => setTimeout(r, 90));
		await session.writeQueue.settled();
		const rec = readRecord(root, "mac-01", session.identity!.agentId);
		assert.equal(rec.state, "ended");
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("registered Pi tools format renderCall labels cleanly", async () => {
	const hooks = registerHooks({
		resolve(specifier, context, nextResolve) {
			if (specifier === "typebox" || specifier === "@earendil-works/pi-tui") {
				return { shortCircuit: true, url: `mock:///${specifier}` };
			}
			return nextResolve(specifier, context);
		},
		load(url, context, nextLoad) {
			if (url === "mock:///typebox") {
				return {
					shortCircuit: true,
					format: "module",
					source:
						"export const Type = { Object: (v) => v, String: (v) => v, Optional: (v) => v, Boolean: (v) => v };",
				};
			}
			if (url === "mock:///@earendil-works/pi-tui") {
				return {
					shortCircuit: true,
					format: "module",
					source:
						"export class Text { constructor(text, paddingX = 0, paddingY = 0) { this.text = text; this.paddingX = paddingX; this.paddingY = paddingY; } render() { return [this.text]; } }",
				};
			}
			return nextLoad(url, context);
		},
	});

	try {
		const { default: registerExtension } = await import("./index.ts");
		type RenderedText = { text: string; paddingX: number; paddingY: number; render: () => string[] };
		type ThemeStub = { fg: (color: string, text: string) => string; bold: (text: string) => string };
		type RegisteredTool = {
			name: string;
			renderCall?: (args: Record<string, unknown> | undefined, theme: ThemeStub) => RenderedText;
		};

		const tools = new Map<string, RegisteredTool>();
		registerExtension({
			on() {},
			registerTool(tool: RegisteredTool) {
				tools.set(tool.name, tool);
			},
			sendMessage() {},
			getSessionName() {
				return "";
			},
			setSessionName() {},
		} as never);

		assert.deepEqual([...tools.keys()], ["agent_mesh_agents", "agent_mesh_send", "agent_mesh_inbox"]);

		const plainTheme: ThemeStub = {
			fg: (_color, text) => text,
			bold: (text) => text,
		};
		const styledTheme: ThemeStub = {
			fg: (color, text) => `<${color}>${text}</${color}>`,
			bold: (text) => `<b>${text}</b>`,
		};

		const agentsTool = tools.get("agent_mesh_agents")!;
		const sendTool = tools.get("agent_mesh_send")!;
		const inboxTool = tools.get("agent_mesh_inbox")!;

		const agentsPlain = agentsTool.renderCall!({}, plainTheme);
		assert.deepEqual(agentsPlain.render(), ["agent_mesh list"]);
		assert.equal(agentsPlain.paddingX, 0);
		assert.equal(agentsPlain.paddingY, 0);
		assert.deepEqual(agentsTool.renderCall!({}, styledTheme).render(), ["<toolTitle><b>agent_mesh list</b></toolTitle>"]);

		const sendWithTargetPlain = sendTool.renderCall!({ to: "mac-01/agent-1" }, plainTheme);
		assert.deepEqual(sendWithTargetPlain.render(), ["agent_mesh send mac-01/agent-1"]);
		assert.equal(sendWithTargetPlain.paddingX, 0);
		assert.equal(sendWithTargetPlain.paddingY, 0);
		assert.deepEqual(sendTool.renderCall!({ to: "mac-01/agent-1" }, styledTheme).render(), [
			"<toolTitle><b>agent_mesh send</b></toolTitle><dim> mac-01/agent-1</dim>",
		]);

		assert.deepEqual(sendTool.renderCall!({}, plainTheme).render(), ["agent_mesh send"]);
		assert.deepEqual(sendTool.renderCall!(undefined, styledTheme).render(), [
			"<toolTitle><b>agent_mesh send</b></toolTitle>",
		]);

		const inboxPlain = inboxTool.renderCall!({}, plainTheme);
		assert.deepEqual(inboxPlain.render(), ["agent_mesh inbox"]);
		assert.equal(inboxPlain.paddingX, 0);
		assert.equal(inboxPlain.paddingY, 0);
		assert.deepEqual(inboxTool.renderCall!({}, styledTheme).render(), ["<toolTitle><b>agent_mesh inbox</b></toolTitle>"]);
	} finally {
		hooks.deregister();
	}
});
