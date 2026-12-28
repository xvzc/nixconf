import type { Theme } from "@earendil-works/pi-coding-agent";
import {
	type Focusable,
	matchesKey,
	stripTerminalSequences,
	type TUI,
	truncateToWidth,
	visibleWidth,
} from "@earendil-works/pi-tui";
import { type BgJobSnapshot, type BgTaskManager, formatDuration } from "./manager.ts";

type ViewMode = "list" | "log";

export class BgOverlayComponent implements Focusable {
	focused = false;

	private view: ViewMode = "list";
	private selectedIndex = 0;
	private activeJobId: string | null = null;
	private scrollOffset = 0;
	private follow = true;
	private pendingKillId: string | null = null;
	private pendingKillAt = 0;

	private readonly unsubscribe: () => void;
	private renderTimer: ReturnType<typeof setTimeout> | null = null;
	private tickTimer: ReturnType<typeof setInterval> | null = null;
	private disposed = false;

	constructor(
		private readonly tui: TUI,
		private readonly theme: Theme,
		private readonly manager: BgTaskManager,
		private readonly done: () => void,
		initialJobId?: string,
	) {
		if (initialJobId && manager.get(initialJobId)) {
			this.view = "log";
			this.activeJobId = initialJobId;
		}

		this.unsubscribe = manager.subscribe(() => {
			this.scheduleRender();
		});

		this.tickTimer = setInterval(() => {
			if (this.manager.runningCount() > 0) {
				this.scheduleRender();
			}
		}, 1000);
	}

	private scheduleRender(): void {
		if (this.disposed || this.renderTimer) return;
		this.renderTimer = setTimeout(() => {
			this.renderTimer = null;
			if (!this.disposed) {
				this.tui.requestRender();
			}
		}, 80);
	}

	private close(): void {
		this.dispose();
		this.done();
	}

	dispose(): void {
		if (this.disposed) return;
		this.disposed = true;
		this.unsubscribe();
		if (this.renderTimer) {
			clearTimeout(this.renderTimer);
			this.renderTimer = null;
		}
		if (this.tickTimer) {
			clearInterval(this.tickTimer);
			this.tickTimer = null;
		}
	}

	private resetPendingKill(): void {
		this.pendingKillId = null;
		this.pendingKillAt = 0;
	}

	private requestKill(job: BgJobSnapshot | undefined): void {
		if (!job || job.status !== "running") {
			this.resetPendingKill();
			return;
		}
		const now = Date.now();
		if (this.pendingKillId === job.id && now - this.pendingKillAt < 2000) {
			this.resetPendingKill();
			this.manager.kill(job.id);
		} else {
			this.pendingKillId = job.id;
			this.pendingKillAt = now;
		}
		this.tui.requestRender();
	}

	handleInput(data: string): void {
		if (matchesKey(data, "q") || matchesKey(data, "ctrl+c")) {
			this.close();
			return;
		}

		if (this.view === "list") {
			this.handleListInput(data);
		} else {
			this.handleLogInput(data);
		}
	}

	private handleListInput(data: string): void {
		const jobs = this.manager.list();
		if (this.selectedIndex >= jobs.length) {
			this.selectedIndex = Math.max(0, jobs.length - 1);
		}

		if (matchesKey(data, "escape")) {
			this.close();
			return;
		}

		if (matchesKey(data, "up") || matchesKey(data, "k")) {
			this.resetPendingKill();
			this.selectedIndex = Math.max(0, this.selectedIndex - 1);
			this.tui.requestRender();
			return;
		}

		if (matchesKey(data, "down") || matchesKey(data, "j")) {
			this.resetPendingKill();
			this.selectedIndex = Math.min(Math.max(0, jobs.length - 1), this.selectedIndex + 1);
			this.tui.requestRender();
			return;
		}

		if (matchesKey(data, "return") || matchesKey(data, "right") || matchesKey(data, "l")) {
			const selected = jobs[this.selectedIndex];
			if (selected) {
				this.resetPendingKill();
				this.activeJobId = selected.id;
				this.view = "log";
				this.follow = true;
				this.scrollOffset = 0;
				this.tui.requestRender();
			}
			return;
		}

		if (matchesKey(data, "x")) {
			this.requestKill(jobs[this.selectedIndex]);
			return;
		}

		if (matchesKey(data, "c")) {
			this.resetPendingKill();
			this.manager.clearFinished();
			this.selectedIndex = 0;
			this.tui.requestRender();
			return;
		}
	}

