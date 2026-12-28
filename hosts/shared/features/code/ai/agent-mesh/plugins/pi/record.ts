import { execFile } from "node:child_process";
import { homedir } from "node:os";
import { promisify } from "node:util";
import {
	WriteQueue,
	isDeviceName,
	loadMeshClientConfig,
	recordPath,
	removeFallback,
	removeFallbackSync,
	resolveIdentity,
	saveFallback,
	writeAtomic,
	writeAtomicSync,
} from "./files.ts";

const execFileAsync = promisify(execFile);

export type AgentState = "busy" | "idle" | "waiting" | "ended";

export type PiMode = "tui" | "rpc";

export type TmuxLocation = { socket: string; session: string; window: string; pane: string };

export type AgentRecord = {
	v: 1;
	client_type: "pi";
	device: string;
	agent_id: string;
	session_id: string;
	started_at: number;
	name: string;
	state: AgentState;
	cwd: string;
	pid: number;
	updated_at: number;
	data: { title: string | null; mode: PiMode; tmux?: TmuxLocation };
};

export type Identity = {
	device: string;
	root: string;
	agentId: string;
	startedAt: number;
	pid: number;
};

export type RecordFields = {
	sessionId: string;
	state: AgentState;
	cwd: string;
	title: string;
	mode: PiMode;
	tmux: TmuxLocation | undefined;
	updatedAt: number;
};

const REFRESH_MS = 5000;

function basename(filePath: string): string {
	const parts = filePath.split("/").filter((part) => part !== "");
	return parts[parts.length - 1] ?? filePath;
}

export function defaultName(cwd: string, sessionId: string): string {
	const suffix = sessionId.replace(/-/g, "").slice(-7);
	return `${basename(cwd)}-${suffix}`;
}

export function agentName(title: string, cwd: string, sessionId: string): string {
	return title !== "" ? title : defaultName(cwd, sessionId);
}

// Fixed key order so equal content produces identical text.
export function buildRecord(identity: Identity, fields: RecordFields): AgentRecord {
	const data: AgentRecord["data"] = {
		title: fields.title !== "" ? fields.title : null,
		mode: fields.mode,
	};
	if (fields.tmux !== undefined) data.tmux = fields.tmux;
	return {
		v: 1,
		client_type: "pi",
		device: identity.device,
		agent_id: identity.agentId,
		session_id: fields.sessionId,
		started_at: identity.startedAt,
		name: agentName(fields.title, fields.cwd, fields.sessionId),
		state: fields.state,
		cwd: fields.cwd,
		pid: identity.pid,
		updated_at: fields.updatedAt,
		data,
	};
}

export function recordText(record: AgentRecord): string {
	return `${JSON.stringify(record)}\n`;
}

// Interactive TUI and RPC hosts (such as T3 Code) register as top-level mesh agents;
// headless `pi -p`, `--mode json`, and subagents (`hasUI: false`) stay excluded.
export function isInteractiveTui(ctx: { hasUI?: boolean; mode?: string }): boolean {
	return ctx.hasUI === true && (ctx.mode === undefined || ctx.mode === "tui" || ctx.mode === "rpc");
}

export async function findTmux(env: NodeJS.ProcessEnv = process.env): Promise<TmuxLocation | undefined> {
	const socket = (env.TMUX ?? "").split(",")[0] ?? "";
	const pane = env.TMUX_PANE ?? "";
	if (socket === "" || pane === "") return undefined;
	try {
		const { stdout } = await execFileAsync(
			"tmux",
			["display-message", "-p", "-t", pane, "#{session_name}\t#{window_index}"],
			{ timeout: 2000 },
		);
		const text = stdout.trimEnd();
		const cut = text.lastIndexOf("\t");
		if (cut < 0) return undefined;
		return { socket, session: text.slice(0, cut), window: text.slice(cut + 1), pane };
	} catch {
		return undefined;
	}
}

export type SessionStartContext = {
	hasUI?: boolean;
	mode?: string;
	cwd: string;
	sessionId: string;
	title?: string;
};

export type SessionSwitchContext = {
	cwd: string;
	sessionId: string;
	title?: string;
};

