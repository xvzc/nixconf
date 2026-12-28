import type { Theme } from "@earendil-works/pi-coding-agent";
import {
	type Focusable,
	getKeybindings,
	matchesKey,
	stripTerminalSequences,
	type TUI,
	type TuiMouseEvent,
	type TuiMouseEventResult,
	truncateToWidth,
	visibleWidth,
} from "@earendil-works/pi-tui";
import { type BgJobSnapshot, type BgTaskManager, formatDuration } from "./manager.ts";

const WIDE_MIN_WIDTH = 72;
const KILL_CONFIRM_WINDOW_MS = 2000;
const WHEEL_LOG_STEP = 3;

type ThemeColor = "accent" | "border" | "dim" | "error" | "muted" | "success" | "text" | "warning";

type MasterRow =
	| { kind: "header"; label: string }
	| { kind: "job"; job: BgJobSnapshot; jobIndex: number };

function safeFg(theme: Theme | undefined, color: ThemeColor, text: string): string {
	if (!theme) return text;
	try {
		return theme.fg(color, text);
	} catch {
		return text;
	}
}

function safeBold(theme: Theme | undefined, text: string): string {
	if (!theme) return text;
	try {
		return theme.bold(text);
	} catch {
		return text;
	}
}

function isKey(data: string, id: Parameters<typeof matchesKey>[1]): boolean {
	try {
		return matchesKey(data, id);
	} catch {
		return false;
	}
}

function isSelectBinding(data: string, id: "tui.select.up" | "tui.select.down"): boolean {
	try {
		if (typeof getKeybindings === "function") {
			const kb = getKeybindings();
			if (kb && typeof kb.matches === "function") {
				return kb.matches(data, id);
			}
		}
	} catch {
		// Fall back to direct key matching when keybinding registry is unavailable.
	}
	return false;
}

function stripControlChars(text: string): string {
	let out = "";
	for (let i = 0; i < text.length; i++) {
		const code = text.charCodeAt(i);
		if ((code >= 0 && code < 32) || (code >= 127 && code <= 159)) {
			out += " ";
		} else {
			out += text[i];
		}
	}
	return out;
}

function sanitizeInline(text: string): string {
	return stripControlChars(stripTerminalSequences(text)).replace(/\s+/g, " ").trim();
}

function sanitizeLogLine(text: string): string {
	return stripControlChars(stripTerminalSequences(text).replace(/\t/g, "  "));
}

function fit(text: string, width: number): string {
	if (!Number.isFinite(width) || width <= 0) return "";
	if (visibleWidth(text) <= width) return text;
	return truncateToWidth(text, width, "…");
}

function pad(text: string, width: number): string {
	if (!Number.isFinite(width) || width <= 0) return "";
	const fitted = fit(text, width);
	return fitted + " ".repeat(Math.max(0, width - visibleWidth(fitted)));
}

export class BgOverlayComponent implements Focusable {
	focused = false;

	private selectedIndex = 0;
	private activeJobId: string | null = null;
	private zoomed = false;
	private narrowDetail = false;
	private scrollOffset = 0;
	private follow = true;
	private pendingKillId: string | null = null;
	private pendingKillAt = 0;

	private lastRenderWidth = 100;
	private leftPaneEndX = 0;
	private rowJobIds = new Map<number, string>();
	private lastBodyLines = 12;
	private lastLogLineCount = 0;

	private readonly tui: TUI;
	private readonly theme: Theme;
	private readonly manager: BgTaskManager;
	private readonly done: () => void;
	private readonly unsubscribe: () => void;
	private renderTimer: ReturnType<typeof setTimeout> | null = null;
	private tickTimer: ReturnType<typeof setInterval> | null = null;
	private disposed = false;

	constructor(tui: TUI, theme: Theme, manager: BgTaskManager, done: () => void, initialJobId?: string) {
		this.tui = tui;
		this.theme = theme;
		this.manager = manager;
		this.done = done;

		const { jobs } = this.getOrderedJobs();
		if (initialJobId && manager.get(initialJobId)) {
			const idx = jobs.findIndex((j) => j.id === initialJobId);
			this.activeJobId = initialJobId;
			this.selectedIndex = idx >= 0 ? idx : 0;
			this.narrowDetail = true;
		} else if (jobs.length > 0) {
			this.activeJobId = jobs[0]!.id;
			this.selectedIndex = 0;
		}

		this.unsubscribe = manager.subscribe(() => {
			this.scheduleRender();
		});

		this.tickTimer = setInterval(() => {
			if (this.manager.runningCount() > 0) {
				this.scheduleRender();
			}
		}, 1000);
		this.tickTimer.unref?.();
	}

