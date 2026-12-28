import { type ChildProcess, spawn } from "node:child_process";
import { createWriteStream, mkdirSync, readFileSync, type WriteStream } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

export type BgJobStatus = "running" | "exited" | "killed" | "error";

export interface BgJobSnapshot {
	id: string;
	name: string;
	command: string;
	cwd: string;
	logPath: string;
	pid: number | null;
	status: BgJobStatus;
	exitCode: number | null;
	signal: NodeJS.Signals | null;
	errorMessage: string | null;
	startedAt: number;
	endedAt: number | null;
	wakeOn: string | null;
	wakeCount: number;
	totalLines: number;
	lastLine: string;
}

export interface BgStartOptions {
	command: string;
	cwd: string;
	name?: string;
	wakeOn?: string;
}

export interface BgWakeEvent {
	job: BgJobSnapshot;
	pattern: string;
	matchedLines: string[];
	wakeCount: number;
	maxWakes: number;
}

export interface BgManagerOptions {
	logDir?: string;
	shell?: string;
	maxBufferLines?: number;
	maxWakesPerJob?: number;
	wakeBatchMs?: number;
	killGraceMs?: number;
	onUpdate?: (job: BgJobSnapshot) => void;
	onWake?: (event: BgWakeEvent) => void;
	onExit?: (job: BgJobSnapshot, tail: string[]) => void;
}

interface InternalJob {
	id: string;
	name: string;
	command: string;
	cwd: string;
	logPath: string;
	child: ChildProcess;
	logStream: WriteStream;
	status: BgJobStatus;
	exitCode: number | null;
	signal: NodeJS.Signals | null;
	errorMessage: string | null;
	startedAt: number;
	endedAt: number | null;
	wakeOnRaw: string | null;
	wakeRegex: RegExp | null;
	wakeCount: number;
	pendingWakeLines: string[];
	wakeTimer: ReturnType<typeof setTimeout> | null;
	killTimer: ReturnType<typeof setTimeout> | null;
	lines: string[];
	totalLines: number;
	partialStdout: string;
	partialStderr: string;
	notifiedExit: boolean;
}

const DEFAULT_MAX_BUFFER_LINES = 2000;
const DEFAULT_MAX_WAKES = 10;
const DEFAULT_WAKE_BATCH_MS = 1000;
const DEFAULT_KILL_GRACE_MS = 3000;
const EXIT_TAIL_LINES = 30;

export function formatDuration(ms: number): string {
	const totalSec = Math.max(0, Math.floor(ms / 1000));
	const h = Math.floor(totalSec / 3600);
	const m = Math.floor((totalSec % 3600) / 60);
	const s = totalSec % 60;
	if (h > 0) return `${h}h${m}m${s}s`;
	if (m > 0) return `${m}m${s}s`;
	return `${s}s`;
}

function defaultJobName(command: string): string {
	const oneLine = command.replace(/\s+/g, " ").trim();
	return oneLine.length <= 40 ? oneLine : `${oneLine.slice(0, 37)}...`;
}

export class BgTaskManager {
	private readonly logDir: string;
	private readonly shell: string;
	private readonly maxBufferLines: number;
	private readonly maxWakesPerJob: number;
	private readonly wakeBatchMs: number;
	private readonly killGraceMs: number;
	private readonly onUpdate?: (job: BgJobSnapshot) => void;
	private readonly onWake?: (event: BgWakeEvent) => void;
	private readonly onExit?: (job: BgJobSnapshot, tail: string[]) => void;

	private readonly jobs = new Map<string, InternalJob>();
	private readonly listeners = new Set<() => void>();
	private nextId = 1;

	constructor(options: BgManagerOptions = {}) {
		this.logDir = options.logDir ?? join(tmpdir(), "pi-bg-tasks");
		this.shell = options.shell ?? process.env.SHELL ?? "/bin/sh";
		this.maxBufferLines = options.maxBufferLines ?? DEFAULT_MAX_BUFFER_LINES;
		this.maxWakesPerJob = options.maxWakesPerJob ?? DEFAULT_MAX_WAKES;
		this.wakeBatchMs = options.wakeBatchMs ?? DEFAULT_WAKE_BATCH_MS;
		this.killGraceMs = options.killGraceMs ?? DEFAULT_KILL_GRACE_MS;
		this.onUpdate = options.onUpdate;
		this.onWake = options.onWake;
		this.onExit = options.onExit;
	}

	subscribe(listener: () => void): () => void {
		this.listeners.add(listener);
		return () => {
			this.listeners.delete(listener);
		};
	}

	private emitChange(job: InternalJob): void {
		const snap = this.toSnapshot(job);
		this.onUpdate?.(snap);
		for (const listener of this.listeners) {
			listener();
		}
	}