export type AgentMeshSessionOptions = {
	env?: NodeJS.ProcessEnv;
	home?: string;
	pid?: number;
	now?: () => number;
	refreshMs?: number;
	writeQueue?: WriteQueue;
	detectTmux?: (env: NodeJS.ProcessEnv) => Promise<TmuxLocation | undefined>;
	getTitle?: () => string;
	onActivated?: (identity: Identity) => Promise<void> | void;
	onAgentEnd?: () => Promise<void> | void;
	onShutdown?: () => void;
};

export class AgentMeshSession {
	identity: Identity | undefined = undefined;
	isBusy = false;
	isEnded = false;
	readonly writeQueue: WriteQueue;

	private readonly env: NodeJS.ProcessEnv;
	private readonly home: string;
	private readonly pid: number;
	private readonly now: () => number;
	private readonly refreshMs: number;
	private readonly detectTmux: (env: NodeJS.ProcessEnv) => Promise<TmuxLocation | undefined>;
	private readonly getTitle?: () => string;
	private readonly onActivated?: (identity: Identity) => Promise<void> | void;
	private readonly onAgentEnd?: () => Promise<void> | void;
	private readonly onShutdown?: () => void;

	private cwd = "";
	private sessionId = "";
	private title = "";
	private mode: PiMode = "tui";
	private tmux: TmuxLocation | undefined = undefined;
	private lastKey = "";
	private lastText = "";
	private refreshTimer: ReturnType<typeof setInterval> | undefined = undefined;
	private readonly pendingWaiting = new Set<string>();

	constructor(options: AgentMeshSessionOptions = {}) {
		this.env = options.env ?? process.env;
		this.home = options.home ?? homedir();
		this.pid = options.pid ?? process.pid;
		this.now = options.now ?? (() => Date.now());
		this.refreshMs = options.refreshMs ?? REFRESH_MS;
		this.writeQueue = options.writeQueue ?? new WriteQueue();
		this.detectTmux = options.detectTmux ?? findTmux;
		this.getTitle = options.getTitle;
		this.onActivated = options.onActivated;
		this.onAgentEnd = options.onAgentEnd;
		this.onShutdown = options.onShutdown;
	}

	async sessionStart(ctx: SessionStartContext): Promise<boolean> {
		if (!isInteractiveTui(ctx)) return false;
		const cfg = await loadMeshClientConfig(this.env, this.home);
		if (cfg === undefined) return false;
		const { device, root } = cfg;
		if (!isDeviceName(device)) return false;
		if (!Number.isInteger(this.pid) || this.pid < 1) return false;

		if (this.identity !== undefined && !this.isEnded) {
			await this.sessionSwitch({ cwd: ctx.cwd, sessionId: ctx.sessionId, title: ctx.title });
			return true;
		}

		const now = Math.floor(this.now());
		const { agentId, startedAt } = await resolveIdentity(root, device, this.pid, now);
		const identity: Identity = { device, root, agentId, startedAt, pid: this.pid };
		this.identity = identity;
		this.isEnded = false;
		this.isBusy = false;
		this.pendingWaiting.clear();
		this.lastKey = "";
		this.lastText = "";

		void this.writeQueue.enqueue(() => saveFallback(root, this.pid, { agentId, startedAt }));

		this.mode = ctx.mode === "rpc" ? "rpc" : "tui";
		this.tmux = await this.detectTmux(this.env);
		this.cwd = ctx.cwd;
		this.sessionId = ctx.sessionId;
		this.title = this.mode === "rpc" ? "" : (ctx.title ?? "");

		this.clearRefresh();
		this.refreshTimer = setInterval(() => {
			const current = this.identity;
			if (current === undefined || this.isEnded) return;
			if (this.mode !== "rpc") {
				const latestTitle = this.getTitle?.();
				if (latestTitle !== undefined && latestTitle !== this.title) {
					this.title = latestTitle;
					void this.emit();
					return;
				}
			}
			void this.writeQueue.enqueue(async () => {
				if (this.isEnded || this.lastText === "") return;
				await writeAtomic(recordPath(current.root, current.device, current.agentId), this.lastText);
			});
		}, this.refreshMs);
		this.refreshTimer.unref?.();

		await this.emit();
		await this.onActivated?.(identity);
		return true;
	}