	private scheduleRender(): void {
		if (this.disposed || this.renderTimer) return;
		this.renderTimer = setTimeout(() => {
			this.renderTimer = null;
			if (!this.disposed) {
				this.requestRender();
			}
		}, 80);
		this.renderTimer.unref?.();
	}

	private requestRender(): void {
		try {
			this.tui.requestRender();
		} catch {
			// Best-effort redraw during teardown.
		}
	}

	private close(): void {
		this.dispose();
		this.done();
	}

	invalidate(): void {}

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

	private getOrderedJobs(): { jobs: BgJobSnapshot[]; running: BgJobSnapshot[]; finished: BgJobSnapshot[] } {
		const listed = this.manager.list();
		const running = listed.filter((j) => j.status === "running");
		const finished = listed.filter((j) => j.status !== "running");
		return { jobs: [...running, ...finished], running, finished };
	}

	private syncSelection(jobs: readonly BgJobSnapshot[]): BgJobSnapshot | undefined {
		if (jobs.length === 0) {
			this.activeJobId = null;
			this.selectedIndex = 0;
			return undefined;
		}
		if (this.activeJobId !== null) {
			const idx = jobs.findIndex((j) => j.id === this.activeJobId);
			if (idx >= 0) {
				this.selectedIndex = idx;
				return jobs[idx];
			}
		}
		const clamped = Math.max(0, Math.min(this.selectedIndex, jobs.length - 1));
		this.selectedIndex = clamped;
		this.activeJobId = jobs[clamped]!.id;
		this.scrollOffset = 0;
		this.follow = true;
		return jobs[clamped];
	}

	private selectJobAt(jobs: readonly BgJobSnapshot[], index: number): void {
		if (jobs.length === 0) return;
		const nextIdx = Math.max(0, Math.min(jobs.length - 1, index));
		const next = jobs[nextIdx]!;
		this.resetPendingKill();
		if (next.id !== this.activeJobId) {
			this.activeJobId = next.id;
			this.selectedIndex = nextIdx;
			this.scrollOffset = 0;
			this.follow = true;
		} else {
			this.selectedIndex = nextIdx;
		}
	}

	private selectJobById(jobs: readonly BgJobSnapshot[], jobId: string): boolean {
		const idx = jobs.findIndex((j) => j.id === jobId);
		if (idx < 0) return false;
		this.selectJobAt(jobs, idx);
		return true;
	}

	private isNarrow(): boolean {
		return this.lastRenderWidth < WIDE_MIN_WIDTH;
	}

	private maxScrollOffset(jobId: string | null): number {
		const lineCount = jobId ? this.manager.getLines(jobId).length : this.lastLogLineCount;
		return Math.max(0, lineCount - Math.max(1, this.lastBodyLines));
	}

	private scrollLogUp(lines: number): void {
		const maxOffset = this.maxScrollOffset(this.activeJobId);
		if (this.follow) {
			this.scrollOffset = maxOffset;
			this.follow = false;
		}
		this.scrollOffset = Math.max(0, this.scrollOffset - Math.max(1, lines));
	}

	private scrollLogDown(lines: number): void {
		const maxOffset = this.maxScrollOffset(this.activeJobId);
		if (this.follow) return;
		this.scrollOffset = Math.min(maxOffset, this.scrollOffset + Math.max(1, lines));
		if (this.scrollOffset >= maxOffset) {
			this.follow = true;
		}
	}

	private resetPendingKill(): void {
		this.pendingKillId = null;
		this.pendingKillAt = 0;
	}

	private requestKill(job: BgJobSnapshot | undefined): void {
		if (!job || job.status !== "running") {
			this.resetPendingKill();
			this.requestRender();
			return;
		}
		const now = Date.now();
		if (this.pendingKillId === job.id && now - this.pendingKillAt < KILL_CONFIRM_WINDOW_MS) {
			this.resetPendingKill();
			this.manager.kill(job.id);
		} else {
			this.pendingKillId = job.id;
			this.pendingKillAt = now;
		}
		this.requestRender();
	}

