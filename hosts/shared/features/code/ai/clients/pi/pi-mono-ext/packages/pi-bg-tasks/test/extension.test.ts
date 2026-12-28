import assert from "node:assert/strict";
import test from "node:test";
import { createEventBus, type ExtensionAPI, type ExtensionContext } from "@earendil-works/pi-coding-agent";
import piBgTasksExtension from "../src/index.ts";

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

function createHarness() {
	const events = createEventBus();
	const handlers = new Map<string, (...args: any[]) => any>();
	const tools = new Map<string, any>();
	const commands = new Map<string, any>();
	const sentMessages: any[] = [];

	const pi = {
		events,
		on(event: string, handler: (...args: any[]) => any) {
			handlers.set(event, handler);
		},
		registerTool(tool: any) {
			tools.set(tool.name, tool);
		},
		registerCommand(name: string, command: any) {
			commands.set(name, command);
		},
		sendMessage(...args: any[]) {
			sentMessages.push(args);
		},
	} as unknown as ExtensionAPI;

	piBgTasksExtension(pi);

	return { pi, events, handlers, tools, commands, sentMessages };
}

function createContext(overrides?: { customImpl?: (...args: any[]) => Promise<void> }) {
	const setWidgetCalls: any[] = [];
	const customCalls: any[] = [];
	const notifyCalls: any[] = [];

	const ctx = {
		hasUI: true,
		mode: "tui",
		cwd: process.cwd(),
		ui: {
			setWidget(...args: any[]) {
				setWidgetCalls.push(args);
			},
			custom(...args: any[]) {
				customCalls.push(args);
				if (overrides?.customImpl) {
					return overrides.customImpl(...args);
				}
				return Promise.resolve();
			},
			notify(...args: any[]) {
				notifyCalls.push(args);
			},
		},
	} as unknown as ExtensionContext;

	return { ctx, setWidgetCalls, customCalls, notifyCalls };
}

test("pi-bg-tasks never calls setWidget, emits state updates, and responds to query", async () => {
	const { events, handlers, tools } = createHarness();
	const { ctx, setWidgetCalls } = createContext();

	const states: Array<{ runningCount: number }> = [];
	events.on("pi-bg-tasks:state", (data) => {
		states.push(data as { runningCount: number });
	});

	handlers.get("session_start")!({}, ctx);
	assert.deepEqual(states, [{ runningCount: 0 }]);
	assert.equal(setWidgetCalls.length, 0);

	// Query returns current state immediately
	events.emit("pi-bg-tasks:query", undefined);
	assert.deepEqual(states, [{ runningCount: 0 }, { runningCount: 0 }]);

	// Start a short-lived background job
	const bgRun = tools.get("bg_run");
	assert.ok(bgRun);
	await bgRun.execute("call-1", { command: "sleep 0.15", name: "quick" }, undefined, undefined, ctx);

	await waitFor(() => states.some((s) => s.runningCount === 1));
	events.emit("pi-bg-tasks:query", undefined);
	assert.equal(states[states.length - 1]!.runningCount, 1);

	// Wait for the job to finish
	await waitFor(() => states[states.length - 1]!.runningCount === 0);
	assert.equal(setWidgetCalls.length, 0);

	// Shutdown emits 0 and unsubscribes from query
	handlers.get("session_shutdown")!({}, ctx);
	assert.equal(states[states.length - 1]!.runningCount, 0);
	const countAfterShutdown = states.length;
	events.emit("pi-bg-tasks:query", undefined);
	assert.equal(states.length, countAfterShutdown);
	assert.equal(setWidgetCalls.length, 0);
});

test("pi-bg-tasks opens overlay on pi-bg-tasks:open and guards against re-entry", async () => {
	const { events, handlers } = createHarness();
	let resolveOverlay: (() => void) | null = null;
	const { ctx, customCalls } = createContext({
		customImpl: () =>
			new Promise<void>((resolve) => {
				resolveOverlay = resolve;
			}),
	});

	handlers.get("session_start")!({}, ctx);

	events.emit("pi-bg-tasks:open", undefined);
	assert.equal(customCalls.length, 1);

	// Re-emitting while overlay is open does not stack another overlay
	events.emit("pi-bg-tasks:open", undefined);
	assert.equal(customCalls.length, 1);

	// Once closed, emitting again opens a new overlay
	resolveOverlay!();
	await Promise.resolve();
	await Promise.resolve();

	events.emit("pi-bg-tasks:open", undefined);
	assert.equal(customCalls.length, 2);

	// Clean up
	resolveOverlay!();
	await Promise.resolve();
	handlers.get("session_shutdown")!({}, ctx);

	// After shutdown, pi-bg-tasks:open is ignored
	events.emit("pi-bg-tasks:open", undefined);
	assert.equal(customCalls.length, 2);
});
