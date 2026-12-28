import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { type BgJobSnapshot, BgTaskManager, type BgWakeEvent, formatDuration } from "../src/manager.ts";

function waitFor(predicate: () => boolean, timeoutMs = 5000): Promise<void> {
	return new Promise((resolve, reject) => {
		const started = Date.now();
		const iv = setInterval(() => {
			if (predicate()) {
				clearInterval(iv);
				resolve();
			} else if (Date.now() - started > timeoutMs) {
				clearInterval(iv);
				reject(new Error("Timed out waiting for condition"));
			}
		}, 20);
	});
}

test("formatDuration formats seconds, minutes, and hours", () => {
	assert.equal(formatDuration(0), "0s");
	assert.equal(formatDuration(45_000), "45s");
	assert.equal(formatDuration(125_000), "2m5s");
	assert.equal(formatDuration(3_661_000), "1h1m1s");
});

test("start runs command, logs stdout+stderr, and triggers onExit", async () => {
	const logDir = mkdtempSync(join(tmpdir(), "pi-bg-tasks-test-"));
	let exited: { job: BgJobSnapshot; tail: string[] } | null = null;

	try {
		const mgr = new BgTaskManager({
			logDir,
			onExit: (job, tail) => {
				exited = { job, tail };
			},
		});

		const started = mgr.start({
			command: "echo hello-out && echo hello-err >&2",
			cwd: process.cwd(),
			name: "echo test",
		});

		assert.equal(started.id, "bg1");
		assert.equal(started.status, "running");

		await waitFor(() => exited !== null);
		assert.equal(exited!.job.status, "exited");
		assert.equal(exited!.job.exitCode, 0);
		assert.deepEqual(exited!.tail, ["hello-out", "hello-err"]);

		const logContent = readFileSync(started.logPath, "utf8");
		assert.match(logContent, /hello-out/);
		assert.match(logContent, /hello-err/);
	} finally {
		rmSync(logDir, { recursive: true, force: true });
	}
});

test("wake_on batches matching lines and rejects invalid regex", async () => {
	const logDir = mkdtempSync(join(tmpdir(), "pi-bg-tasks-test-"));
	const wakes: BgWakeEvent[] = [];

	try {
		const mgr = new BgTaskManager({
			logDir,
			wakeBatchMs: 80,
			maxWakesPerJob: 3,
			onWake: (ev) => wakes.push(ev),
		});

		assert.throws(
			() => mgr.start({ command: "echo hi", cwd: process.cwd(), wakeOn: "[invalid" }),
			/Invalid wake_on regex/,
		);

		mgr.start({
			command: "echo boot; echo READY_1; echo READY_2; sleep 0.3; echo done",
			cwd: process.cwd(),
			wakeOn: "READY_",
		});

		await waitFor(() => wakes.length >= 1);
		assert.equal(wakes.length, 1);
		assert.deepEqual(wakes[0]!.matchedLines, ["READY_1", "READY_2"]);
		assert.equal(wakes[0]!.wakeCount, 1);

		await waitFor(() => mgr.runningCount() === 0);
	} finally {
		rmSync(logDir, { recursive: true, force: true });
	}
});

test("kill terminates a running process group", async () => {
	const logDir = mkdtempSync(join(tmpdir(), "pi-bg-tasks-test-"));
	let exited: BgJobSnapshot | null = null;

	try {
		const mgr = new BgTaskManager({
			logDir,
			killGraceMs: 200,
			onExit: (job) => {
				exited = job;
			},
		});

		const job = mgr.start({
			command: "sleep 30",
			cwd: process.cwd(),
			name: "sleeper",
		});

		assert.equal(mgr.runningCount(), 1);
		mgr.kill(job.id);

		await waitFor(() => exited !== null);
		assert.equal(exited!.status, "killed");
		assert.equal(mgr.runningCount(), 0);
		assert.equal(mgr.clearFinished(), 1);
		assert.equal(mgr.list().length, 0);
	} finally {
		rmSync(logDir, { recursive: true, force: true });
	}
});