	handleInput(data: string): void {
		if (isKey(data, "q") || isKey(data, "ctrl+c")) {
			this.close();
			return;
		}

		const { jobs } = this.getOrderedJobs();
		const selected = this.syncSelection(jobs);

		if (isKey(data, "escape")) {
			this.resetPendingKill();
			if (!this.isNarrow() && this.zoomed) {
				this.zoomed = false;
				this.requestRender();
				return;
			}
			if (this.isNarrow() && this.narrowDetail) {
				this.narrowDetail = false;
				this.requestRender();
				return;
			}
			this.close();
			return;
		}

		// Log scrolling
		if (isKey(data, "shift+k") || data === "K") {
			this.resetPendingKill();
			this.scrollLogUp(1);
			this.requestRender();
			return;
		}

		if (isKey(data, "shift+j") || data === "J") {
			this.resetPendingKill();
			this.scrollLogDown(1);
			this.requestRender();
			return;
		}

		if (isKey(data, "pageUp")) {
			this.resetPendingKill();
			this.scrollLogUp(Math.max(1, Math.floor(this.lastBodyLines / 2)));
			this.requestRender();
			return;
		}

		if (isKey(data, "pageDown")) {
			this.resetPendingKill();
			this.scrollLogDown(Math.max(1, Math.floor(this.lastBodyLines / 2)));
			this.requestRender();
			return;
		}

		if (isKey(data, "g") || isKey(data, "home")) {
			this.resetPendingKill();
			this.follow = false;
			this.scrollOffset = 0;
			this.requestRender();
			return;
		}

		if (isKey(data, "shift+g") || data === "G" || isKey(data, "end")) {
			this.resetPendingKill();
			this.follow = true;
			this.scrollOffset = this.maxScrollOffset(this.activeJobId);
			this.requestRender();
			return;
		}

		if (isKey(data, "f")) {
			this.resetPendingKill();
			const maxOffset = this.maxScrollOffset(this.activeJobId);
			if (this.follow) {
				this.follow = false;
				this.scrollOffset = maxOffset;
			} else {
				this.follow = true;
				this.scrollOffset = maxOffset;
			}
			this.requestRender();
			return;
		}

		// Job selection
		if (isSelectBinding(data, "tui.select.up") || isKey(data, "up") || isKey(data, "k")) {
			this.selectJobAt(jobs, this.selectedIndex - 1);
			this.requestRender();
			return;
		}

		if (isSelectBinding(data, "tui.select.down") || isKey(data, "down") || isKey(data, "j")) {
			this.selectJobAt(jobs, this.selectedIndex + 1);
			this.requestRender();
			return;
		}

		// Zoom / drill-down
		if (isKey(data, "z")) {
			if (!selected) return;
			this.resetPendingKill();
			if (this.isNarrow()) {
				this.narrowDetail = !this.narrowDetail;
			} else {
				this.zoomed = !this.zoomed;
			}
			this.requestRender();
			return;
		}

		if (isKey(data, "return")) {
			if (!selected) return;
			this.resetPendingKill();
			if (this.isNarrow()) {
				this.narrowDetail = !this.narrowDetail;
			} else {
				this.zoomed = !this.zoomed;
			}
			this.requestRender();
			return;
		}

		// 2-step kill confirmation
		if (isKey(data, "x")) {
			this.requestKill(selected);
			return;
		}

		// Clear finished jobs
		if (isKey(data, "c")) {
			this.resetPendingKill();
			this.manager.clearFinished();
			const after = this.getOrderedJobs().jobs;
			this.syncSelection(after);
			this.requestRender();
			return;
		}
	}

	handleMouse(event: TuiMouseEvent): TuiMouseEventResult | undefined {
		const { jobs } = this.getOrderedJobs();
		this.syncSelection(jobs);

		if (event.type === "wheel") {
			const delta = event.wheelDelta ?? 0;
			if (delta === 0) {
				return { handled: true, render: false };
			}

			if (this.leftPaneEndX === 0 || event.x > this.leftPaneEndX) {
				const step = Math.max(1, Math.abs(delta)) * WHEEL_LOG_STEP;
				if (delta < 0) {
					this.scrollLogUp(step);
				} else {
					this.scrollLogDown(step);
				}
				return { handled: true, render: true };
			}

			if (event.x <= this.leftPaneEndX) {
				if (jobs.length > 0) {
					const move = delta < 0 ? -1 : 1;
					this.selectJobAt(jobs, this.selectedIndex + move);
				}
				return { handled: true, render: true };
			}
		}

		if ((event.type === "press" || event.type === "click") && event.button === "left") {
			if (this.rowJobIds.has(event.y) && event.x < this.leftPaneEndX) {
				const jobId = this.rowJobIds.get(event.y)!;
				if (event.type === "press") {
					this.selectJobById(jobs, jobId);
					return { handled: true, render: true };
				}

				// event.type === "click"
				const selectionChanged = this.activeJobId !== jobId;
				if (selectionChanged) {
					this.selectJobById(jobs, jobId);
				}
				if ((event.clickCount && event.clickCount >= 2) || (this.isNarrow() && !this.narrowDetail)) {
					if (this.isNarrow()) {
						this.narrowDetail = true;
					} else {
						this.zoomed = !this.zoomed;
					}
					return { handled: true, render: true };
				}
				return { handled: true, render: selectionChanged };
			}
		}

		return undefined;
	}