	start(options: BgStartOptions): BgJobSnapshot {
		const command = options.command.trim();
		if (!command) {
			throw new Error("command must not be empty");
		}

		let wakeRegex: RegExp | null = null;
		const wakeOnRaw = options.wakeOn?.trim() || null;
		if (wakeOnRaw) {
			try {
				wakeRegex = new RegExp(wakeOnRaw);
			} catch (err) {
				const msg = err instanceof Error ? err.message : String(err);
				throw new Error(`Invalid wake_on regex "${wakeOnRaw}": ${msg}`);
			}
		}

		mkdirSync(this.logDir, { recursive: true });
		const id = `bg${this.nextId++}`;
		const cwd = resolve(options.cwd);
		const name = options.name?.trim() || defaultJobName(command);
		const logPath = join(this.logDir, `${process.pid}-${id}.log`);
		const logStream = createWriteStream(logPath, { flags: "a" });

		const child = spawn(this.shell, ["-c", command], {
			cwd,
			detached: true,
			stdio: ["ignore", "pipe", "pipe"],
			env: process.env,
		});

		const job: InternalJob = {
			id,
			name,
			command,
			cwd,
			logPath,
			child,
			logStream,
			status: "running",
			exitCode: null,
			signal: null,
			errorMessage: null,
			startedAt: Date.now(),
			endedAt: null,
			wakeOnRaw,
			wakeRegex,
			wakeCount: 0,
			pendingWakeLines: [],
			wakeTimer: null,
			killTimer: null,
			lines: [],
			totalLines: 0,
			partialStdout: "",
			partialStderr: "",
			notifiedExit: false,
		};

		this.jobs.set(id, job);

		child.stdout?.on("data", (chunk: Buffer) => {
			logStream.write(chunk);
			this.ingestChunk(job, chunk.toString("utf8"), "stdout");
		});

		child.stderr?.on("data", (chunk: Buffer) => {
			logStream.write(chunk);
			this.ingestChunk(job, chunk.toString("utf8"), "stderr");
		});

		child.on("error", (err) => {
			job.errorMessage = err.message;
			if (job.status === "running") {
				job.status = "error";
			}
			this.finalizeJob(job, null, null);
		});

		child.on("close", (code, signal) => {
			if (job.status === "running") {
				job.status = signal && code === null ? "killed" : "exited";
			}
			this.finalizeJob(job, code, signal);
		});

		this.emitChange(job);
		return this.toSnapshot(job);
	}

	private ingestChunk(job: InternalJob, text: string, stream: "stdout" | "stderr"): void {
		const prev = stream === "stdout" ? job.partialStdout : job.partialStderr;
		const combined = prev + text;
		const parts = combined.split(/\r?\n/);
		const remainder = parts.pop() ?? "";
		if (stream === "stdout") {
			job.partialStdout = remainder;
		} else {
			job.partialStderr = remainder;
		}

		for (const line of parts) {
			this.pushLine(job, line);
		}
		if (parts.length > 0) {
			this.emitChange(job);
		}
	}

	private pushLine(job: InternalJob, rawLine: string): void {
		// Handle carriage-return progress lines by keeping the last segment
		const line = rawLine.includes("\r") ? (rawLine.split("\r").pop() ?? rawLine) : rawLine;
		job.lines.push(line);
		job.totalLines += 1;
		if (job.lines.length > this.maxBufferLines) {
			job.lines.splice(0, job.lines.length - this.maxBufferLines);
		}

		if (job.wakeRegex && job.status === "running" && job.wakeCount < this.maxWakesPerJob) {
			if (job.wakeRegex.test(line)) {
				job.pendingWakeLines.push(line);
				if (!job.wakeTimer) {
					job.wakeTimer = setTimeout(() => {
						job.wakeTimer = null;
						this.flushWake(job);
					}, this.wakeBatchMs);
				}
			}
		}
	}

	private flushWake(job: InternalJob): void {
		if (job.status !== "running" || job.pendingWakeLines.length === 0) {
			job.pendingWakeLines = [];
			return;
		}
		if (job.wakeCount >= this.maxWakesPerJob) {
			job.pendingWakeLines = [];
			return;
		}

		const matchedLines = job.pendingWakeLines.splice(0, job.pendingWakeLines.length);
		job.wakeCount += 1;
		this.onWake?.({
			job: this.toSnapshot(job),
			pattern: job.wakeOnRaw ?? "",
			matchedLines,
			wakeCount: job.wakeCount,
			maxWakes: this.maxWakesPerJob,
		});
		this.emitChange(job);
	}