	private handleLogInput(data: string): void {
		const job = this.activeJobId ? this.manager.get(this.activeJobId) : undefined;
		const lines = this.activeJobId ? this.manager.getLines(this.activeJobId) : [];
		const pageStep = 12;

		if (matchesKey(data, "escape") || matchesKey(data, "left") || matchesKey(data, "backspace") || matchesKey(data, "h")) {
			this.resetPendingKill();
			this.view = "list";
			this.tui.requestRender();
			return;
		}

		if (matchesKey(data, "x")) {
			this.requestKill(job);
			return;
		}

		if (matchesKey(data, "up") || matchesKey(data, "k")) {
			this.resetPendingKill();
			if (this.follow) {
				this.scrollOffset = Math.max(0, lines.length - 1 - 18);
				this.follow = false;
			}
			this.scrollOffset = Math.max(0, this.scrollOffset - 1);
			this.tui.requestRender();
			return;
		}

		if (matchesKey(data, "down") || matchesKey(data, "j")) {
			this.resetPendingKill();
			if (!this.follow) {
				this.scrollOffset += 1;
				if (this.scrollOffset >= Math.max(0, lines.length - 18)) {
					this.follow = true;
				}
			}
			this.tui.requestRender();
			return;
		}

		if (matchesKey(data, "pageUp")) {
			this.resetPendingKill();
			if (this.follow) {
				this.scrollOffset = Math.max(0, lines.length - 18);
				this.follow = false;
			}
			this.scrollOffset = Math.max(0, this.scrollOffset - pageStep);
			this.tui.requestRender();
			return;
		}

		if (matchesKey(data, "pageDown")) {
			this.resetPendingKill();
			if (!this.follow) {
				this.scrollOffset += pageStep;
				if (this.scrollOffset >= Math.max(0, lines.length - 18)) {
					this.follow = true;
				}
			}
			this.tui.requestRender();
			return;
		}

		if (matchesKey(data, "g") || matchesKey(data, "home")) {
			this.resetPendingKill();
			this.follow = false;
			this.scrollOffset = 0;
			this.tui.requestRender();
			return;
		}

		if (matchesKey(data, "shift+g") || matchesKey(data, "end") || matchesKey(data, "f")) {
			this.resetPendingKill();
			this.follow = true;
			this.tui.requestRender();
			return;
		}
	}

	render(width: number): string[] {
		const w = Math.max(40, width);
		const innerW = w - 2;
		const th = this.theme;

		const pad = (text: string): string => {
			const clipped = truncateToWidth(text, innerW, "…", true);
			const vis = visibleWidth(clipped);
			return clipped + " ".repeat(Math.max(0, innerW - vis));
		};

		const row = (content: string): string => th.fg("border", "│") + pad(content) + th.fg("border", "│");
		const sep = (): string => th.fg("border", `├${"─".repeat(innerW)}┤`);

		const out: string[] = [];
		out.push(th.fg("border", `╭${"─".repeat(innerW)}╮`));

		if (this.view === "list") {
			this.renderList(out, row, sep, innerW);
		} else {
			this.renderLog(out, row, sep, innerW);
		}

		out.push(th.fg("border", `╰${"─".repeat(innerW)}╯`));
		return out;
	}

	private statusBadge(job: BgJobSnapshot): string {
		const th = this.theme;
		if (job.status === "running") return th.fg("accent", "● running");
		if (job.status === "exited" && job.exitCode === 0) return th.fg("success", "✓ exit 0");
		if (job.status === "exited") return th.fg("error", `✗ exit ${job.exitCode ?? "?"}`);
		if (job.status === "killed") return th.fg("warning", "■ killed");
		return th.fg("error", "✗ error");
	}

