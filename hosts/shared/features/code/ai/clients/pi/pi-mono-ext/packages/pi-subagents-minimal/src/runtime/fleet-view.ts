/**
 * Fleet View overlay and inline bottom picker for pi-subagents-minimal.
 *
 * Pure TUI components built on public `@earendil-works/pi-tui` APIs and the
 * `FleetInspectorSource` boundary. All rendered text is sanitized against
 * ANSI/OSC escape sequences and control characters before width fitting.
 */

import type { ExtensionContext, Theme } from "@earendil-works/pi-coding-agent";
import {
  decodeKittyPrintable,
  type Focusable,
  getKeybindings,
  matchesKey,
  stripTerminalSequences,
  type TUI,
  type TuiMouseEvent,
  type TuiMouseEventResult,
  truncateToWidth,
  visibleWidth,
  wrapTextWithAnsi,
} from "@earendil-works/pi-tui";
import { isTerminalStatus, type RunStatus } from "../types.js";
import { sanitizeTerminalText } from "./agent-runner.js";
import { formatElapsed } from "./agents-view.js";
import type {
  FleetActivityEntry,
  FleetInspectorSource,
  FleetSessionItem,
} from "./session-manager.js";

const DEFAULT_DEBOUNCE_MS = 80;
const DEFAULT_TICK_MS = 1000;
const DEFAULT_DETAIL_PAGE_SIZE = 16;
const DEFAULT_PICKER_MAX_ROWS = 6;
const WIDE_SPLIT_MIN_INNER_WIDTH = 72;

const STATUS_ICONS: Record<RunStatus, string> = {
  running: "●",
  queued: "○",
  completed: "✓",
  failed: "✕",
  stopped: "■",
  aborted: "■",
};

const STATUS_COLORS: Record<
  RunStatus,
  "accent" | "warning" | "success" | "error" | "dim"
> = {
  running: "accent",
  queued: "warning",
  completed: "success",
  failed: "error",
  stopped: "warning",
  aborted: "dim",
};

