import assert from "node:assert/strict";
import test from "node:test";
import type { Theme } from "@earendil-works/pi-coding-agent";
import { stripTerminalSequences, type TUI, type TuiMouseEvent, visibleWidth } from "@earendil-works/pi-tui";
import type { BgJobSnapshot, BgTaskManager } from "../src/manager.ts";
import { BgOverlayComponent } from "../src/overlay.ts";

interface FakeJob extends BgJobSnapshot {
	lines: string[];
}

function createFakeJob(overrides: Partial<FakeJob> & { id: string }): FakeJob {
	const now = Date.now();
	return {
		id: overrides.id,
		name: overrides.name ?? `job-${overrides.id}`,
		command: overrides.command ?? `echo ${overrides.id}`,
		cwd: overrides.cwd ?? "/tmp",
		logPath: overrides.logPath ?? `/tmp/${overrides.id}.log`,
		pid: overrides.pid !== undefined ? overrides.pid : 12345,
		status: overrides.status ?? "running",
		exitCode: overrides.exitCode !== undefined ? overrides.exitCode : null,
		signal: overrides.signal !== undefined ? overrides.signal : null,
		errorMessage: overrides.errorMessage !== undefined ? overrides.errorMessage : null,
		startedAt: overrides.startedAt ?? now - 5000,
		endedAt: overrides.endedAt !== undefined ? overrides.endedAt : null,
		wakeOn: overrides.wakeOn !== undefined ? overrides.wakeOn : null,
		wakeCount: overrides.wakeCount ?? 0,
		totalLines: overrides.totalLines ?? overrides.lines?.length ?? 0,
		lastLine: overrides.lastLine ?? overrides.lines?.[overrides.lines.length - 1] ?? "",
		lines: overrides.lines ?? [],
	};
}

function createFakeManager(initialJobs: FakeJob[]) {
	const jobs = new Map<string, FakeJob>();
	for (const job of initialJobs) {
		jobs.set(job.id, job);
	}
	const listeners = new Set<() => void>();
	const killedIds: string[] = [];
	let clearFinishedCalls = 0;

	const toSnapshot = (job: FakeJob): BgJobSnapshot => ({
		id: job.id,
		name: job.name,
		command: job.command,
		cwd: job.cwd,
		logPath: job.logPath,
		pid: job.pid,
		status: job.status,
		exitCode: job.exitCode,
		signal: job.signal,
		errorMessage: job.errorMessage,
		startedAt: job.startedAt,
		endedAt: job.endedAt,
		wakeOn: job.wakeOn,
		wakeCount: job.wakeCount,
		totalLines: job.totalLines,
		lastLine: job.lastLine,
	});

	const manager = {
		list(): BgJobSnapshot[] {
			const all = Array.from(jobs.values()).map(toSnapshot);
			all.sort((a, b) => {
				if (a.status === "running" && b.status !== "running") return -1;
				if (a.status !== "running" && b.status === "running") return 1;
				return b.startedAt - a.startedAt;
			});
			return all;
		},
		get(id: string): BgJobSnapshot | undefined {
			const job = jobs.get(id);
			return job ? toSnapshot(job) : undefined;
		},
		getLines(id: string): string[] {
			return jobs.get(id)?.lines ?? [];
		},
		runningCount(): number {
			let count = 0;
			for (const job of jobs.values()) {
				if (job.status === "running") count += 1;
			}
			return count;
		},
		subscribe(listener: () => void): () => void {
			listeners.add(listener);
			return () => {
				listeners.delete(listener);
			};
		},
		kill(id: string): BgJobSnapshot {
			const job = jobs.get(id);
			if (!job) throw new Error(`Unknown job ${id}`);
			killedIds.push(id);
			job.status = "killed";
			job.endedAt = Date.now();
			for (const l of listeners) l();
			return toSnapshot(job);
		},
		clearFinished(): number {
			clearFinishedCalls += 1;
			let removed = 0;
			for (const [id, job] of jobs.entries()) {
				if (job.status !== "running") {
					jobs.delete(id);
					removed += 1;
				}
			}
			if (removed > 0) {
				for (const l of listeners) l();
			}
			return removed;
		},
	} as unknown as BgTaskManager;

	return { manager, jobs, killedIds, getClearFinishedCalls: () => clearFinishedCalls };
}

function createMockTui(rows = 24) {
	let renderRequests = 0;
	const tui = {
		terminal: { rows },
		requestRender() {
			renderRequests += 1;
		},
	} as unknown as TUI;
	return { tui, getRenderRequests: () => renderRequests };
}