	private renderList(
		out: string[],
		row: (s: string) => string,
		sep: () => string,
		innerW: number,
	): void {
		const th = this.theme;
		const jobs = this.manager.list();
		const running = jobs.filter((j) => j.status === "running").length;

		out.push(row(` ${th.fg("accent", "Background Tasks")}  ${th.fg("dim", `${running} running / ${jobs.length} total`)}`));
		out.push(sep());

		if (jobs.length === 0) {
			out.push(row(""));
			out.push(row(` ${th.fg("dim", "No background tasks in this session.")}`));
			out.push(row(""));
		} else {
			if (this.selectedIndex >= jobs.length) {
				this.selectedIndex = jobs.length - 1;
			}
			const maxVisible = 14;
			const start = Math.max(0, Math.min(this.selectedIndex - Math.floor(maxVisible / 2), jobs.length - maxVisible));
			const slice = jobs.slice(start, start + maxVisible);

			for (let i = 0; i < slice.length; i++) {
				const job = slice[i]!;
				const idx = start + i;
				const isSelected = idx === this.selectedIndex;
				const pointer = isSelected ? th.fg("accent", "▸") : " ";
				const elapsed = formatDuration((job.endedAt ?? Date.now()) - job.startedAt);
				const confirmHint =
					this.pendingKillId === job.id && Date.now() - this.pendingKillAt < 2000
						? ` ${th.fg("error", "[press x again to kill]")}`
						: "";
				const head = ` ${pointer} ${th.fg("accent", job.id)}  ${this.statusBadge(job)}  ${job.name}  ${th.fg("dim", elapsed)}${confirmHint}`;
				out.push(row(head));
				if (job.lastLine) {
					const clean = stripTerminalSequences(job.lastLine);
					out.push(row(`     ${th.fg("dim", truncateToWidth(clean, Math.max(10, innerW - 6)))}`));
				}
			}
		}

		out.push(sep());
		out.push(row(` ${th.fg("dim", "↑/↓ select · Enter/→ logs · xx kill · c clear finished · Esc/q close")}`));
	}

	private renderLog(
		out: string[],
		row: (s: string) => string,
		sep: () => string,
		innerW: number,
	): void {
		const th = this.theme;
		const job = this.activeJobId ? this.manager.get(this.activeJobId) : undefined;
		if (!job) {
			out.push(row(` ${th.fg("error", "Task not found.")}`));
			out.push(sep());
			out.push(row(` ${th.fg("dim", "←/Esc back · q close")}`));
			return;
		}

		const elapsed = formatDuration((job.endedAt ?? Date.now()) - job.startedAt);
		const followTag = this.follow ? th.fg("success", "FOLLOW") : th.fg("warning", "PAUSED");
		const confirmHint =
			this.pendingKillId === job.id && Date.now() - this.pendingKillAt < 2000
				? `  ${th.fg("error", "[press x again to kill]")}`
				: "";

		out.push(
			row(` ${th.fg("accent", job.id)}  ${this.statusBadge(job)}  ${job.name}  ${th.fg("dim", elapsed)}  [${followTag}]${confirmHint}`),
		);
		out.push(row(` ${th.fg("dim", `$ ${job.command}`)}`));
		out.push(row(` ${th.fg("dim", `log: ${job.logPath}`)}`));
		out.push(sep());

		const lines = this.manager.getLines(job.id);
		const viewportHeight = 18;
		const maxStart = Math.max(0, lines.length - viewportHeight);
		const start = this.follow ? maxStart : Math.min(this.scrollOffset, maxStart);
		if (!this.follow) {
			this.scrollOffset = start;
		}

		if (lines.length === 0) {
			out.push(row(` ${th.fg("dim", "(no output yet)")}`));
			for (let i = 1; i < viewportHeight; i++) out.push(row(""));
		} else {
			const visible = lines.slice(start, start + viewportHeight);
			for (const line of visible) {
				const clean = stripTerminalSequences(line);
				out.push(row(` ${truncateToWidth(clean, Math.max(10, innerW - 2))}`));
			}
			for (let i = visible.length; i < viewportHeight; i++) {
				out.push(row(""));
			}
		}

		out.push(sep());
		const pos = lines.length === 0 ? "0/0" : `${start + 1}-${Math.min(start + viewportHeight, lines.length)}/${lines.length}`;
		out.push(
			row(` ${th.fg("dim", `↑/↓/PgUp/PgDn scroll · g top · G/f follow · xx kill · ←/Esc back · q close  (${pos})`)}`),
		);
	}
}