	async sessionSwitch(ctx: SessionSwitchContext): Promise<void> {
		if (this.identity === undefined || this.isEnded) return;
		this.cwd = ctx.cwd;
		this.sessionId = ctx.sessionId;
		this.title = this.mode === "rpc" ? "" : (ctx.title ?? "");
		this.pendingWaiting.clear();
		this.lastKey = "";
		await this.emit();
	}

	async agentStart(title?: string): Promise<void> {
		if (this.identity === undefined || this.isEnded) return;
		if (this.mode !== "rpc" && title !== undefined) this.title = title;
		this.isBusy = true;
		await this.emit();
	}

	async turnStart(title?: string): Promise<void> {
		if (this.identity === undefined || this.isEnded) return;
		if (this.mode !== "rpc" && title !== undefined) this.title = title;
		this.isBusy = true;
		await this.emit();
	}

	async toolCall(toolName: string, toolCallId: string): Promise<void> {
		if (this.identity === undefined || this.isEnded) return;
		if (toolName !== "ask_user") return;
		this.pendingWaiting.add(toolCallId);
		await this.emit();
	}

	async toolResult(toolCallId: string): Promise<void> {
		if (this.identity === undefined || this.isEnded) return;
		if (this.pendingWaiting.delete(toolCallId)) {
			await this.emit();
		}
	}

	async agentEnd(): Promise<void> {
		if (this.identity === undefined || this.isEnded) return;
		this.isBusy = false;
		this.pendingWaiting.clear();
		await this.emit();
		void Promise.resolve(this.onAgentEnd?.()).catch(() => undefined);
	}

	async sessionShutdown(): Promise<void> {
		this.clearRefresh();
		this.onShutdown?.();
		const identity = this.identity;
		if (identity === undefined || this.isEnded) return;
		this.isEnded = true;
		const ended = recordText(
			buildRecord(identity, {
				sessionId: this.sessionId,
				state: "ended",
				cwd: this.cwd,
				title: this.title,
				mode: this.mode,
				tmux: this.tmux,
				updatedAt: Math.floor(this.now()),
			}),
		);
		void this.writeQueue.enqueue(() =>
			writeAtomic(recordPath(identity.root, identity.device, identity.agentId), ended),
		);
		void this.writeQueue.enqueue(() => removeFallback(identity.root, identity.pid));
		await this.writeQueue.settled();
	}

	processExitSync(): void {
		this.clearRefresh();
		this.onShutdown?.();
		const identity = this.identity;
		if (identity === undefined || this.isEnded) return;
		this.isEnded = true;
		const ended = recordText(
			buildRecord(identity, {
				sessionId: this.sessionId,
				state: "ended",
				cwd: this.cwd,
				title: this.title,
				mode: this.mode,
				tmux: this.tmux,
				updatedAt: Math.floor(this.now()),
			}),
		);
		try {
			writeAtomicSync(recordPath(identity.root, identity.device, identity.agentId), ended);
		} catch {
			// Best effort on process exit.
		}
		try {
			removeFallbackSync(identity.root, identity.pid);
		} catch {
			// Best effort on process exit.
		}
	}

	private clearRefresh(): void {
		if (this.refreshTimer !== undefined) {
			clearInterval(this.refreshTimer);
			this.refreshTimer = undefined;
		}
	}

	private async emit(): Promise<void> {
		const identity = this.identity;
		if (identity === undefined || this.isEnded) return;
		const state: AgentState = this.pendingWaiting.size > 0 ? "waiting" : this.isBusy ? "busy" : "idle";
		const key = `${this.sessionId}|${state}|${this.title}|${this.cwd}|${this.mode}`;
		if (key === this.lastKey) return;
		this.lastKey = key;
		const text = recordText(
			buildRecord(identity, {
				sessionId: this.sessionId,
				state,
				cwd: this.cwd,
				title: this.title,
				mode: this.mode,
				tmux: this.tmux,
				updatedAt: Math.floor(this.now()),
			}),
		);
		this.lastText = text;
		void this.writeQueue.enqueue(async () => {
			if (this.isEnded) return;
			await writeAtomic(recordPath(identity.root, identity.device, identity.agentId), text);
		});
	}
}