/** Remove ECMA-48/ANSI/OSC sequences and control chars for single-line rendering. */
export function sanitizeInline(value: string): string {
  return stripTerminalSequences(sanitizeTerminalText(value, false))
    .replace(/[\u0000-\u001f\u007f-\u009f]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

/** Remove ECMA-48/ANSI/OSC sequences and control chars while preserving line breaks. */
function sanitizeMultiline(value: string): string[] {
  return sanitizeTerminalText(value, true)
    .split(/\r\n|\r|\n/)
    .map((line) =>
      stripTerminalSequences(line)
        .replace(/\t/g, "  ")
        .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/g, " "),
    );
}

function fit(line: string, width: number): string {
  if (!Number.isFinite(width) || width <= 0) return "";
  if (visibleWidth(line) <= width) return line;
  return truncateToWidth(line, width);
}

function pad(line: string, width: number): string {
  const fitted = fit(line, width);
  return fitted + " ".repeat(Math.max(0, width - visibleWidth(fitted)));
}

function safeFg(
  theme: Theme | undefined,
  color:
    | "accent"
    | "border"
    | "dim"
    | "error"
    | "muted"
    | "success"
    | "text"
    | "warning",
  text: string,
): string {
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

function isSelectBinding(
  data: string,
  id: "tui.select.up" | "tui.select.down",
): boolean {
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

function formatCompactTokens(tokens: number): string {
  if (tokens < 1_000) return `${tokens}`;
  if (tokens < 1_000_000) return `${(tokens / 1_000).toFixed(1)}k`;
  if (tokens < 1_000_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`;
  return `${(tokens / 1_000_000_000).toFixed(1)}B`;
}

function formatShortTime(timestamp: string): string {
  const parsed = Date.parse(timestamp);
  if (!Number.isFinite(parsed)) return "--:--:--";
  const d = new Date(parsed);
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  const ss = String(d.getUTCSeconds()).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

function formatActivityLine(entry: FleetActivityEntry, theme: Theme): string {
  const time = safeFg(theme, "dim", `[${formatShortTime(entry.timestamp)}]`);
  const text = sanitizeInline(entry.text);
  const kindColor = entry.isError
    ? "error"
    : entry.kind === "tool_start" || entry.kind === "steer"
      ? "accent"
      : entry.kind === "error"
        ? "error"
        : entry.kind === "lifecycle"
          ? "dim"
          : "muted";
  const kindLabel = safeFg(theme, kindColor, entry.kind);
  const body = entry.isError
    ? safeFg(theme, "error", text)
    : safeFg(theme, "text", text);
  return `${time} ${kindLabel}: ${body}`;
}

function addBoxBorder(lines: string[], width: number, theme: Theme): string[] {
  const safeWidth = Math.max(4, Math.floor(width));
  const innerWidth = safeWidth - 2;
  const horizontal = "─".repeat(innerWidth);
  return [
    safeFg(theme, "border", `┌${horizontal}┐`),
    ...lines.map(
      (line) =>
        `${safeFg(theme, "border", "│")}${pad(line, innerWidth)}${safeFg(theme, "border", "│")}`,
    ),
    safeFg(theme, "border", `└${horizontal}┘`),
  ];
}

function wrapSafeLines(lines: readonly string[], width: number): string[] {
  const targetWidth = Math.max(8, width);
  const out: string[] = [];
  for (const line of lines) {
    if (line.length === 0) {
      out.push("");
      continue;
    }
    const wrapped = wrapTextWithAnsi(line, targetWidth);
    if (wrapped.length === 0) {
      out.push("");
    } else {
      out.push(...wrapped);
    }
  }
  return out;
}

const BRACKETED_PASTE_START = "\x1b[200~";
const BRACKETED_PASTE_END = "\x1b[201~";

function sanitizeInputChunk(text: string): string {
  return stripTerminalSequences(sanitizeTerminalText(text, true))
    .replace(/[\r\n]+/g, " ")
    .replace(/[\u0000-\u001f\u007f-\u009f]/g, "");
}

function extractPrintableInput(data: string): string {
  if (
    data.includes(BRACKETED_PASTE_START) ||
    data.includes(BRACKETED_PASTE_END)
  ) {
    const unwrapped = data
      .split(BRACKETED_PASTE_START)
      .join("")
      .split(BRACKETED_PASTE_END)
      .join("");
    return sanitizeInputChunk(unwrapped);
  }
  const decoded = decodeKittyPrintable(data);
  if (decoded !== undefined) {
    return sanitizeInputChunk(decoded);
  }
  // Ignore raw escape sequences (arrows, function keys, etc.)
  if (data.startsWith("\x1b")) return "";
  return sanitizeInputChunk(data);
}

function deleteLastGrapheme(text: string): string {
  if (text.length === 0) return "";
  if (typeof Intl !== "undefined" && typeof Intl.Segmenter === "function") {
    const segmenter = new Intl.Segmenter(undefined, {
      granularity: "grapheme",
    });
    const segments = Array.from(segmenter.segment(text), (s) => s.segment);
    return segments.slice(0, -1).join("");
  }
  return Array.from(text).slice(0, -1).join("");
}

function sliceWindow<T>(
  items: readonly T[],
  selectedIndex: number,
  maxRows: number,
): readonly T[] {
  if (maxRows <= 0 || items.length <= maxRows) return items;
  const safeIndex = Math.max(0, Math.min(items.length - 1, selectedIndex));
  const start = Math.max(
    0,
    Math.min(
      safeIndex - Math.floor(maxRows / 2),
      Math.max(0, items.length - maxRows),
    ),
  );
  return items.slice(start, start + maxRows);
}

function errorMessageOf(err: unknown): string {
  if (err instanceof Error && err.message.trim().length > 0) {
    return sanitizeInline(err.message);
  }
  return "Operation failed.";
}

/** Plain-text fleet summary for non-TUI modes (`rpc`, `json`, `print`). */
export function formatFleetPlainSummary(
  items: readonly FleetSessionItem[],
  targetId?: string,
): string {
  if (targetId !== undefined) {
    const found = items.find((item) => item.session_id === targetId);
    if (!found) {
      return `Subagent session ${sanitizeInline(targetId)} not found.`;
    }
    const lines: string[] = [
      `${STATUS_ICONS[found.status]} ${sanitizeInline(found.agent)} (${found.session_id}) [${found.status}] · ${formatElapsed(found.elapsedMs)}`,
      `Model: ${sanitizeInline(found.model)} · thinking: ${found.thinking} · turns: ${found.turns} · tools: ${found.toolUses}${
        found.totalTokens !== undefined
          ? ` · tokens: ${formatCompactTokens(found.totalTokens)}`
          : ""
      }`,
    ];
    if (found.error) {
      lines.push(
        `Error [${sanitizeInline(found.error.code)}]: ${sanitizeInline(found.error.message)}`,
      );
      if (found.error.providerMessage) {
        lines.push(`Provider: ${sanitizeInline(found.error.providerMessage)}`);
      }
    }
    if (found.output && found.output.trim().length > 0) {
      const preview = sanitizeInline(found.output);
      lines.push(
        `Output: ${preview.length > 240 ? `${preview.slice(0, 239)}…` : preview}`,
      );
    } else {
      lines.push("Output: (none)");
    }
    return lines.join("\n");
  }

  if (items.length === 0) {
    return "No subagent sessions.";
  }

  const activeCount = items.filter(
    (item) => !isTerminalStatus(item.status),
  ).length;
  const terminalCount = items.length - activeCount;
  const lines = [
    `Subagents: ${activeCount} active, ${terminalCount} finished (${items.length} total)`,
  ];
  for (const item of items) {
    const icon = STATUS_ICONS[item.status];
    const agent = sanitizeInline(item.agent);
    const desc = sanitizeInline(item.phase);
    lines.push(
      `${icon} ${agent} (${item.session_id}) [${item.status}] ${formatElapsed(item.elapsedMs)}${desc ? ` — ${desc}` : ""}`,
    );
  }
  return lines.join("\n");
}

export interface FleetOverlayOptions {
  initialSessionId?: string;
  detailPageSize?: number;
  debounceMs?: number;
  tickMs?: number;
}

type OverlayTab = "output" | "activity";
type NarrowPane = "list" | "detail";

/**
 * Responsive Master-Detail Fleet View overlay.
 *
 * - `innerWidth >= 72`: split pane (left session list, right detail pane)
 * - `innerWidth < 72`: single-pane list with `Enter` drill-down to detail
 * - `z` / `Enter` (wide): Detail Zoom
 */
export class FleetOverlayComponent implements Focusable {
  focused = false;

  private selectedSessionId: string | undefined;
  private activeTab: OverlayTab = "output";
  private zoomed = false;
  private narrowPane: NarrowPane = "list";
  private scrollOffset = 0;
  private follow = true;
  private steerMode = false;
  private steerTargetSessionId: string | undefined;
  private steerBuffer = "";
  private pendingAbortSessionId: string | undefined;
  private statusMessage: string | undefined;

  private lastRenderWidth = 100;
  private lastBodyLineCount = 0;
  private lastViewportHeight: number;
  private leftPaneEndX = 0;
  private rowSessionIds = new Map<number, string>();
  private tabHitTargets: Array<{
    y: number;
    start: number;
    end: number;
    tab: OverlayTab;
  }> = [];
  private readonly detailPageSize: number;
  private readonly debounceMs: number;
  private readonly unsubscribe: () => void;
  private renderTimer: ReturnType<typeof setTimeout> | null = null;
  private tickTimer: ReturnType<typeof setInterval> | null = null;
  private disposed = false;

  constructor(
    private readonly tui: TUI,
    private readonly theme: Theme,
    private readonly source: FleetInspectorSource,
    private readonly context: ExtensionContext,
    private readonly done: () => void,
    options?: FleetOverlayOptions,
  ) {
    this.detailPageSize =
      typeof options?.detailPageSize === "number" &&
      Number.isFinite(options.detailPageSize) &&
      options.detailPageSize > 0
        ? Math.floor(options.detailPageSize)
        : DEFAULT_DETAIL_PAGE_SIZE;
    this.lastViewportHeight = this.detailPageSize;
    this.debounceMs = options?.debounceMs ?? DEFAULT_DEBOUNCE_MS;
    const tickMs = options?.tickMs ?? DEFAULT_TICK_MS;

    const initialItems = this.source.listFleetSessions(this.context);
    if (
      options?.initialSessionId &&
      initialItems.some((item) => item.session_id === options.initialSessionId)
    ) {
      this.selectedSessionId = options.initialSessionId;
    } else if (initialItems.length > 0) {
      this.selectedSessionId = initialItems[0].session_id;
    }

    const initialSelected = this.findSelected(initialItems);
    this.follow = this.defaultFollowFor(initialSelected);
    this.scrollOffset = 0;

    this.unsubscribe = this.source.subscribeFleet(this.context, () => {
      this.scheduleRender();
    });

    this.tickTimer = setInterval(() => {
      if (this.hasActiveSessions()) {
        this.scheduleRender();
      }
    }, tickMs);
    this.tickTimer.unref?.();
  }

  private defaultFollowFor(item: FleetSessionItem | undefined): boolean {
    if (!item) return true;
    return !isTerminalStatus(item.status);
  }

  private hasActiveSessions(): boolean {
    return this.source
      .listFleetSessions(this.context)
      .some((item) => !isTerminalStatus(item.status));
  }

  private scheduleRender(): void {
    if (this.disposed || this.renderTimer !== null) return;
    this.renderTimer = setTimeout(() => {
      this.renderTimer = null;
      if (!this.disposed) {
        this.requestRender();
      }
    }, this.debounceMs);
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

  invalidate(): void {
    // Render is stateless with respect to cached lines; nothing to clear.
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.unsubscribe();
    if (this.renderTimer !== null) {
      clearTimeout(this.renderTimer);
      this.renderTimer = null;
    }
    if (this.tickTimer !== null) {
      clearInterval(this.tickTimer);
      this.tickTimer = null;
    }
  }

  private syncSelection(
    items: readonly FleetSessionItem[],
  ): FleetSessionItem | undefined {
    if (items.length === 0) {
      this.selectedSessionId = undefined;
      return undefined;
    }
    if (this.selectedSessionId !== undefined) {
      const anchored = items.find(
        (item) => item.session_id === this.selectedSessionId,
      );
      if (anchored) return anchored;
    }
    const fallback = items[0];
    this.selectedSessionId = fallback.session_id;
    this.follow = this.defaultFollowFor(fallback);
    this.scrollOffset = 0;
    return fallback;
  }

  private findSelected(
    items: readonly FleetSessionItem[],
  ): FleetSessionItem | undefined {
    if (!this.selectedSessionId) return items[0];
    return (
      items.find((item) => item.session_id === this.selectedSessionId) ??
      items[0]
    );
  }

  private isNarrow(): boolean {
    return this.lastRenderWidth - 2 < WIDE_SPLIT_MIN_INNER_WIDTH;
  }

  private maxScrollOffset(): number {
    return Math.max(0, this.lastBodyLineCount - this.lastViewportHeight);
  }

  private scrollUp(lines: number): void {
    const maxOffset = this.maxScrollOffset();
    if (this.follow) {
      this.scrollOffset = maxOffset;
      this.follow = false;
    }
    this.scrollOffset = Math.max(0, this.scrollOffset - lines);
    this.requestRender();
  }

  private scrollDown(lines: number): void {
    const maxOffset = this.maxScrollOffset();
    if (this.follow) return;
    this.scrollOffset = Math.min(maxOffset, this.scrollOffset + lines);
    if (this.scrollOffset >= maxOffset) {
      this.follow = true;
    }
    this.requestRender();
  }

  private selectDelta(items: readonly FleetSessionItem[], delta: number): void {
    if (items.length === 0) return;
    const currentIndex = Math.max(
      0,
      items.findIndex((item) => item.session_id === this.selectedSessionId),
    );
    const nextIndex = Math.max(
      0,
      Math.min(items.length - 1, currentIndex + delta),
    );
    const next = items[nextIndex];
    if (next && next.session_id !== this.selectedSessionId) {
      this.selectedSessionId = next.session_id;
      this.follow = this.defaultFollowFor(next);
      this.scrollOffset = 0;
      this.statusMessage = undefined;
    }
    this.requestRender();
  }

  handleInput(data: string): void {
    if (isKey(data, "ctrl+c")) {
      this.close();
      return;
    }

    if (this.steerMode) {
      this.handleSteerInput(data);
      return;
    }

    if (this.pendingAbortSessionId !== undefined) {
      this.handleAbortConfirmInput(data);
      return;
    }

    if (isKey(data, "q")) {
      this.close();
      return;
    }

    const items = this.source.listFleetSessions(this.context);
    const selected = this.syncSelection(items);

    if (isKey(data, "escape")) {
      if (this.zoomed) {
        this.zoomed = false;
        this.requestRender();
        return;
      }
      if (this.isNarrow() && this.narrowPane === "detail") {
        this.narrowPane = "list";
        this.requestRender();
        return;
      }
      this.close();
      return;
    }

    // Detail scrolling keys (available in all views)
    if (isKey(data, "shift+k") || data === "K") {
      this.scrollUp(1);
      return;
    }
    if (isKey(data, "shift+j") || data === "J") {
      this.scrollDown(1);
      return;
    }
    if (isKey(data, "pageUp")) {
      this.scrollUp(Math.max(1, Math.floor(this.lastViewportHeight / 2)));
      return;
    }
    if (isKey(data, "pageDown")) {
      this.scrollDown(Math.max(1, Math.floor(this.lastViewportHeight / 2)));
      return;
    }
    if (isKey(data, "g") || isKey(data, "home")) {
      this.follow = false;
      this.scrollOffset = 0;
      this.requestRender();
      return;
    }
    if (isKey(data, "shift+g") || data === "G" || isKey(data, "end")) {
      this.follow = true;
      this.scrollOffset = this.maxScrollOffset();
      this.requestRender();
      return;
    }
    if (isKey(data, "f")) {
      if (this.follow) {
        this.follow = false;
        this.scrollOffset = this.maxScrollOffset();
      } else {
        this.follow = true;
        this.scrollOffset = this.maxScrollOffset();
      }
      this.requestRender();
      return;
    }

    // Tab switching
    if (isKey(data, "tab")) {
      this.activeTab = this.activeTab === "output" ? "activity" : "output";
      this.follow = this.defaultFollowFor(selected);
      this.scrollOffset = 0;
      this.requestRender();
      return;
    }
    if (isKey(data, "1")) {
      if (this.activeTab !== "output") {
        this.activeTab = "output";
        this.follow = this.defaultFollowFor(selected);
        this.scrollOffset = 0;
      }
      this.requestRender();
      return;
    }
    if (isKey(data, "2")) {
      if (this.activeTab !== "activity") {
        this.activeTab = "activity";
        this.follow = this.defaultFollowFor(selected);
        this.scrollOffset = 0;
      }
      this.requestRender();
      return;
    }

    // Zoom / drill-down
    if (isKey(data, "z")) {
      if (selected) {
        this.zoomed = !this.zoomed;
        this.requestRender();
      }
      return;
    }
    if (isKey(data, "return")) {
      if (!selected) return;
      if (this.isNarrow()) {
        if (this.narrowPane === "list") {
          this.narrowPane = "detail";
        } else {
          this.zoomed = !this.zoomed;
        }
      } else {
        this.zoomed = !this.zoomed;
      }
      this.requestRender();
      return;
    }

    // Selection navigation (tui.select.up/down + up/down + k/j)
    if (
      isSelectBinding(data, "tui.select.up") ||
      isKey(data, "up") ||
      isKey(data, "k")
    ) {
      this.selectDelta(items, -1);
      return;
    }
    if (
      isSelectBinding(data, "tui.select.down") ||
      isKey(data, "down") ||
      isKey(data, "j")
    ) {
      this.selectDelta(items, 1);
      return;
    }

    // Inline steer compose
    if (isKey(data, "s")) {
      if (!selected) {
        this.statusMessage = "No session selected.";
      } else if (!selected.canSteer) {
        this.statusMessage = `Cannot steer: session is ${selected.status}.`;
      } else {
        this.steerMode = true;
        this.steerTargetSessionId = selected.session_id;
        this.steerBuffer = "";
        this.statusMessage = undefined;
      }
      this.requestRender();
      return;
    }

    // Inline abort confirm (pinned to pendingAbortSessionId)
    if (isKey(data, "x")) {
      if (!selected) {
        this.statusMessage = "No session selected.";
      } else if (!selected.canAbort) {
        this.statusMessage = `Cannot abort: session is ${selected.status}.`;
      } else {
        this.pendingAbortSessionId = selected.session_id;
        this.statusMessage = undefined;
      }
      this.requestRender();
      return;
    }

    // Manual refresh
    if (isKey(data, "r")) {
      this.statusMessage = "Refreshed.";
      this.requestRender();
    }
  }

  handleMouse(event: TuiMouseEvent): TuiMouseEventResult | undefined {
    if (this.steerMode || this.pendingAbortSessionId !== undefined) {
      return undefined;
    }

    const items = this.source.listFleetSessions(this.context);
    const selected = this.syncSelection(items);

    if (event.type === "wheel") {
      const delta = event.wheelDelta ?? 0;
      if (delta === 0) return undefined;

      if (this.leftPaneEndX === 0 || event.x > this.leftPaneEndX) {
        if (delta < 0) {
          this.scrollUp(-delta * 3);
        } else {
          this.scrollDown(delta * 3);
        }
        return { handled: true, render: true };
      }

      this.selectDelta(items, delta < 0 ? -1 : 1);
      return { handled: true, render: true };
    }

    if (
      (event.type === "press" || event.type === "click") &&
      event.button === "left"
    ) {
      if (event.x < this.leftPaneEndX && this.rowSessionIds.has(event.y)) {
        const sessionId = this.rowSessionIds.get(event.y)!;
        const target = items.find((item) => item.session_id === sessionId);
        if (!target) return undefined;

        if (event.type === "press") {
          if (target.session_id !== this.selectedSessionId) {
            this.selectedSessionId = target.session_id;
            this.follow = this.defaultFollowFor(target);
            this.scrollOffset = 0;
            this.statusMessage = undefined;
          }
          this.pendingAbortSessionId = undefined;
          this.requestRender();
          return { handled: true, render: true };
        }

        if (target.session_id !== this.selectedSessionId) {
          this.selectedSessionId = target.session_id;
          this.follow = this.defaultFollowFor(target);
          this.scrollOffset = 0;
          this.statusMessage = undefined;
        }
        if (
          (event.clickCount ?? 1) >= 2 ||
          (this.isNarrow() && this.narrowPane === "list")
        ) {
          if (this.isNarrow() && this.narrowPane === "list") {
            this.narrowPane = "detail";
          } else {
            this.zoomed = !this.zoomed;
          }
          this.requestRender();
          return { handled: true, render: true };
        }
        return { handled: true, render: false };
      }

      if (event.type === "press") {
        const hitTab = this.tabHitTargets.find(
          (t) => event.y === t.y && event.x >= t.start && event.x < t.end,
        );
        if (hitTab) {
          if (this.activeTab !== hitTab.tab) {
            this.activeTab = hitTab.tab;
            this.follow = this.defaultFollowFor(selected);
            this.scrollOffset = 0;
          }
          this.requestRender();
          return { handled: true, render: true };
        }
      }
    }

    return undefined;
  }

  private handleSteerInput(data: string): void {
    if (isKey(data, "escape")) {
      this.steerMode = false;
      this.steerTargetSessionId = undefined;
      this.steerBuffer = "";
      this.statusMessage = "Steer cancelled.";
      this.requestRender();
      return;
    }
    if (isKey(data, "return")) {
      const prompt = this.steerBuffer.trim();
      const targetId = this.steerTargetSessionId;
      if (!targetId || prompt.length === 0) {
        this.statusMessage = "Steer prompt cannot be empty.";
        this.requestRender();
        return;
      }
      this.steerMode = false;
      this.steerTargetSessionId = undefined;
      this.steerBuffer = "";
      this.statusMessage = "Steering session...";
      this.requestRender();
      void this.source
        .steerFleetSession(targetId, prompt, this.context)
        .then(() => {
          if (this.disposed) return;
          this.statusMessage = "Steered session.";
          this.requestRender();
        })
        .catch((err) => {
          if (this.disposed) return;
          this.statusMessage = `Steer failed: ${errorMessageOf(err)}`;
          this.requestRender();
        });
      return;
    }
    if (isKey(data, "backspace")) {
      if (this.steerBuffer.length > 0) {
        this.steerBuffer = deleteLastGrapheme(this.steerBuffer);
        this.requestRender();
      }
      return;
    }
    const printable = extractPrintableInput(data);
    if (printable.length > 0) {
      this.steerBuffer += printable;
      this.requestRender();
    }
  }

  private handleAbortConfirmInput(data: string): void {
    if (isKey(data, "n") || isKey(data, "escape")) {
      this.pendingAbortSessionId = undefined;
      this.statusMessage = "Abort cancelled.";
      this.requestRender();
      return;
    }
    if (isKey(data, "x") || isKey(data, "y") || isKey(data, "return")) {
      const targetId = this.pendingAbortSessionId;
      this.pendingAbortSessionId = undefined;
      if (!targetId) return;
      this.statusMessage = "Aborting session...";
      this.requestRender();
      void this.source
        .abortFleetSession(targetId, this.context)
        .then(() => {
          if (this.disposed) return;
          this.statusMessage = "Aborted session.";
          this.requestRender();
        })
        .catch((err) => {
          if (this.disposed) return;
          this.statusMessage = `Abort failed: ${errorMessageOf(err)}`;
          this.requestRender();
        });
    }
  }

  private renderMasterRow(
    item: FleetSessionItem,
    isSelected: boolean,
    width: number,
  ): string {
    const cursor = isSelected ? safeFg(this.theme, "accent", "▸") : " ";
    const icon = safeFg(
      this.theme,
      STATUS_COLORS[item.status],
      STATUS_ICONS[item.status],
    );
    const agent = sanitizeInline(item.agent);
    const elapsed = formatElapsed(item.elapsedMs);
    const extra = item.currentTool
      ? ` · ${sanitizeInline(item.currentTool)}`
      : item.status === "queued" && item.queuePosition !== undefined
        ? ` · #${item.queuePosition}`
        : ` · ${item.session_id}`;
    const labelPart = isSelected
      ? safeFg(this.theme, "text", safeBold(this.theme, agent))
      : safeFg(this.theme, "text", agent);
    const metaPart = safeFg(this.theme, "dim", ` ${elapsed}${extra}`);
    return pad(`${cursor} ${icon} ${labelPart}${metaPart}`, width);
  }

  private renderDetailPane(
    item: FleetSessionItem | undefined,
    width: number,
    detailStartX: number,
    detailStartY: number,
    maxTotalLines?: number,
  ): string[] {
    if (!item) {
      this.lastBodyLineCount = 0;
      return [safeFg(this.theme, "dim", "No subagent sessions.")];
    }

    const lines: string[] = [];
    const icon = safeFg(
      this.theme,
      STATUS_COLORS[item.status],
      STATUS_ICONS[item.status],
    );
    const headerLine =
      `${icon} ${safeFg(this.theme, "text", safeBold(this.theme, sanitizeInline(item.agent)))} ` +
      safeFg(
        this.theme,
        "dim",
        `· ${item.session_id} · ${item.status} · ${formatElapsed(item.elapsedMs)}`,
      );
    lines.push(pad(headerLine, width));

    const tokenSummary =
      item.totalTokens !== undefined
        ? ` · ${formatCompactTokens(item.totalTokens)} tok`
        : "";
    const toolSummary = item.currentTool
      ? ` · tool:${sanitizeInline(item.currentTool)}`
      : "";
    const queueSummary =
      item.status === "queued" && item.queuePosition !== undefined
        ? ` · queue:#${item.queuePosition}`
        : "";
    const metaLine = safeFg(
      this.theme,
      "muted",
      `${sanitizeInline(item.model)} · ${item.thinking} · turns:${item.turns} · tools:${item.toolUses}${tokenSummary}${toolSummary}${queueSummary}`,
    );
    lines.push(pad(metaLine, width));

    // Tabs bar
    const outputTabLabel =
      this.activeTab === "output" ? "[1:Output]" : " 1:Output ";
    const activityTabLabel =
      this.activeTab === "activity" ? "[2:Activity]" : " 2:Activity ";
    const outputTab =
      this.activeTab === "output"
        ? safeFg(this.theme, "accent", safeBold(this.theme, outputTabLabel))
        : safeFg(this.theme, "dim", outputTabLabel);
    const activityTab =
      this.activeTab === "activity"
        ? safeFg(this.theme, "accent", safeBold(this.theme, activityTabLabel))
        : safeFg(this.theme, "dim", activityTabLabel);
    if (maxTotalLines === undefined || lines.length < maxTotalLines) {
      const tabsY = detailStartY + lines.length;
      const detailEndX = detailStartX + width;
      const outputWidth = visibleWidth(outputTabLabel);
      const activityWidth = visibleWidth(activityTabLabel);
      const outputStart = detailStartX;
      const outputEnd = Math.min(detailEndX, outputStart + outputWidth);
      if (outputEnd > outputStart) {
        this.tabHitTargets.push({
          y: tabsY,
          start: outputStart,
          end: outputEnd,
          tab: "output",
        });
      }
      const activityStart = detailStartX + outputWidth + 1;
      const activityEnd = Math.min(detailEndX, activityStart + activityWidth);
      if (activityEnd > activityStart) {
        this.tabHitTargets.push({
          y: tabsY,
          start: activityStart,
          end: activityEnd,
          tab: "activity",
        });
      }
    }
    const followIndicator = this.follow
      ? safeFg(this.theme, "accent", "follow:on")
      : safeFg(this.theme, "dim", "follow:off");
    const zoomIndicator = this.zoomed
      ? safeFg(this.theme, "warning", " [zoom]")
      : "";
    lines.push(
      pad(
        `${outputTab} ${activityTab}  ${followIndicator}${zoomIndicator}`,
        width,
      ),
    );
    lines.push(safeFg(this.theme, "border", "─".repeat(Math.max(1, width))));

    // Always-visible error banner on failures
    if (item.error) {
      const errHeader = safeFg(
        this.theme,
        "error",
        `✕ Error [${sanitizeInline(item.error.code)}]: ${sanitizeInline(item.error.message)}`,
      );
      for (const wrapped of wrapSafeLines([errHeader], width)) {
        lines.push(pad(wrapped, width));
      }
      if (item.error.providerMessage) {
        const providerLine = safeFg(
          this.theme,
          "error",
          `  Provider: ${sanitizeInline(item.error.providerMessage)}`,
        );
        for (const wrapped of wrapSafeLines([providerLine], width)) {
          lines.push(pad(wrapped, width));
        }
      }
    }

    // Body content (scrollable)
    const rawBodyLines =
      this.activeTab === "output"
        ? this.buildOutputLines(item, width)
        : this.buildActivityLines(item, width);

    this.lastBodyLineCount = rawBodyLines.length;
    const viewportHeight =
      maxTotalLines !== undefined
        ? Math.max(1, maxTotalLines - lines.length)
        : Math.max(4, this.detailPageSize);
    this.lastViewportHeight = viewportHeight;
    const maxOffset = Math.max(
      0,
      rawBodyLines.length - this.lastViewportHeight,
    );
    const effectiveOffset = this.follow
      ? maxOffset
      : Math.min(this.scrollOffset, maxOffset);
    this.scrollOffset = effectiveOffset;

    const visibleBody = rawBodyLines.slice(
      effectiveOffset,
      effectiveOffset + this.lastViewportHeight,
    );
    for (const line of visibleBody) {
      lines.push(pad(line, width));
    }
    for (let i = visibleBody.length; i < this.lastViewportHeight; i++) {
      lines.push(" ".repeat(Math.max(0, width)));
    }
    return maxTotalLines !== undefined ? lines.slice(0, maxTotalLines) : lines;
  }

  private buildOutputLines(item: FleetSessionItem, width: number): string[] {
    if (!item.output || item.output.length === 0) {
      return [
        safeFg(
          this.theme,
          "dim",
          isTerminalStatus(item.status)
            ? "(no output)"
            : "(waiting for output...)",
        ),
      ];
    }
    return wrapSafeLines(sanitizeMultiline(item.output), width);
  }

  private buildActivityLines(item: FleetSessionItem, width: number): string[] {
    if (item.activity.length === 0) {
      return [safeFg(this.theme, "dim", "(no activity recorded)")];
    }
    const formatted = item.activity.map((entry) =>
      formatActivityLine(entry, this.theme),
    );
    return wrapSafeLines(formatted, width);
  }

  private renderActionOrFooter(
    items: readonly FleetSessionItem[],
    innerWidth: number,
  ): string[] {
    const out: string[] = [];
    if (this.steerMode) {
      const target = items.find(
        (item) => item.session_id === this.steerTargetSessionId,
      );
      const label = target
        ? `${sanitizeInline(target.agent)} (${target.session_id})`
        : (this.steerTargetSessionId ?? "");
      out.push(
        pad(
          safeFg(this.theme, "accent", `Steer ${label}> `) +
            safeFg(this.theme, "text", `${sanitizeInline(this.steerBuffer)}▌`),
          innerWidth,
        ),
      );
      out.push(
        pad(
          safeFg(this.theme, "dim", "Enter send · Esc cancel · Ctrl+C close"),
          innerWidth,
        ),
      );
      return out;
    }

    if (this.pendingAbortSessionId !== undefined) {
      const target = items.find(
        (item) => item.session_id === this.pendingAbortSessionId,
      );
      const label = target
        ? `${sanitizeInline(target.agent)} (${target.session_id})`
        : this.pendingAbortSessionId;
      out.push(
        pad(
          safeFg(
            this.theme,
            "error",
            `Abort ${label}? [x/y/Enter] confirm · [n/Esc] cancel`,
          ),
          innerWidth,
        ),
      );
      return out;
    }

    if (this.statusMessage) {
      out.push(
        pad(safeFg(this.theme, "warning", this.statusMessage), innerWidth),
      );
    }

    const hint = this.isNarrow()
      ? this.narrowPane === "list"
        ? "↑↓ select · Enter open · s steer · x abort · r refresh · Esc close"
        : "Shift+J/K PgUp/Dn scroll · Tab tabs · s steer · x abort · Esc back"
      : "↑↓ select · Enter/z zoom · Tab/1/2 tabs · Shift+J/K g/G/f scroll · s steer · x abort · r · q close";
    out.push(pad(safeFg(this.theme, "dim", hint), innerWidth));
    return out;
  }

  render(width: number): string[] {
    this.leftPaneEndX = 0;
    this.rowSessionIds.clear();
    this.tabHitTargets = [];

    if (!Number.isFinite(width) || width <= 0) return [];
    const safeWidth = Math.max(24, Math.floor(width));
    this.lastRenderWidth = safeWidth;
    const innerWidth = safeWidth - 2;

    const items = this.source.listFleetSessions(this.context);
    const selected = this.syncSelection(items);
    const selectedIdx = Math.max(
      0,
      items.findIndex((item) => item.session_id === selected?.session_id),
    );
    const activeCount = items.filter(
      (item) => !isTerminalStatus(item.status),
    ).length;

    const title =
      safeFg(this.theme, "accent", safeBold(this.theme, "Subagent Fleet")) +
      safeFg(
        this.theme,
        "dim",
        ` · ${activeCount} active · ${items.length} total`,
      );

    const footerLines = this.renderActionOrFooter(items, innerWidth);
    const terminalRows = (
      this.tui as { terminal?: { rows?: number } } | undefined
    )?.terminal?.rows;
    const maxTotalRows =
      typeof terminalRows === "number" &&
      Number.isFinite(terminalRows) &&
      terminalRows > 0
        ? Math.max(8, Math.floor(terminalRows * 0.85))
        : undefined;
    // Outer chrome: topBorder(1) + title(1) + topDivider(1) + bottomDivider(1) + footer + bottomBorder(1)
    const outerChromeLines = 5 + footerLines.length;
    const maxBodyAreaHeight =
      maxTotalRows !== undefined
        ? Math.max(3, maxTotalRows - outerChromeLines)
        : undefined;

    const contentLines: string[] = [
      pad(title, innerWidth),
      safeFg(this.theme, "border", "─".repeat(innerWidth)),
    ];
    const bodyStartY = 1 + contentLines.length;

    if (items.length === 0) {
      this.lastBodyLineCount = 0;
      contentLines.push(
        pad(
          safeFg(this.theme, "dim", "No subagent sessions in this workspace."),
          innerWidth,
        ),
      );
    } else if (this.zoomed) {
      this.leftPaneEndX = 0;
      contentLines.push(
        ...this.renderDetailPane(
          selected,
          innerWidth,
          1,
          bodyStartY,
          maxBodyAreaHeight,
        ),
      );
    } else if (innerWidth < WIDE_SPLIT_MIN_INNER_WIDTH) {
      if (this.narrowPane === "detail") {
        this.leftPaneEndX = 0;
        contentLines.push(
          ...this.renderDetailPane(
            selected,
            innerWidth,
            1,
            bodyStartY,
            maxBodyAreaHeight,
          ),
        );
      } else {
        this.leftPaneEndX = safeWidth;
        const visibleItems =
          maxBodyAreaHeight !== undefined
            ? sliceWindow(items, selectedIdx, maxBodyAreaHeight)
            : items;
        for (const item of visibleItems) {
          this.rowSessionIds.set(1 + contentLines.length, item.session_id);
          contentLines.push(
            this.renderMasterRow(
              item,
              item.session_id === selected?.session_id,
              innerWidth,
            ),
          );
        }
      }
    } else {
      // Wide split pane
      const leftWidth = Math.max(
        24,
        Math.min(36, Math.floor(innerWidth * 0.34)),
      );
      const rightWidth = innerWidth - leftWidth - 3;
      this.leftPaneEndX = 1 + leftWidth + 1;
      const detailStartX = 1 + leftWidth + 3;
      const detailLines = this.renderDetailPane(
        selected,
        rightWidth,
        detailStartX,
        bodyStartY,
        maxBodyAreaHeight,
      );
      const masterMaxRows = maxBodyAreaHeight ?? detailLines.length;
      const visibleItems = sliceWindow(items, selectedIdx, masterMaxRows);
      for (let i = 0; i < visibleItems.length; i++) {
        this.rowSessionIds.set(bodyStartY + i, visibleItems[i].session_id);
      }
      const leftLines = visibleItems.map((item) =>
        this.renderMasterRow(
          item,
          item.session_id === selected?.session_id,
          leftWidth,
        ),
      );
      const rowCount = Math.max(leftLines.length, detailLines.length);
      const sep = safeFg(this.theme, "border", " │ ");
      for (let i = 0; i < rowCount; i++) {
        const left = leftLines[i] ?? " ".repeat(leftWidth);
        const right = detailLines[i] ?? " ".repeat(rightWidth);
        contentLines.push(`${left}${sep}${right}`);
      }
    }

    contentLines.push(safeFg(this.theme, "border", "─".repeat(innerWidth)));
    contentLines.push(...footerLines);

    return addBoxBorder(contentLines, safeWidth, this.theme);
  }
}

export type FleetPickerResult =
  { action: "open"; sessionId: string } | { action: "close" } | undefined;

export interface FleetPickerOptions {
  debounceMs?: number;
  tickMs?: number;
  maxVisibleRows?: number;
}

/**
 * Compact inline bottom agent selector (`ctx.ui.custom(..., { overlay: false })`).
 * Triggered from an empty chat editor on `tui.select.up` / `tui.select.down`
 * when at least one subagent session exists.
 */
export class FleetPickerComponent implements Focusable {
  focused = false;

  private selectedSessionId: string | undefined;
  private pendingAbortSessionId: string | undefined;
  private statusMessage: string | undefined;
  private rowSessionIds = new Map<number, string>();

  private readonly debounceMs: number;
  private readonly maxVisibleRows: number;
  private readonly unsubscribe: () => void;
  private renderTimer: ReturnType<typeof setTimeout> | null = null;
  private tickTimer: ReturnType<typeof setInterval> | null = null;
  private disposed = false;

  constructor(
    private readonly tui: TUI,
    private readonly theme: Theme,
    private readonly source: FleetInspectorSource,
    private readonly context: ExtensionContext,
    private readonly done: (result: FleetPickerResult) => void,
    options?: FleetPickerOptions,
  ) {
    this.debounceMs = options?.debounceMs ?? DEFAULT_DEBOUNCE_MS;
    this.maxVisibleRows =
      typeof options?.maxVisibleRows === "number" && options.maxVisibleRows > 0
        ? Math.floor(options.maxVisibleRows)
        : DEFAULT_PICKER_MAX_ROWS;
    const tickMs = options?.tickMs ?? DEFAULT_TICK_MS;

    const initialItems = this.source.listFleetSessions(this.context);
    this.selectedSessionId = initialItems[0]?.session_id;

    this.unsubscribe = this.source.subscribeFleet(this.context, () => {
      this.scheduleRender();
    });

    this.tickTimer = setInterval(() => {
      if (this.hasActiveSessions()) {
        this.scheduleRender();
      }
    }, tickMs);
    this.tickTimer.unref?.();
  }

  private hasActiveSessions(): boolean {
    return this.source
      .listFleetSessions(this.context)
      .some((item) => !isTerminalStatus(item.status));
  }

  private scheduleRender(): void {
    if (this.disposed || this.renderTimer !== null) return;
    this.renderTimer = setTimeout(() => {
      this.renderTimer = null;
      if (!this.disposed) {
        this.requestRender();
      }
    }, this.debounceMs);
    this.renderTimer.unref?.();
  }

  private requestRender(): void {
    try {
      this.tui.requestRender();
    } catch {
      // Best-effort redraw during teardown.
    }
  }

  private finish(result: FleetPickerResult): void {
    this.dispose();
    this.done(result);
  }

  invalidate(): void {
    // Stateless line rendering.
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.unsubscribe();
    if (this.renderTimer !== null) {
      clearTimeout(this.renderTimer);
      this.renderTimer = null;
    }
    if (this.tickTimer !== null) {
      clearInterval(this.tickTimer);
      this.tickTimer = null;
    }
  }

  private syncSelection(
    items: readonly FleetSessionItem[],
  ): FleetSessionItem | undefined {
    if (items.length === 0) {
      this.selectedSessionId = undefined;
      return undefined;
    }
    if (this.selectedSessionId !== undefined) {
      const anchored = items.find(
        (item) => item.session_id === this.selectedSessionId,
      );
      if (anchored) return anchored;
    }
    this.selectedSessionId = items[0].session_id;
    return items[0];
  }

  handleInput(data: string): void {
    if (isKey(data, "ctrl+c")) {
      this.finish({ action: "close" });
      return;
    }

    if (this.pendingAbortSessionId !== undefined) {
      if (isKey(data, "n") || isKey(data, "escape")) {
        this.pendingAbortSessionId = undefined;
        this.statusMessage = "Abort cancelled.";
        this.requestRender();
        return;
      }
      if (isKey(data, "x") || isKey(data, "y") || isKey(data, "return")) {
        const targetId = this.pendingAbortSessionId;
        this.pendingAbortSessionId = undefined;
        this.statusMessage = "Aborting session...";
        this.requestRender();
        void this.source
          .abortFleetSession(targetId, this.context)
          .then(() => {
            if (this.disposed) return;
            this.statusMessage = "Aborted session.";
            this.requestRender();
          })
          .catch((err) => {
            if (this.disposed) return;
            this.statusMessage = `Abort failed: ${errorMessageOf(err)}`;
            this.requestRender();
          });
      }
      return;
    }

    if (isKey(data, "escape") || isKey(data, "q")) {
      this.finish({ action: "close" });
      return;
    }

    const items = this.source.listFleetSessions(this.context);
    const selected = this.syncSelection(items);

    if (
      isSelectBinding(data, "tui.select.up") ||
      isKey(data, "up") ||
      isKey(data, "k")
    ) {
      if (items.length === 0) return;
      const idx = Math.max(
        0,
        items.findIndex((item) => item.session_id === this.selectedSessionId),
      );
      this.selectedSessionId = items[Math.max(0, idx - 1)].session_id;
      this.statusMessage = undefined;
      this.requestRender();
      return;
    }

    if (
      isSelectBinding(data, "tui.select.down") ||
      isKey(data, "down") ||
      isKey(data, "j")
    ) {
      if (items.length === 0) return;
      const idx = Math.max(
        0,
        items.findIndex((item) => item.session_id === this.selectedSessionId),
      );
      this.selectedSessionId =
        items[Math.min(items.length - 1, idx + 1)].session_id;
      this.statusMessage = undefined;
      this.requestRender();
      return;
    }

    if (isKey(data, "return")) {
      if (selected) {
        this.finish({ action: "open", sessionId: selected.session_id });
      } else {
        this.finish({ action: "close" });
      }
      return;
    }

    if (isKey(data, "x")) {
      if (!selected) {
        this.statusMessage = "No session selected.";
      } else if (!selected.canAbort) {
        this.statusMessage = `Cannot abort: session is ${selected.status}.`;
      } else {
        this.pendingAbortSessionId = selected.session_id;
        this.statusMessage = undefined;
      }
      this.requestRender();
    }
  }

  handleMouse(event: TuiMouseEvent): TuiMouseEventResult | undefined {
    if (this.pendingAbortSessionId !== undefined) {
      return undefined;
    }

    if (event.type === "wheel") {
      const delta = event.wheelDelta ?? 0;
      if (delta === 0) return undefined;
      const items = this.source.listFleetSessions(this.context);
      this.syncSelection(items);
      if (items.length > 0) {
        const idx = Math.max(
          0,
          items.findIndex((item) => item.session_id === this.selectedSessionId),
        );
        const step = delta < 0 ? -1 : 1;
        this.selectedSessionId =
          items[Math.max(0, Math.min(items.length - 1, idx + step))].session_id;
        this.statusMessage = undefined;
      }
      this.requestRender();
      return { handled: true, render: true };
    }

    if (
      (event.type === "press" || event.type === "click") &&
      event.button === "left" &&
      this.rowSessionIds.has(event.y)
    ) {
      const sessionId = this.rowSessionIds.get(event.y)!;
      const items = this.source.listFleetSessions(this.context);
      const target = items.find((item) => item.session_id === sessionId);
      if (!target) return undefined;

      this.selectedSessionId = target.session_id;
      this.statusMessage = undefined;
      if (event.type === "press") {
        this.requestRender();
        return { handled: true, render: true };
      }

      this.finish({ action: "open", sessionId: target.session_id });
      return { handled: true, render: false };
    }

    return undefined;
  }

  render(width: number): string[] {
    this.rowSessionIds.clear();
    if (!Number.isFinite(width) || width <= 0) return [];
    const safeWidth = Math.max(24, Math.floor(width));
    const innerWidth = safeWidth - 2;
    const items = this.source.listFleetSessions(this.context);
    const selected = this.syncSelection(items);
    const activeCount = items.filter(
      (item) => !isTerminalStatus(item.status),
    ).length;

    const header =
      safeFg(this.theme, "accent", safeBold(this.theme, "Subagents")) +
      safeFg(
        this.theme,
        "dim",
        ` · ${activeCount} active · ${items.length} total  (↑↓ select · Enter open · x abort · Esc close)`,
      );

    const lines: string[] = [pad(header, innerWidth)];

    if (items.length === 0) {
      lines.push(
        pad(safeFg(this.theme, "dim", "No subagent sessions."), innerWidth),
      );
    } else {
      const selectedIdx = Math.max(
        0,
        items.findIndex((item) => item.session_id === selected?.session_id),
      );
      const start = Math.max(
        0,
        Math.min(
          selectedIdx - Math.floor(this.maxVisibleRows / 2),
          Math.max(0, items.length - this.maxVisibleRows),
        ),
      );
      const visible = items.slice(start, start + this.maxVisibleRows);
      for (const item of visible) {
        this.rowSessionIds.set(1 + lines.length, item.session_id);
        const isSelected = item.session_id === selected?.session_id;
        const cursor = isSelected ? safeFg(this.theme, "accent", "▸") : " ";
        const icon = safeFg(
          this.theme,
          STATUS_COLORS[item.status],
          STATUS_ICONS[item.status],
        );
        const agent = sanitizeInline(item.agent);
        const toolOrQueue = item.currentTool
          ? ` · ${sanitizeInline(item.currentTool)}`
          : item.status === "queued" && item.queuePosition !== undefined
            ? ` · queue #${item.queuePosition}`
            : "";
        const row =
          `${cursor} ${icon} ` +
          (isSelected
            ? safeFg(this.theme, "text", safeBold(this.theme, agent))
            : safeFg(this.theme, "text", agent)) +
          safeFg(
            this.theme,
            "dim",
            ` · ${item.session_id} [${item.status}] ${formatElapsed(item.elapsedMs)}${toolOrQueue}`,
          );
        lines.push(pad(row, innerWidth));
      }
    }

    if (this.pendingAbortSessionId !== undefined) {
      const target = items.find(
        (item) => item.session_id === this.pendingAbortSessionId,
      );
      const label = target
        ? `${sanitizeInline(target.agent)} (${target.session_id})`
        : this.pendingAbortSessionId;
      lines.push(
        pad(
          safeFg(
            this.theme,
            "error",
            `Abort ${label}? [x/y/Enter] confirm · [n/Esc] cancel`,
          ),
          innerWidth,
        ),
      );
    } else if (this.statusMessage) {
      lines.push(
        pad(safeFg(this.theme, "warning", this.statusMessage), innerWidth),
      );
    }

    return addBoxBorder(lines, safeWidth, this.theme);
  }
}