function createMockTheme(): Theme {
	return {
		fg(_color: string, text: string) {
			return text;
		},
		bold(text: string) {
			return text;
		},
	} as unknown as Theme;
}

function createMouseEvent(overrides: Partial<TuiMouseEvent> & { type: TuiMouseEvent["type"] }): TuiMouseEvent {
	return {
		type: overrides.type,
		button: overrides.button ?? "none",
		x: overrides.x ?? 0,
		y: overrides.y ?? 0,
		screenX: overrides.screenX ?? overrides.x ?? 0,
		screenY: overrides.screenY ?? overrides.y ?? 0,
		width: overrides.width ?? 100,
		height: overrides.height ?? 20,
		shift: overrides.shift ?? false,
		alt: overrides.alt ?? false,
		ctrl: overrides.ctrl ?? false,
		wheelDelta: overrides.wheelDelta,
		clickCount: overrides.clickCount,
	};
}

function plainLines(lines: string[]): string[] {
	return lines.map((line) => stripTerminalSequences(line));
}

test("wide split rendering shows RUNNING/FINISHED groups, selected detail header & logs, and respects width/height", () => {
	const now = Date.now();
	const { manager } = createFakeManager([
		createFakeJob({
			id: "bg1",
			name: "build-app",
			command: "npm run build",
			status: "running",
			startedAt: now - 12_000,
			pid: 4242,
			lines: ["\x1b[32mcompiling...\x1b[0m", "build output line 2"],
		}),
		createFakeJob({
			id: "bg2",
			name: "lint-check",
			command: "npm run lint",
			status: "exited",
			exitCode: 0,
			startedAt: now - 30_000,
			endedAt: now - 25_000,
			lines: ["lint passed"],
		}),
	]);

	const { tui } = createMockTui(24);
	let closed = false;
	const overlay = new BgOverlayComponent(tui, createMockTheme(), manager, () => {
		closed = true;
	});

	try {
		const width = 96;
		const lines = overlay.render(width);
		const plain = plainLines(lines);

		// Height bound: Math.max(12, Math.floor(24 * 0.85)) = 20
		assert.equal(lines.length, 20);
		for (const line of lines) {
			assert.ok(visibleWidth(line) <= width, `Line exceeded width ${width}: ${visibleWidth(line)}`);
		}

		// Outer rounded box & split footer separator
		assert.ok(plain[0]!.startsWith("╭─ Background Tasks (1 running / 2 total)"));
		assert.ok(plain[0]!.endsWith("╮"));
		assert.ok(plain[plain.length - 3]!.includes("┴"));
		assert.ok(plain[plain.length - 1]!.startsWith("╰"));
		assert.ok(plain[plain.length - 1]!.endsWith("╯"));

		const fullText = plain.join("\n");
		assert.ok(fullText.includes("RUNNING"));
		assert.ok(fullText.includes("FINISHED"));
		assert.ok(fullText.includes("▸ ● bg1 build-app"));
		assert.ok(fullText.includes("✓ bg2 lint-check"));
		assert.ok(fullText.includes("bg1 · build-app"));
		assert.ok(fullText.includes("cmd: npm run build"));
		assert.ok(fullText.includes("follow: on"));
		assert.ok(fullText.includes("pid: 4242"));
		// ANSI sequences stripped in log output
		assert.ok(fullText.includes("compiling..."));
		assert.ok(fullText.includes("build output line 2"));
		assert.equal(closed, false);
	} finally {
		overlay.dispose();
	}
});