	private statusIcon(job: BgJobSnapshot): string {
		const th = this.theme;
		if (job.status === "running") return safeFg(th, "accent", "●");
		if (job.status === "exited" && job.exitCode === 0) return safeFg(th, "success", "✓");
		if (job.status === "killed") return safeFg(th, "warning", "■");
		return safeFg(th, "error", "✗");
	}

	private statusBadge(job: BgJobSnapshot): string {
		const th = this.theme;
		if (job.status === "running") return safeFg(th, "accent", "● running");
		if (job.status === "exited" && job.exitCode === 0) return safeFg(th, "success", "✓ exit 0");
		if (job.status === "exited") return safeFg(th, "error", `✗ exit ${job.exitCode ?? "?"}`);
		if (job.status === "killed") return safeFg(th, "warning", "■ killed");
		return safeFg(th, "error", "✗ error");
	}

	private buildMasterRows(running: readonly BgJobSnapshot[], finished: readonly BgJobSnapshot[]): MasterRow[] {
		const rows: MasterRow[] = [];
		let jobIndex = 0;
		if (running.length > 0) {
			rows.push({ kind: "header", label: "RUNNING" });
			for (const job of running) {
				rows.push({ kind: "job", job, jobIndex: jobIndex++ });
			}
		}
		if (finished.length > 0) {
			rows.push({ kind: "header", label: "FINISHED" });
			for (const job of finished) {
				rows.push({ kind: "job", job, jobIndex: jobIndex++ });
			}
		}
		return rows;
	}

	private sliceMasterRows(rows: readonly MasterRow[], maxRows: number): readonly MasterRow[] {
		if (maxRows <= 0 || rows.length <= maxRows) return rows;
		const selectedRowIdx = rows.findIndex((r) => r.kind === "job" && r.jobIndex === this.selectedIndex);
		const anchor = selectedRowIdx >= 0 ? selectedRowIdx : 0;
		const start = Math.max(0, Math.min(anchor - Math.floor(maxRows / 2), rows.length - maxRows));
		return rows.slice(start, start + maxRows);
	}

	private renderMasterRow(row: MasterRow, selectedId: string | null, paneWidth: number): string {
		const th = this.theme;
		if (row.kind === "header") {
			return pad(` ${safeFg(th, "dim", safeBold(th, row.label))}`, paneWidth);
		}
		const job = row.job;
		const isSelected = job.id === selectedId;
		const pointer = isSelected ? safeFg(th, "accent", "▸") : " ";
		const icon = this.statusIcon(job);
		const elapsed = formatDuration((job.endedAt ?? Date.now()) - job.startedAt);
		const rightPart = safeFg(th, "dim", ` ${elapsed} `);
		const rightW = visibleWidth(rightPart);
		const leftAvail = Math.max(4, paneWidth - rightW);
		const nameClean = sanitizeInline(job.name);
		const nameStyled = isSelected ? safeBold(th, nameClean) : nameClean;
		const leftPart = pad(` ${pointer} ${icon} ${safeFg(th, "accent", job.id)} ${nameStyled}`, leftAvail);
		return pad(leftPart + rightPart, paneWidth);
	}