	private finalizeJob(job: InternalJob, code: number | null, signal: NodeJS.Signals | null): void {
		if (job.notifiedExit) return;
		job.notifiedExit = true;

		if (job.wakeTimer) {
			clearTimeout(job.wakeTimer);
			job.wakeTimer = null;
		}
		job.pendingWakeLines = [];

		if (job.killTimer) {
			clearTimeout(job.killTimer);
			job.killTimer = null;
		}

		if (job.partialStdout) {
			this.pushLine(job, job.partialStdout);
			job.partialStdout = "";
		}
		if (job.partialStderr) {
			this.pushLine(job, job.partialStderr);
			job.partialStderr = "";
		}

		job.exitCode = code;
		job.signal = signal;
		job.endedAt = Date.now();
		job.logStream.end();

		const snap = this.toSnapshot(job);
		this.emitChange(job);
		this.onExit?.(snap, this.getTail(job.id, EXIT_TAIL_LINES));
	}

	kill(id: string): BgJobSnapshot {
		const job = this.jobs.get(id);
		if (!job) {
			throw new Error(`Unknown background job: ${id}`);
		}
		if (job.status !== "running") {
			return this.toSnapshot(job);
		}

		job.status = "killed";
		const pid = job.child.pid;
		if (pid !== undefined) {
			this.signalProcessGroup(pid, "SIGTERM");
			job.killTimer = setTimeout(() => {
				job.killTimer = null;
				if (!job.notifiedExit && job.child.pid !== undefined) {
					this.signalProcessGroup(job.child.pid, "SIGKILL");
				}
			}, this.killGraceMs);
		}

		this.emitChange(job);
		return this.toSnapshot(job);
	}

	killAll(): void {
		for (const job of this.jobs.values()) {
			if (job.status === "running") {
				job.status = "killed";
				if (job.wakeTimer) {
					clearTimeout(job.wakeTimer);
					job.wakeTimer = null;
				}
				if (job.killTimer) {
					clearTimeout(job.killTimer);
					job.killTimer = null;
				}
				if (job.child.pid !== undefined) {
					this.signalProcessGroup(job.child.pid, "SIGTERM");
				}
			}
		}
	}

	clearFinished(): number {
		let removed = 0;
		for (const [id, job] of this.jobs.entries()) {
			if (job.status !== "running") {
				this.jobs.delete(id);
				removed += 1;
			}
		}
		if (removed > 0) {
			for (const listener of this.listeners) {
				listener();
			}
		}
		return removed;
	}

	private signalProcessGroup(pid: number, signal: NodeJS.Signals): void {
		try {
			process.kill(-pid, signal);
		} catch {
			try {
				process.kill(pid, signal);
			} catch {
				// Process already exited
			}
		}
	}

	get(id: string): BgJobSnapshot | undefined {
		const job = this.jobs.get(id);
		return job ? this.toSnapshot(job) : undefined;
	}

	list(): BgJobSnapshot[] {
		const all = Array.from(this.jobs.values()).map((j) => this.toSnapshot(j));
		all.sort((a, b) => {
			if (a.status === "running" && b.status !== "running") return -1;
			if (a.status !== "running" && b.status === "running") return 1;
			return b.startedAt - a.startedAt;
		});
		return all;
	}

	runningCount(): number {
		let count = 0;
		for (const job of this.jobs.values()) {
			if (job.status === "running") count += 1;
		}
		return count;
	}

	getLines(id: string): string[] {
		const job = this.jobs.get(id);
		if (!job) return [];
		return job.lines;
	}

	getTail(id: string, lineCount = 20): string[] {
		const job = this.jobs.get(id);
		if (!job) return [];
		const n = Math.max(1, Math.min(500, Math.floor(lineCount)));
		if (job.lines.length >= n || job.totalLines <= job.lines.length) {
			return job.lines.slice(-n);
		}
		try {
			const content = readFileSync(job.logPath, "utf8");
			const all = content.split(/\r?\n/);
			if (all.length > 0 && all[all.length - 1] === "") all.pop();
			return all.slice(-n);
		} catch {
			return job.lines.slice(-n);
		}
	}

	private toSnapshot(job: InternalJob): BgJobSnapshot {
		let lastLine = "";
		for (let i = job.lines.length - 1; i >= 0; i--) {
			const candidate = job.lines[i]?.trim() ?? "";
			if (candidate) {
				lastLine = candidate;
				break;
			}
		}
		return {
			id: job.id,
			name: job.name,
			command: job.command,
			cwd: job.cwd,
			logPath: job.logPath,
			pid: job.child.pid ?? null,
			status: job.status,
			exitCode: job.exitCode,
			signal: job.signal,
			errorMessage: job.errorMessage,
			startedAt: job.startedAt,
			endedAt: job.endedAt,
			wakeOn: job.wakeOnRaw,
			wakeCount: job.wakeCount,
			totalLines: job.totalLines,
			lastLine,
		};
	}
}