test("keyboard navigation: selection, zoom toggle, 2-step kill, clear finished, and log scroll", () => {
	const now = Date.now();
	const manyLines = Array.from({ length: 40 }, (_, i) => `log-line-${String(i + 1).padStart(2, "0")}`);
	const { manager, killedIds, getClearFinishedCalls } = createFakeManager([
		createFakeJob({
			id: "bg1",
			name: "server",
			command: "node server.js",
			status: "running",
			startedAt: now - 10_000,
			lines: manyLines,
		}),
		createFakeJob({
			id: "bg2",
			name: "tests",
			command: "npm test",
			status: "exited",
			exitCode: 0,
			startedAt: now - 20_000,
			endedAt: now - 15_000,
			lines: ["all tests passed"],
		}),
	]);

	const { tui } = createMockTui(24);
	let closed = false;
	const overlay = new BgOverlayComponent(tui, createMockTheme(), manager, () => {
		closed = true;
	});

	try {
		// Initial wide render shows bg1 at bottom of log (follow: on)
		let plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("log-line-40"));
		assert.ok(!plain.join("\n").includes("log-line-01"));

		// Scroll to top with 'g' -> follow turns off, shows log-line-01
		overlay.handleInput("g");
		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("follow: off"));
		assert.ok(plain.join("\n").includes("log-line-01"));

		// Scroll down 1 line with 'J', then back up with 'K'
		overlay.handleInput("J");
		plain = plainLines(overlay.render(96));
		assert.ok(!plain.join("\n").includes("log-line-01"));
		assert.ok(plain.join("\n").includes("log-line-02"));

		overlay.handleInput("K");
		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("log-line-01"));

		// Jump to bottom + follow on with 'G'
		overlay.handleInput("G");
		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("follow: on"));
		assert.ok(plain.join("\n").includes("log-line-40"));

		// Toggle follow off and back on with 'f'
		overlay.handleInput("f");
		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("follow: off"));
		overlay.handleInput("f");
		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("follow: on"));

		// Toggle zoom with 'z' and return with Escape
		overlay.handleInput("z");
		plain = plainLines(overlay.render(96));
		assert.ok(!plain[plain.length - 3]!.includes("┴"), "zoomed view should not have split divider");
		assert.ok(plain.join("\n").includes("bg1 · server"));
		overlay.handleInput("\x1b"); // Escape unzooms instead of closing
		assert.equal(closed, false);
		plain = plainLines(overlay.render(96));
		assert.ok(plain[plain.length - 3]!.includes("┴"), "Escape should return to split view");

		// Enter toggles zoom in wide mode too
		overlay.handleInput("\r");
		plain = plainLines(overlay.render(96));
		assert.ok(!plain[plain.length - 3]!.includes("┴"));
		overlay.handleInput("\r");
		plain = plainLines(overlay.render(96));
		assert.ok(plain[plain.length - 3]!.includes("┴"));

		// Move selection down with 'j' to bg2, then back up with 'k' to bg1
		overlay.handleInput("j");
		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("bg2 · tests"));
		assert.ok(plain.join("\n").includes("all tests passed"));

		overlay.handleInput("k");
		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("bg1 · server"));

		// 2-step kill confirmation with 'x' twice
		overlay.handleInput("x");
		assert.deepEqual(killedIds, []);
		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("Press x again to kill bg1 (server)"));

		overlay.handleInput("x");
		assert.deepEqual(killedIds, ["bg1"]);

		// Clear finished with 'c'
		overlay.handleInput("c");
		assert.equal(getClearFinishedCalls(), 1);
		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("No background tasks in this session."));

		// Close with 'q'
		overlay.handleInput("q");
		assert.equal(closed, true);
	} finally {
		overlay.dispose();
	}
});

test("mouse click on left-pane job row selects job and updates right-pane output", () => {
	const now = Date.now();
	const { manager } = createFakeManager([
		createFakeJob({
			id: "bg1",
			name: "first-job",
			status: "running",
			startedAt: now - 5000,
			lines: ["first output"],
		}),
		createFakeJob({
			id: "bg2",
			name: "second-job",
			status: "exited",
			exitCode: 0,
			startedAt: now - 10_000,
			endedAt: now - 8000,
			lines: ["second output"],
		}),
	]);

	const { tui } = createMockTui(24);
	const overlay = new BgOverlayComponent(tui, createMockTheme(), manager, () => {});

	try {
		const plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("first output"));

		// Find row index containing bg2 in left pane
		const bg2RowY = plain.findIndex((line) => line.includes("bg2 second-job"));
		assert.ok(bg2RowY > 0, "Expected to find bg2 row in rendered output");

		// Press on bg2 row in left pane
		const pressResult = overlay.handleMouse(
			createMouseEvent({ type: "press", button: "left", x: 5, y: bg2RowY }),
		);
		assert.deepEqual(pressResult, { handled: true, render: true });

		const afterPress = plainLines(overlay.render(96));
		assert.ok(afterPress.join("\n").includes("bg2 · second-job"));
		assert.ok(afterPress.join("\n").includes("second output"));

		// Single click after press does not zoom
		const singleClick = overlay.handleMouse(
			createMouseEvent({ type: "click", button: "left", x: 5, y: bg2RowY, clickCount: 1 }),
		);
		assert.deepEqual(singleClick, { handled: true, render: false });

		// Double click toggles zoom
		const dblClick = overlay.handleMouse(
			createMouseEvent({ type: "click", button: "left", x: 5, y: bg2RowY, clickCount: 2 }),
		);
		assert.deepEqual(dblClick, { handled: true, render: true });
		const zoomed = plainLines(overlay.render(96));
		assert.ok(!zoomed[zoomed.length - 3]!.includes("┴"));
	} finally {
		overlay.dispose();
	}
});