	private renderDetailPane(job: BgJobSnapshot | undefined, paneWidth: number, bodyHeight: number): string[] {
		const th = this.theme;
		const logViewportHeight = Math.max(1, bodyHeight - 4);
		this.lastBodyLines = logViewportHeight;

		if (!job) {
			this.lastLogLineCount = 0;
			const emptyLines: string[] = [];
			emptyLines.push(pad(` ${safeFg(th, "dim", "No background tasks in this session.")}`, paneWidth));
			for (let i = 1; i < bodyHeight; i++) {
				emptyLines.push(" ".repeat(paneWidth));
			}
			return emptyLines;
		}

		const lines: string[] = [];

		// Header line 1: `${job.id} · ${job.name}` on left + colored status on right
		const badge = `${this.statusBadge(job)} `;
		const badgeW = visibleWidth(badge);
		const leftHeaderAvail = Math.max(1, paneWidth - badgeW);
		const leftHeader = pad(
			` ${safeFg(th, "accent", safeBold(th, job.id))}${safeFg(th, "dim", " · ")}${safeBold(th, sanitizeInline(job.name))}`,
			leftHeaderAvail,
		);
		lines.push(pad(leftHeader + badge, paneWidth));

		// Header line 2: cmd
		lines.push(pad(` ${safeFg(th, "dim", `cmd: ${sanitizeInline(job.command)}`)}`, paneWidth));

		// Header line 3: elapsed · follow · pid / log
		const elapsed = formatDuration((job.endedAt ?? Date.now()) - job.startedAt);
		const followTag = this.follow ? safeFg(th, "success", "on") : safeFg(th, "warning", "off");
		const extra = job.pid !== null ? ` · pid: ${job.pid}` : ` · log: ${sanitizeInline(job.logPath)}`;
		lines.push(
			pad(
				` ${safeFg(th, "dim", `elapsed: ${elapsed} · follow: `)}${followTag}${safeFg(th, "dim", extra)}`,
				paneWidth,
			),
		);

		// Header line 4: horizontal divider
		lines.push(safeFg(th, "border", "─".repeat(paneWidth)));

		// Scrollable live log body
		const rawLines = this.manager.getLines(job.id);
		this.lastLogLineCount = rawLines.length;
		const maxStart = Math.max(0, rawLines.length - logViewportHeight);
		const start = this.follow ? maxStart : Math.max(0, Math.min(this.scrollOffset, maxStart));
		if (!this.follow) {
			this.scrollOffset = start;
		}

		if (rawLines.length === 0) {
			lines.push(pad(` ${safeFg(th, "dim", "(no output yet)")}`, paneWidth));
			for (let i = 1; i < logViewportHeight; i++) {
				lines.push(" ".repeat(paneWidth));
			}
		} else {
			const visible = rawLines.slice(start, start + logViewportHeight);
			const maxLineWidth = Math.max(1, paneWidth - 2);
			for (const rawLine of visible) {
				const clean = sanitizeLogLine(rawLine);
				lines.push(pad(` ${truncateToWidth(clean, maxLineWidth, "…")}`, paneWidth));
			}
			for (let i = visible.length; i < logViewportHeight; i++) {
				lines.push(" ".repeat(paneWidth));
			}
		}

		return lines.slice(0, bodyHeight);
	}

	private renderTopBorder(innerWidth: number, runningCount: number, totalCount: number): string {
		const th = this.theme;
		const titlePlain = ` Background Tasks (${runningCount} running / ${totalCount} total) `;
		const maxTitleWidth = Math.max(0, innerWidth - 2);
		const fittedTitle = maxTitleWidth > 0 ? truncateToWidth(titlePlain, maxTitleWidth, "…") : "";
		const titleVis = visibleWidth(fittedTitle);
		const leftDash = innerWidth >= titleVis + 2 ? "─" : "";
		const rightDashCount = Math.max(0, innerWidth - visibleWidth(leftDash) - titleVis);
		return (
			safeFg(th, "border", `╭${leftDash}`) +
			safeFg(th, "accent", fittedTitle) +
			safeFg(th, "border", `${"─".repeat(rightDashCount)}╮`)
		);
	}

	private renderFooterText(): string {
		const th = this.theme;
		if (this.pendingKillId !== null && Date.now() - this.pendingKillAt < KILL_CONFIRM_WINDOW_MS) {
			const pendingJob = this.manager.get(this.pendingKillId);
			if (pendingJob && pendingJob.status === "running") {
				return safeFg(th, "error", ` Press x again to kill ${pendingJob.id} (${sanitizeInline(pendingJob.name)})`);
			}
		}
		return safeFg(th, "dim", " ↑/↓ select · J/K scroll · f follow · Enter/z zoom · x kill · c clear · q/Esc close");
	}

