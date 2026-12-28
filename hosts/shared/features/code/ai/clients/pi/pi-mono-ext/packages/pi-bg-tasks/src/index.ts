import type { ExtensionAPI, ExtensionCommandContext, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { type BgJobSnapshot, BgTaskManager, formatDuration } from "./manager.ts";
import { BgOverlayComponent } from "./overlay.ts";

const BG_TASKS_STATE_EVENT = "pi-bg-tasks:state";
const BG_TASKS_QUERY_EVENT = "pi-bg-tasks:query";
const BG_TASKS_OPEN_EVENT = "pi-bg-tasks:open";

function formatJobSummaryLine(job: BgJobSnapshot): string {
	const elapsed = formatDuration((job.endedAt ?? Date.now()) - job.startedAt);
	const status =
		job.status === "running"
			? "running"
			: job.status === "exited"
				? `exit ${job.exitCode ?? "?"}`
				: job.status === "killed"
					? "killed"
					: `error: ${job.errorMessage ?? "unknown"}`;
	return `${job.id} [${status}, ${elapsed}] ${job.name} (${job.command})`;
}

export default function (pi: ExtensionAPI) {
	let currentCtx: ExtensionContext | null = null;
	let shuttingDown = false;
	let overlayOpen = false;
	let lastEmittedRunningCount: number | null = null;
	let unsubQuery: (() => void) | null = null;
	let unsubOpen: (() => void) | null = null;

	const emitState = (force = false, overrideCount?: number) => {
		const runningCount = overrideCount ?? manager.runningCount();
		if (!force && runningCount === lastEmittedRunningCount) {
			return;
		}
		lastEmittedRunningCount = runningCount;
		pi.events.emit(BG_TASKS_STATE_EVENT, { runningCount });
	};

	const openBgOverlay = async (ctx: ExtensionContext, initialJobId?: string): Promise<void> => {
		if (overlayOpen || shuttingDown || !ctx.hasUI || ctx.mode !== "tui") {
			return;
		}
		overlayOpen = true;
		try {
			await ctx.ui.custom<void>(
				(tui, theme, _keybindings, done) => new BgOverlayComponent(tui, theme, manager, done, initialJobId),
				{
					overlay: true,
					overlayOptions: {
						width: "88%",
						maxHeight: "85%",
						anchor: "center",
					},
				},
			);
		} finally {
			overlayOpen = false;
		}
	};

	const ensureEventSubscriptions = () => {
		if (!unsubQuery) {
			unsubQuery = pi.events.on(BG_TASKS_QUERY_EVENT, () => {
				if (!shuttingDown) {
					emitState(true);
				}
			});
		}
		if (!unsubOpen) {
			unsubOpen = pi.events.on(BG_TASKS_OPEN_EVENT, () => {
				if (currentCtx) {
					void openBgOverlay(currentCtx);
				}
			});
		}
	};

	const unsubscribeEvents = () => {
		unsubQuery?.();
		unsubQuery = null;
		unsubOpen?.();
		unsubOpen = null;
	};

	const manager = new BgTaskManager({
		onUpdate: () => {
			if (!shuttingDown) {
				emitState(false);
			}
		},
		onWake: (event) => {
			if (shuttingDown) return;
			const lines = [
				`Background job ${event.job.id} (${event.job.name}) matched /${event.pattern}/ (wake ${event.wakeCount}/${event.maxWakes}, still running):`,
				...event.matchedLines,
			];
			pi.sendMessage(
				{
					customType: "pi-bg-tasks",
					content: lines.join("\n"),
					display: false,
					details: { kind: "wake", jobId: event.job.id, pattern: event.pattern, wakeCount: event.wakeCount },
				},
				{ triggerTurn: true, deliverAs: "followUp" },
			);
		},
		onExit: (job, tail) => {
			if (shuttingDown) return;
			const elapsed = formatDuration((job.endedAt ?? Date.now()) - job.startedAt);
			const statusLabel =
				job.status === "exited"
					? `exit ${job.exitCode ?? "?"}`
					: job.status === "killed"
						? "killed"
						: `error: ${job.errorMessage ?? "unknown"}`;

			const parts = [
				`Background job finished: ${job.id} [${statusLabel}, ${elapsed}] ${job.name}`,
				`command: ${job.command}`,
				`log: ${job.logPath}`,
			];
			if (tail.length > 0) {
				parts.push("Last lines:", ...tail);
			} else {
				parts.push("(no output)");
			}

			pi.sendMessage(
				{
					customType: "pi-bg-tasks",
					content: parts.join("\n"),
					display: false,
					details: { kind: "exit", jobId: job.id, status: job.status, exitCode: job.exitCode, logPath: job.logPath },
				},
				{ triggerTurn: true, deliverAs: "followUp" },
			);
		},
	});

	ensureEventSubscriptions();

	pi.on("session_start", (_event, ctx) => {
		shuttingDown = false;
		currentCtx = ctx;
		ensureEventSubscriptions();
		emitState(true);
	});

	pi.on("session_shutdown", () => {
		shuttingDown = true;
		unsubscribeEvents();
		emitState(true, 0);
		manager.killAll();
		currentCtx = null;
	});

	pi.registerTool({
		name: "bg_run",
		label: "Background Run",
		description:
			"Start a shell command in the background and return immediately with a job id. Output is saved to a log file, and you are automatically notified when the command exits or when wake_on matches.",
		promptSnippet: "Run long shell commands (builds, downloads, long test suites, servers) in the background",
		promptGuidelines: [
			"Use bg_run instead of bash for long-running commands (over ~30s), servers, watchers, large downloads, or full test suites.",
			"After starting a job with bg_run, do not poll or sleep waiting for it; continue independent work or end your turn and wait for the automatic completion notification.",
			"Do not redirect bg_run output to a file (> file, 2>&1, nohup); bg_run already captures stdout and stderr to the job log.",
			"Use bg_status to inspect running/finished jobs or tail logs, and bg_kill to stop a running job.",
		],
		parameters: Type.Object({
			command: Type.String({ description: "Shell command to run in the background" }),
			cwd: Type.Optional(Type.String({ description: "Working directory (defaults to session cwd)" })),
			name: Type.Optional(Type.String({ description: "Short human-readable job label" })),
			wake_on: Type.Optional(
				Type.String({
					description: "Optional regex; wakes you while running when an output line matches (batched, max 10 wakes)",
				}),
			),
		}),
		async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
			currentCtx = ctx;
			const job = manager.start({
				command: params.command,
				cwd: params.cwd ?? ctx.cwd,
				name: params.name,
				wakeOn: params.wake_on,
			});
			return {
				content: [
					{
						type: "text",
						text: `Started ${job.id} (${job.name}); log: ${job.logPath}. You will be notified automatically when it exits.`,
					},
				],
				details: { job },
			};
		},
	});

	pi.registerTool({
		name: "bg_status",
		label: "Background Status",
		description: "List all background jobs, or show one job's state and the tail of its log.",
		parameters: Type.Object({
			id: Type.Optional(Type.String({ description: "Job id such as bg1; omit to list all jobs" })),
			lines: Type.Optional(Type.Number({ description: "Number of trailing log lines to include (default 20)" })),
		}),
		async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
			currentCtx = ctx;
			if (!params.id) {
				const jobs = manager.list();
				if (jobs.length === 0) {
					return { content: [{ type: "text", text: "No background jobs." }], details: { jobs: [] } };
				}
				const text = jobs.map(formatJobSummaryLine).join("\n");
				return { content: [{ type: "text", text }], details: { jobs } };
			}

			const job = manager.get(params.id);
			if (!job) {
				return {
					content: [{ type: "text", text: `Unknown background job: ${params.id}` }],
					details: { job: null },
					isError: true,
				};
			}

			const tail = manager.getTail(job.id, params.lines ?? 20);
			const lines = [
				formatJobSummaryLine(job),
				`cwd: ${job.cwd}`,
				`log: ${job.logPath}`,
				...(tail.length > 0 ? ["--- tail ---", ...tail] : ["(no output)"]),
			];
			return { content: [{ type: "text", text: lines.join("\n") }], details: { job, tail } };
		},
	});

	pi.registerTool({
		name: "bg_kill",
		label: "Background Kill",
		description: "Stop a running background job and its child process group.",
		parameters: Type.Object({
			id: Type.String({ description: "Job id such as bg1" }),
		}),
		async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
			currentCtx = ctx;
			const job = manager.get(params.id);
			if (!job) {
				return {
					content: [{ type: "text", text: `Unknown background job: ${params.id}` }],
					details: { job: null },
					isError: true,
				};
			}
			if (job.status !== "running") {
				return {
					content: [{ type: "text", text: `${job.id} is already ${job.status}.` }],
					details: { job },
				};
			}
			const updated = manager.kill(params.id);
			return {
				content: [{ type: "text", text: `Stopping ${updated.id} (${updated.name}).` }],
				details: { job: updated },
			};
		},
	});

	pi.registerCommand("bg", {
		description: "Open live background task viewer, or run `/bg kill <id>` / `/bg clear` / `/bg <id>`",
		handler: async (rawArgs: string, ctx: ExtensionCommandContext) => {
			currentCtx = ctx;
			const args = rawArgs.trim();

			if (args === "clear") {
				const removed = manager.clearFinished();
				ctx.ui.notify(`Cleared ${removed} finished background task(s).`, "info");
				return;
			}

			if (args.startsWith("kill ")) {
				const id = args.slice(5).trim();
				try {
					const job = manager.kill(id);
					ctx.ui.notify(`Stopping ${job.id} (${job.name}).`, "info");
				} catch (err) {
					ctx.ui.notify(err instanceof Error ? err.message : String(err), "error");
				}
				return;
			}

			if (ctx.mode !== "tui") {
				const jobs = manager.list();
				const msg = jobs.length === 0 ? "No background jobs." : jobs.map(formatJobSummaryLine).join("\n");
				ctx.ui.notify(msg, "info");
				return;
			}

			const initialJobId = args && manager.get(args) ? args : undefined;
			await openBgOverlay(ctx, initialJobId);
		},
	});
}