test("mouse wheel in right pane scrolls logs and toggles follow; wheel in left pane moves selection", () => {
	const now = Date.now();
	const manyLines = Array.from({ length: 40 }, (_, i) => `entry-${String(i + 1).padStart(2, "0")}`);
	const { manager } = createFakeManager([
		createFakeJob({
			id: "bg1",
			name: "alpha",
			status: "running",
			startedAt: now - 5000,
			lines: manyLines,
		}),
		createFakeJob({
			id: "bg2",
			name: "beta",
			status: "running",
			startedAt: now - 10_000,
			lines: ["beta-only-line"],
		}),
	]);

	const { tui } = createMockTui(24);
	const overlay = new BgOverlayComponent(tui, createMockTheme(), manager, () => {});

	try {
		let plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("entry-40"));
		assert.ok(plain.join("\n").includes("follow: on"));

		// Wheel up in right pane (x = 50 > leftPaneEndX)
		const upRes = overlay.handleMouse(
			createMouseEvent({ type: "wheel", x: 50, y: 8, wheelDelta: -1 }),
		);
		assert.deepEqual(upRes, { handled: true, render: true });

		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("follow: off"));
		assert.ok(!plain.join("\n").includes("entry-40"));
		assert.ok(plain.join("\n").includes("entry-37"));

		// Wheel down in right pane back to bottom -> follow turns back on
		const downRes = overlay.handleMouse(
			createMouseEvent({ type: "wheel", x: 50, y: 8, wheelDelta: 1 }),
		);
		assert.deepEqual(downRes, { handled: true, render: true });

		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("follow: on"));
		assert.ok(plain.join("\n").includes("entry-40"));

		// Wheel down in left pane (x = 5 <= leftPaneEndX) -> selects bg2
		const leftDown = overlay.handleMouse(
			createMouseEvent({ type: "wheel", x: 5, y: 5, wheelDelta: 1 }),
		);
		assert.deepEqual(leftDown, { handled: true, render: true });

		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("bg2 · beta"));
		assert.ok(plain.join("\n").includes("beta-only-line"));

		// Wheel up in left pane -> back to bg1
		const leftUp = overlay.handleMouse(
			createMouseEvent({ type: "wheel", x: 5, y: 5, wheelDelta: -1 }),
		);
		assert.deepEqual(leftUp, { handled: true, render: true });

		plain = plainLines(overlay.render(96));
		assert.ok(plain.join("\n").includes("bg1 · alpha"));
	} finally {
		overlay.dispose();
	}
});

test("narrow mode (< 72) shows list view first, Enter opens detail, Esc returns to list, second Esc closes", () => {
	const { manager } = createFakeManager([
		createFakeJob({
			id: "bg1",
			name: "worker",
			command: "node worker.js",
			status: "running",
			lines: ["worker ready"],
		}),
	]);

	const { tui } = createMockTui(24);
	let closed = false;
	const overlay = new BgOverlayComponent(tui, createMockTheme(), manager, () => {
		closed = true;
	});

	try {
		const width = 60;
		// List view first
		let lines = overlay.render(width);
		let plain = plainLines(lines);
		for (const line of lines) {
			assert.ok(visibleWidth(line) <= width, `Narrow line exceeded width ${width}`);
		}
		assert.ok(plain.join("\n").includes("RUNNING"));
		assert.ok(plain.join("\n").includes("bg1 worker"));
		assert.ok(!plain.join("\n").includes("worker ready"));
		assert.ok(!plain[plain.length - 3]!.includes("┴"));

		// Enter drills down into detail view
		overlay.handleInput("\r");
		lines = overlay.render(width);
		plain = plainLines(lines);
		for (const line of lines) {
			assert.ok(visibleWidth(line) <= width, `Narrow detail line exceeded width ${width}`);
		}
		assert.ok(plain.join("\n").includes("bg1 · worker"));
		assert.ok(plain.join("\n").includes("worker ready"));

		// First Escape returns to list view
		overlay.handleInput("\x1b");
		assert.equal(closed, false);
		plain = plainLines(overlay.render(width));
		assert.ok(plain.join("\n").includes("RUNNING"));
		assert.ok(!plain.join("\n").includes("worker ready"));

		// Second Escape closes overlay
		overlay.handleInput("\x1b");
		assert.equal(closed, true);
	} finally {
		overlay.dispose();
	}
});