	render(width: number): string[] {
		if (!Number.isFinite(width) || width <= 0) return [];
		const w = Math.max(4, Math.floor(width));
		const innerWidth = Math.max(2, w - 2);
		this.lastRenderWidth = w;
		this.rowJobIds.clear();

		const th = this.theme;
		const { jobs, running, finished } = this.getOrderedJobs();
		const selected = this.syncSelection(jobs);

		const terminalRows = this.tui.terminal?.rows ?? 30;
		const maxTotalHeight = Math.max(12, Math.floor(terminalRows * 0.85));
		// Outer chrome: top border (1) + bottom divider (1) + footer (1) + bottom border (1) = 4
		const bodyHeight = Math.max(8, maxTotalHeight - 4);

		const out: string[] = [];
		out.push(this.renderTopBorder(innerWidth, running.length, jobs.length));

		const isWide = w >= WIDE_MIN_WIDTH;
		const isSplit = isWide && !this.zoomed && jobs.length > 0;
		const isNarrowList = !isWide && !this.narrowDetail;

		if (jobs.length === 0) {
			this.leftPaneEndX = 0;
			this.lastBodyLines = Math.max(1, bodyHeight - 4);
			this.lastLogLineCount = 0;
			out.push(safeFg(th, "border", "│") + pad("", innerWidth) + safeFg(th, "border", "│"));
			out.push(
				safeFg(th, "border", "│") +
					pad(` ${safeFg(th, "dim", "No background tasks in this session.")}`, innerWidth) +
					safeFg(th, "border", "│"),
			);
			for (let i = 2; i < bodyHeight; i++) {
				out.push(safeFg(th, "border", "│") + " ".repeat(innerWidth) + safeFg(th, "border", "│"));
			}
			out.push(safeFg(th, "border", `├${"─".repeat(innerWidth)}┤`));
		} else if (isSplit) {
			const leftWidth = Math.max(24, Math.min(34, Math.floor(innerWidth * 0.3)));
			const rightWidth = innerWidth - leftWidth - 1;
			this.leftPaneEndX = 1 + leftWidth;

			const masterRows = this.buildMasterRows(running, finished);
			const visibleMaster = this.sliceMasterRows(masterRows, bodyHeight);
			const detailLines = this.renderDetailPane(selected, rightWidth, bodyHeight);
			const vSep = safeFg(th, "border", "│");

			for (let i = 0; i < bodyHeight; i++) {
				const rowY = out.length;
				const masterRow = visibleMaster[i];
				let leftText: string;
				if (masterRow) {
					if (masterRow.kind === "job") {
						this.rowJobIds.set(rowY, masterRow.job.id);
					}
					leftText = this.renderMasterRow(masterRow, selected?.id ?? null, leftWidth);
				} else {
					leftText = " ".repeat(leftWidth);
				}
				const rightText = detailLines[i] ?? " ".repeat(rightWidth);
				out.push(vSep + leftText + vSep + rightText + vSep);
			}

			out.push(safeFg(th, "border", `├${"─".repeat(leftWidth)}┴${"─".repeat(rightWidth)}┤`));
		} else if (isNarrowList) {
			this.leftPaneEndX = w;
			this.lastBodyLines = Math.max(1, bodyHeight - 4);
			this.lastLogLineCount = selected ? this.manager.getLines(selected.id).length : 0;

			const masterRows = this.buildMasterRows(running, finished);
			const visibleMaster = this.sliceMasterRows(masterRows, bodyHeight);
			const vSep = safeFg(th, "border", "│");

			for (let i = 0; i < bodyHeight; i++) {
				const rowY = out.length;
				const masterRow = visibleMaster[i];
				let lineText: string;
				if (masterRow) {
					if (masterRow.kind === "job") {
						this.rowJobIds.set(rowY, masterRow.job.id);
					}
					lineText = this.renderMasterRow(masterRow, selected?.id ?? null, innerWidth);
				} else {
					lineText = " ".repeat(innerWidth);
				}
				out.push(vSep + lineText + vSep);
			}

			out.push(safeFg(th, "border", `├${"─".repeat(innerWidth)}┤`));
		} else {
			// Zoomed (wide) or narrow detail view
			this.leftPaneEndX = 0;
			const detailLines = this.renderDetailPane(selected, innerWidth, bodyHeight);
			const vSep = safeFg(th, "border", "│");
			for (let i = 0; i < bodyHeight; i++) {
				out.push(vSep + (detailLines[i] ?? " ".repeat(innerWidth)) + vSep);
			}
			out.push(safeFg(th, "border", `├${"─".repeat(innerWidth)}┤`));
		}

		// Footer and bottom border
		out.push(safeFg(th, "border", "│") + pad(this.renderFooterText(), innerWidth) + safeFg(th, "border", "│"));
		out.push(safeFg(th, "border", `╰${"─".repeat(innerWidth)}╯`));

		return out;
	}
}
