import type { ExtensionContext, Theme } from "@earendil-works/pi-coding-agent";
import {
  getKeybindings,
  KeybindingsManager,
  setKeybindings,
  stripTerminalSequences,
  TUI_KEYBINDINGS,
  type TUI,
  type TuiMouseEvent,
  visibleWidth,
} from "@earendil-works/pi-tui";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  FleetOverlayComponent,
  FleetPickerComponent,
  type FleetPickerResult,
  formatFleetPlainSummary,
} from "../src/runtime/fleet-view.js";
import type {
  FleetInspectorSource,
  FleetSessionItem,
} from "../src/runtime/session-manager.js";
import type { SessionId } from "../src/types.js";

const mockTheme: Theme = {
  fg: (_color: string, text: string) => text,
  bold: (text: string) => text,
} as unknown as Theme;

const mockContext = {
  cwd: "/workspace",
  mode: "tui",
  sessionManager: { getSessionId: () => "parent-1" },
} as unknown as ExtensionContext;

function makeItem(overrides: Partial<FleetSessionItem> = {}): FleetSessionItem {
  return {
    session_id: "00000000-0000-0001" as SessionId,
    agent: "developer",
    status: "running",
    phase: "working · turn 2 · 3 tools",
    model: "acme/model",
    thinking: "medium",
    createdAt: "2026-01-01T00:00:00.000Z",
    startedAt: "2026-01-01T00:00:01.000Z",
    elapsedMs: 12_500,
    turns: 2,
    toolUses: 3,
    totalTokens: 1500,
    currentTool: "read",
    canSteer: true,
    canAbort: true,
    canResume: false,
    restoredFromDisk: false,
    output: "Line 1\nLine 2\nLine 3",
    activity: [
      {
        timestamp: "2026-01-01T00:00:01.000Z",
        kind: "lifecycle",
        text: "Session started",
      },
      {
        timestamp: "2026-01-01T00:00:02.000Z",
        kind: "tool_start",
        text: "read src/index.ts",
      },
    ],
    ...overrides,
  };
}

function createMockSource(initialItems: FleetSessionItem[]) {
  let items = [...initialItems];
  const listeners = new Set<() => void>();
  const steerFleetSession = vi.fn(async (sessionId: string) => ({
    session_id: sessionId,
    status: "running" as const,
    steered: true as const,
  }));
  const abortFleetSession = vi.fn(async (sessionId: string) => ({
    session_id: sessionId,
    agent: "developer",
    model: "acme/model",
    thinking: "medium" as const,
    status: "aborted" as const,
    created_at: "2026-01-01T00:00:00.000Z",
    completed_at: "2026-01-01T00:00:10.000Z",
  }));

  const source: FleetInspectorSource = {
    listFleetSessions: () => [...items],
    getFleetSession: (id) => items.find((item) => item.session_id === id),
    subscribeFleet: (_ctx, listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    steerFleetSession,
    abortFleetSession,
  };

  return {
    source,
    setItems(next: FleetSessionItem[]) {
      items = [...next];
    },
    emit() {
      for (const listener of listeners) listener();
    },
    listenerCount: () => listeners.size,
    steerFleetSession,
    abortFleetSession,
  };
}

function createMockTui() {
  const requestRender = vi.fn();
  return {
    tui: { requestRender } as unknown as TUI,
    requestRender,
  };
}

function makeMouseEvent(overrides: Partial<TuiMouseEvent>): TuiMouseEvent {
  return {
    type: "press",
    button: "left",
    x: 0,
    y: 0,
    screenX: overrides.x ?? 0,
    screenY: overrides.y ?? 0,
    width: 100,
    height: 24,
    shift: false,
    alt: false,
    ctrl: false,
    ...overrides,
  };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("FleetOverlayComponent", () => {
  it("renders wide split pane when innerWidth >= 72 and narrow single pane when innerWidth < 72", () => {
    const { source } = createMockSource([
      makeItem({
        session_id: "00000000-0000-0001" as SessionId,
        agent: "alpha",
        output: "Alpha output body",
      }),
      makeItem({
        session_id: "00000000-0000-0002" as SessionId,
        agent: "beta",
        status: "completed",
        canSteer: false,
        canAbort: false,
        output: "Beta output body",
      }),
    ]);
    const { tui } = createMockTui();
    const done = vi.fn();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      source,
      mockContext,
      done,
    );

    // Wide: width 90 -> innerWidth 88 >= 72 -> split pane with separator and both list + detail
    const wideLines = overlay.render(90);
    const wideText = wideLines.join("\n");
    expect(wideText).toContain(" │ ");
    expect(wideText).toContain("alpha");
    expect(wideText).toContain("beta");
    expect(wideText).toContain("Alpha output body");
    for (const line of wideLines) {
      expect(visibleWidth(line)).toBeLessThanOrEqual(90);
    }

    // Narrow: width 60 -> innerWidth 58 < 72 -> single-pane list without detail body
    const narrowListLines = overlay.render(60);
    const narrowListText = narrowListLines.join("\n");
    expect(narrowListText).not.toContain(" │ ");
    expect(narrowListText).toContain("alpha");
    expect(narrowListText).toContain("beta");
    expect(narrowListText).not.toContain("Alpha output body");
    for (const line of narrowListLines) {
      expect(visibleWidth(line)).toBeLessThanOrEqual(60);
    }

    // Drill down with Enter in narrow mode -> shows detail
    overlay.handleInput("\r");
    const narrowDetailText = overlay.render(60).join("\n");
    expect(narrowDetailText).toContain("Alpha output body");

    // Esc returns to list rather than closing
    overlay.handleInput("\x1b");
    expect(done).not.toHaveBeenCalled();
    expect(overlay.render(60).join("\n")).not.toContain("Alpha output body");

    // Second Esc closes overlay
    overlay.handleInput("\x1b");
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("supports detail zoom via z and Enter in wide mode, and Esc exits zoom before closing", () => {
    const { source } = createMockSource([
      makeItem({
        session_id: "00000000-0000-0001" as SessionId,
        agent: "alpha",
        output: "Zoomable detail",
      }),
      makeItem({
        session_id: "00000000-0000-0002" as SessionId,
        agent: "beta",
      }),
    ]);
    const { tui } = createMockTui();
    const done = vi.fn();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      source,
      mockContext,
      done,
    );

    expect(overlay.render(100).join("\n")).toContain(" │ ");

    // Enter zooms in wide mode
    overlay.handleInput("\r");
    const zoomedText = overlay.render(100).join("\n");
    expect(zoomedText).not.toContain(" │ ");
    expect(zoomedText).toContain("[zoom]");
    expect(zoomedText).toContain("Zoomable detail");

    // Esc exits zoom without closing
    overlay.handleInput("\x1b");
    expect(done).not.toHaveBeenCalled();
    expect(overlay.render(100).join("\n")).toContain(" │ ");

    // z toggles zoom on and off
    overlay.handleInput("z");
    expect(overlay.render(100).join("\n")).toContain("[zoom]");
    overlay.handleInput("z");
    expect(overlay.render(100).join("\n")).not.toContain("[zoom]");

    overlay.dispose();
  });

  it("toggles Output and Activity tabs with Tab, 1, 2 and shows error/providerMessage banner on failures", () => {
    const { source } = createMockSource([
      makeItem({
        status: "failed",
        canSteer: false,
        canAbort: false,
        output: "Partial failure output",
        error: {
          code: "CHILD_EXECUTION_FAILED",
          message: "Model stopped unexpectedly",
          providerMessage: "Upstream 503 overloaded",
        },
        activity: [
          {
            timestamp: "2026-01-01T00:00:05.000Z",
            kind: "error",
            text: "Provider returned 503",
            isError: true,
          },
        ],
      }),
    ]);
    const { tui } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      source,
      mockContext,
      vi.fn(),
    );

    const outputView = overlay.render(100).join("\n");
    expect(outputView).toContain("[1:Output]");
    expect(outputView).toContain("Partial failure output");
    expect(outputView).toContain("CHILD_EXECUTION_FAILED");
    expect(outputView).toContain("Model stopped unexpectedly");
    expect(outputView).toContain("Upstream 503 overloaded");

    // Tab switches to Activity
    overlay.handleInput("\t");
    const activityView = overlay.render(100).join("\n");
    expect(activityView).toContain("[2:Activity]");
    expect(activityView).toContain("Provider returned 503");
    expect(activityView).toContain("Upstream 503 overloaded");

    // 1 returns to Output, 2 switches to Activity
    overlay.handleInput("1");
    expect(overlay.render(100).join("\n")).toContain("[1:Output]");
    overlay.handleInput("2");
    expect(overlay.render(100).join("\n")).toContain("[2:Activity]");

    overlay.dispose();
  });

  it("anchors selection by selectedSessionId across status transitions and list reordering", () => {
    const first = makeItem({
      session_id: "00000000-0000-0001" as SessionId,
      agent: "first-agent",
      status: "running",
      output: "First output",
    });
    const second = makeItem({
      session_id: "00000000-0000-0002" as SessionId,
      agent: "second-agent",
      status: "running",
      output: "Second output",
    });
    const mock = createMockSource([first, second]);
    const { tui } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      mock.source,
      mockContext,
      vi.fn(),
    );

    // Select first-agent (initially index 0)
    expect(overlay.render(100).join("\n")).toContain("First output");

    // Transition first-agent to completed so it moves to the end of the sorted list
    mock.setItems([
      second,
      {
        ...first,
        status: "completed",
        canSteer: false,
        canAbort: false,
        output: "First final output",
      },
    ]);

    // Selection remains anchored to 00000000-0000-0001
    const afterTransition = overlay.render(100).join("\n");
    expect(afterTransition).toContain("First final output");
    expect(afterTransition).not.toContain("Second output");

    overlay.dispose();
  });

  it("applies smart follow (true for active, false at top for terminal) and supports manual scroll", () => {
    const manyLines = Array.from({ length: 30 }, (_, i) => `Row ${i + 1}`).join(
      "\n",
    );
    const activeItem = makeItem({
      session_id: "00000000-0000-0001" as SessionId,
      agent: "active-one",
      status: "running",
      output: manyLines,
    });
    const terminalItem = makeItem({
      session_id: "00000000-0000-0002" as SessionId,
      agent: "done-one",
      status: "completed",
      canSteer: false,
      canAbort: false,
      output: manyLines,
    });
    const { source } = createMockSource([activeItem, terminalItem]);
    const { tui } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      source,
      mockContext,
      vi.fn(),
      { detailPageSize: 6 },
    );

    // Active session starts with follow:on (tail visible)
    const activeRender = overlay.render(100).join("\n");
    expect(activeRender).toContain("follow:on");
    expect(activeRender).toContain("Row 30");
    expect(activeRender).not.toContain("Row 1\n");

    // Manual scroll up (Shift+K) disables follow
    overlay.handleInput("K");
    const scrolledUp = overlay.render(100).join("\n");
    expect(scrolledUp).toContain("follow:off");

    // g jumps to top
    overlay.handleInput("g");
    const atTop = overlay.render(100).join("\n");
    expect(atTop).toContain("Row 1");
    expect(atTop).not.toContain("Row 30");

    // Shift+G jumps to bottom and re-enables follow
    overlay.handleInput("G");
    const atBottom = overlay.render(100).join("\n");
    expect(atBottom).toContain("follow:on");
    expect(atBottom).toContain("Row 30");

    // f toggles follow off and back on
    overlay.handleInput("f");
    expect(overlay.render(100).join("\n")).toContain("follow:off");
    overlay.handleInput("f");
    expect(overlay.render(100).join("\n")).toContain("follow:on");

    // Moving down to terminal session sets follow:off at top
    overlay.handleInput("j");
    const terminalRender = overlay.render(100).join("\n");
    expect(terminalRender).toContain("follow:off");
    expect(terminalRender).toContain("Row 1");
    expect(terminalRender).not.toContain("Row 30");

    overlay.dispose();
  });

  it("handles inline steer compose and inline abort confirm/cancel pinned to pendingAbortSessionId", async () => {
    const first = makeItem({
      session_id: "00000000-0000-0001" as SessionId,
      agent: "worker-a",
      canSteer: true,
      canAbort: true,
    });
    const second = makeItem({
      session_id: "00000000-0000-0002" as SessionId,
      agent: "worker-b",
      canSteer: true,
      canAbort: true,
    });
    const mock = createMockSource([first, second]);
    const { tui } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      mock.source,
      mockContext,
      vi.fn(),
    );

    // Inline steer: open, type, backspace, cancel
    overlay.handleInput("s");
    overlay.handleInput("h");
    overlay.handleInput("i");
    expect(overlay.render(100).join("\n")).toContain("Steer worker-a");
    overlay.handleInput("\x1b");
    expect(mock.steerFleetSession).not.toHaveBeenCalled();

    // Inline steer: open, type, backspace, submit
    overlay.handleInput("s");
    for (const ch of "fixx") overlay.handleInput(ch);
    overlay.handleInput("\x7f"); // backspace
    for (const ch of " tests") overlay.handleInput(ch);
    overlay.handleInput("\r");
    await Promise.resolve();
    expect(mock.steerFleetSession).toHaveBeenCalledWith(
      "00000000-0000-0001",
      "fix tests",
      mockContext,
    );

    // Inline abort: x then n cancels
    overlay.handleInput("x");
    expect(overlay.render(100).join("\n")).toContain(
      "Abort worker-a (00000000-0000-0001)?",
    );
    overlay.handleInput("n");
    expect(mock.abortFleetSession).not.toHaveBeenCalled();

    // Inline abort pinned to pendingAbortSessionId even if list reorders before confirm
    overlay.handleInput("x");
    mock.setItems([second, first]);
    overlay.handleInput("y");
    await Promise.resolve();
    expect(mock.abortFleetSession).toHaveBeenCalledWith(
      "00000000-0000-0001",
      mockContext,
    );

    overlay.dispose();
  });

  it("strips ANSI/OSC, CSI cursor/DEC codes, and control chars from all rendered fields", () => {
    const { source } = createMockSource([
      makeItem({
        agent: "\x1b[31mevil-agent\x1b[0m",
        currentTool: "\x1b]0;title-inject\x07safe-tool\u0007",
        output:
          "\x1b[32mgreen-out\x1b[0m\x1b[2A\x1b[?25l\x1b]52;c;YmFk\x07\u0001clean",
        error: {
          code: "ERR\x1b[31m",
          message: "\x1b[1mbad\x1b[0m\u0008msg",
          providerMessage: "\x1b]8;;https://evil\x07link\x1b]8;;\x07",
        },
        activity: [
          {
            timestamp: "2026-01-01T00:00:02.000Z",
            kind: "tool_start",
            text: "\x1b[2A\x1b[?25lread src/app.ts",
          },
        ],
      }),
    ]);
    const { tui } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      source,
      mockContext,
      vi.fn(),
    );

    const rendered = overlay.render(100).join("\n");
    expect(rendered).not.toContain("\x1b[31m");
    expect(rendered).not.toContain("\x1b[32m");
    expect(rendered).not.toContain("\x1b[1m");
    expect(rendered).not.toContain("\x1b[2A");
    expect(rendered).not.toContain("\x1b[?25l");
    expect(rendered).not.toContain("\x1b]");
    expect(rendered).not.toContain("title-inject");
    expect(rendered).not.toContain("https://evil");
    expect(rendered).not.toContain("YmFk");
    expect(rendered).not.toMatch(
      /[\u0000-\u0008\u000b\u000c\u000e-\u001a\u001c-\u001f\u007f]/,
    );
    const plain = stripTerminalSequences(rendered);
    expect(plain).toContain("evil-agent");
    expect(plain).toContain("safe-tool");
    expect(plain).toContain("green-out");
    expect(plain).toContain("clean");
    expect(plain).toContain("badmsg");
    expect(plain).toContain("link");

    // Also verify Activity tab strips CSI cursor/DEC codes
    overlay.handleInput("2");
    const activityRendered = overlay.render(100).join("\n");
    expect(activityRendered).not.toContain("\x1b[2A");
    expect(activityRendered).not.toContain("\x1b[?25l");
    expect(stripTerminalSequences(activityRendered)).toContain(
      "read src/app.ts",
    );

    overlay.dispose();
  });

  it("handles Kitty CSI-u digits, bracketed paste, Kitty printable keys, and grapheme-safe emoji backspace", async () => {
    const mock = createMockSource([
      makeItem({
        session_id: "00000000-0000-0001" as SessionId,
        agent: "worker-a",
        canSteer: true,
        activity: [
          {
            timestamp: "2026-01-01T00:00:01.000Z",
            kind: "lifecycle",
            text: "Started",
          },
        ],
      }),
    ]);
    const { tui } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      mock.source,
      mockContext,
      vi.fn(),
    );

    // Kitty CSI-u "2" (\x1b[50u) switches to Activity tab, "1" (\x1b[49u) switches back to Output
    overlay.handleInput("\x1b[50u");
    expect(overlay.render(100).join("\n")).toContain("[2:Activity]");
    overlay.handleInput("\x1b[49u");
    expect(overlay.render(100).join("\n")).toContain("[1:Output]");

    // Inline steer: bracketed paste + Kitty CSI-u printable key + emoji + grapheme-safe backspace
    overlay.handleInput("s");
    overlay.handleInput("\x1b[200~fix bug \x1b[201~");
    overlay.handleInput("\x1b[97u"); // Kitty CSI-u 'a'
    overlay.handleInput("🚀");
    overlay.handleInput("\x7f"); // deletes full '🚀' without leaving lone surrogate
    overlay.handleInput("\r");
    await Promise.resolve();

    expect(mock.steerFleetSession).toHaveBeenCalledWith(
      "00000000-0000-0001",
      "fix bug a",
      mockContext,
    );
    const submittedPrompt = mock.steerFleetSession.mock.calls[0]?.[1] as string;
    expect(submittedPrompt).not.toMatch(/[\ud800-\udfff]/);

    overlay.dispose();
  });

  it("bounds overlay height to 85% of tui.terminal.rows and windows master list with 25 sessions", () => {
    const manyItems = Array.from({ length: 25 }, (_, index) =>
      makeItem({
        session_id:
          `00000000-0000-${String(index + 1).padStart(4, "0")}` as SessionId,
        agent: `agent-${String(index + 1).padStart(2, "0")}`,
        output: `Output for agent-${index + 1}`,
      }),
    );
    const { source } = createMockSource(manyItems);
    const tui = {
      requestRender: vi.fn(),
      terminal: { rows: 24, columns: 100 },
    } as unknown as TUI;
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      source,
      mockContext,
      vi.fn(),
      { initialSessionId: "00000000-0000-0020" },
    );

    const maxAllowed = Math.floor(24 * 0.85);
    const lines = overlay.render(100);
    expect(lines.length).toBeLessThanOrEqual(maxAllowed);
    const text = lines.join("\n");
    expect(text).toContain("agent-20");
    expect(text).toContain("Output for agent-20");
    expect(text).toContain("q close");

    // Also stays within budget when Steer compose bar is open
    overlay.handleInput("s");
    const steerLines = overlay.render(100);
    expect(steerLines.length).toBeLessThanOrEqual(maxAllowed);
    const steerText = steerLines.join("\n");
    expect(steerText).toContain("agent-20");
    expect(steerText).toContain("Steer agent-20");

    overlay.dispose();
  });

  it("debounces live updates, ticks only when active, and cleans up timers/subscriptions on dispose", () => {
    vi.useFakeTimers();
    const mock = createMockSource([makeItem({ status: "running" })]);
    const { tui, requestRender } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      mock.source,
      mockContext,
      vi.fn(),
      { debounceMs: 80, tickMs: 1000 },
    );

    expect(mock.listenerCount()).toBe(1);

    // Burst of push updates debounced into 1 render
    mock.emit();
    mock.emit();
    mock.emit();
    expect(requestRender).not.toHaveBeenCalled();
    vi.advanceTimersByTime(80);
    expect(requestRender).toHaveBeenCalledTimes(1);

    // Active-only tick schedules render after 1000ms + 80ms debounce
    vi.advanceTimersByTime(1080);
    expect(requestRender).toHaveBeenCalledTimes(2);

    // When all sessions become terminal, tick no longer triggers renders
    mock.setItems([
      makeItem({ status: "completed", canAbort: false, canSteer: false }),
    ]);
    vi.advanceTimersByTime(3000);
    expect(requestRender).toHaveBeenCalledTimes(2);

    // Dispose unsubscribes and stops all timers
    overlay.dispose();
    expect(mock.listenerCount()).toBe(0);
    mock.setItems([makeItem({ status: "running" })]);
    mock.emit();
    vi.advanceTimersByTime(3000);
    expect(requestRender).toHaveBeenCalledTimes(2);
  });

  it("handles mouse click selection and double-click zoom on master-list rows", () => {
    const first = makeItem({
      session_id: "00000000-0000-0001" as SessionId,
      agent: "alpha",
      output: "Alpha output",
    });
    const second = makeItem({
      session_id: "00000000-0000-0002" as SessionId,
      agent: "beta",
      output: "Beta output",
    });
    const { source } = createMockSource([first, second]);
    const { tui } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      source,
      mockContext,
      vi.fn(),
    );

    const lines = overlay.render(100);
    const betaRowY = lines.findIndex((line) => line.includes("beta"));
    expect(betaRowY).toBeGreaterThanOrEqual(0);

    // Left press on beta selects beta immediately
    const pressRes = overlay.handleMouse(
      makeMouseEvent({ type: "press", button: "left", x: 5, y: betaRowY }),
    );
    expect(pressRes).toEqual({ handled: true, render: true });
    expect(overlay.render(100).join("\n")).toContain("Beta output");

    // Single click does not zoom in wide mode
    const singleClickRes = overlay.handleMouse(
      makeMouseEvent({
        type: "click",
        button: "left",
        x: 5,
        y: betaRowY,
        clickCount: 1,
      }),
    );
    expect(singleClickRes).toEqual({ handled: true, render: false });
    expect(overlay.render(100).join("\n")).not.toContain("[zoom]");

    // Double-click zooms into detail view
    const dblClickRes = overlay.handleMouse(
      makeMouseEvent({
        type: "click",
        button: "left",
        x: 5,
        y: betaRowY,
        clickCount: 2,
      }),
    );
    expect(dblClickRes).toEqual({ handled: true, render: true });
    const zoomedText = overlay.render(100).join("\n");
    expect(zoomedText).toContain("[zoom]");
    expect(zoomedText).toContain("Beta output");

    // Mouse input is ignored while steer mode is active
    overlay.handleInput("s");
    expect(
      overlay.handleMouse(
        makeMouseEvent({
          type: "wheel",
          button: "none",
          x: 50,
          y: 8,
          wheelDelta: -1,
        }),
      ),
    ).toBeUndefined();

    overlay.dispose();
  });

  it("handles mouse wheel scrolling in detail pane and selection navigation in master list pane", () => {
    const manyLines = Array.from(
      { length: 30 },
      (_, i) => `Line ${i + 1}`,
    ).join("\n");
    const first = makeItem({
      session_id: "00000000-0000-0001" as SessionId,
      agent: "alpha",
      status: "running",
      output: manyLines,
    });
    const second = makeItem({
      session_id: "00000000-0000-0002" as SessionId,
      agent: "beta",
      status: "running",
      output: "Beta body",
    });
    const { source } = createMockSource([first, second]);
    const { tui } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      source,
      mockContext,
      vi.fn(),
      { detailPageSize: 6 },
    );

    const lines = overlay.render(100);
    const dividerX = lines[3].indexOf(" │ ") + 1;
    expect(dividerX).toBeGreaterThan(10);
    expect(lines.join("\n")).toContain("follow:on");
    expect(lines.join("\n")).toContain("Line 30");

    // Wheel up in detail pane scrolls up and turns follow off
    const upRes = overlay.handleMouse(
      makeMouseEvent({
        type: "wheel",
        button: "none",
        x: dividerX + 10,
        y: 8,
        wheelDelta: -2,
      }),
    );
    expect(upRes).toEqual({ handled: true, render: true });
    const afterUp = overlay.render(100).join("\n");
    expect(afterUp).toContain("follow:off");
    expect(afterUp).not.toContain("Line 30");

    // Wheel down in detail pane back to bottom re-enables follow
    const downRes = overlay.handleMouse(
      makeMouseEvent({
        type: "wheel",
        button: "none",
        x: dividerX + 10,
        y: 8,
        wheelDelta: 4,
      }),
    );
    expect(downRes).toEqual({ handled: true, render: true });
    const afterDown = overlay.render(100).join("\n");
    expect(afterDown).toContain("follow:on");
    expect(afterDown).toContain("Line 30");

    // Wheel down in master list pane selects beta
    const listDownRes = overlay.handleMouse(
      makeMouseEvent({
        type: "wheel",
        button: "none",
        x: 5,
        y: 4,
        wheelDelta: 1,
      }),
    );
    expect(listDownRes).toEqual({ handled: true, render: true });
    expect(overlay.render(100).join("\n")).toContain("Beta body");

    // Wheel up in master list pane returns to alpha
    const listUpRes = overlay.handleMouse(
      makeMouseEvent({
        type: "wheel",
        button: "none",
        x: 5,
        y: 4,
        wheelDelta: -1,
      }),
    );
    expect(listUpRes).toEqual({ handled: true, render: true });
    expect(overlay.render(100).join("\n")).toContain("Line 30");

    overlay.dispose();
  });

  it("switches Output and Activity tabs when clicking tab headers", () => {
    const { source } = createMockSource([
      makeItem({
        output: "Output tab content",
        activity: [
          {
            timestamp: "2026-01-01T00:00:05.000Z",
            kind: "tool_start",
            text: "Activity tab content",
          },
        ],
      }),
    ]);
    const { tui } = createMockTui();
    const overlay = new FleetOverlayComponent(
      tui,
      mockTheme,
      source,
      mockContext,
      vi.fn(),
    );

    const lines = overlay.render(100);
    const tabsY = lines.findIndex((line) => line.includes("[1:Output]"));
    expect(tabsY).toBeGreaterThanOrEqual(0);
    const activityX = lines[tabsY].indexOf("2:Activity");
    const outputX = lines[tabsY].indexOf("1:Output");
    expect(activityX).toBeGreaterThan(0);
    expect(outputX).toBeGreaterThan(0);

    // Click Activity tab
    const toActivity = overlay.handleMouse(
      makeMouseEvent({ type: "press", button: "left", x: activityX, y: tabsY }),
    );
    expect(toActivity).toEqual({ handled: true, render: true });
    const activityText = overlay.render(100).join("\n");
    expect(activityText).toContain("[2:Activity]");
    expect(activityText).toContain("Activity tab content");

    // Click Output tab
    const toOutput = overlay.handleMouse(
      makeMouseEvent({ type: "press", button: "left", x: outputX, y: tabsY }),
    );
    expect(toOutput).toEqual({ handled: true, render: true });
    const outputText = overlay.render(100).join("\n");
    expect(outputText).toContain("[1:Output]");
    expect(outputText).toContain("Output tab content");

    overlay.dispose();
  });
});

describe("FleetPickerComponent", () => {
  it("navigates with arrows/jk, opens selected session on Enter, aborts with x, and closes on Esc", async () => {
    const first = makeItem({
      session_id: "00000000-0000-0001" as SessionId,
      agent: "alpha",
      status: "running",
      currentTool: "bash",
    });
    const second = makeItem({
      session_id: "00000000-0000-0002" as SessionId,
      agent: "beta",
      status: "queued",
      queuePosition: 1,
      currentTool: undefined,
    });
    const mock = createMockSource([first, second]);
    const { tui } = createMockTui();
    const done = vi.fn<(res: FleetPickerResult) => void>();

    const picker = new FleetPickerComponent(
      tui,
      mockTheme,
      mock.source,
      mockContext,
      done,
    );

    const rendered = picker.render(90).join("\n");
    expect(rendered).toContain("alpha");
    expect(rendered).toContain("beta");
    expect(rendered).toContain("bash");
    expect(rendered).toContain("queue #1");

    // Move down to beta and press Enter
    picker.handleInput("\x1b[B"); // down arrow
    picker.handleInput("\r");
    expect(done).toHaveBeenCalledWith({
      action: "open",
      sessionId: "00000000-0000-0002",
    });
    expect(mock.listenerCount()).toBe(0);

    // Second picker instance: abort with x -> confirm with Enter, then Esc closes
    const done2 = vi.fn<(res: FleetPickerResult) => void>();
    const picker2 = new FleetPickerComponent(
      tui,
      mockTheme,
      mock.source,
      mockContext,
      done2,
    );
    picker2.handleInput("x");
    expect(picker2.render(90).join("\n")).toContain(
      "Abort alpha (00000000-0000-0001)?",
    );
    picker2.handleInput("\r");
    await Promise.resolve();
    expect(mock.abortFleetSession).toHaveBeenCalledWith(
      "00000000-0000-0001",
      mockContext,
    );

    picker2.handleInput("\x1b");
    expect(done2).toHaveBeenCalledWith({ action: "close" });
    expect(mock.listenerCount()).toBe(0);
  });

  it("honors configured tui.select.up and tui.select.down keybindings in overlay and picker", () => {
    const previousKeybindings = getKeybindings();
    setKeybindings(
      new KeybindingsManager(TUI_KEYBINDINGS, {
        "tui.select.up": ["up", "ctrl+p"],
        "tui.select.down": ["down", "ctrl+n"],
      }),
    );
    try {
      const first = makeItem({
        session_id: "00000000-0000-0001" as SessionId,
        agent: "alpha",
        output: "Alpha output",
      });
      const second = makeItem({
        session_id: "00000000-0000-0002" as SessionId,
        agent: "beta",
        output: "Beta output",
      });
      const mock = createMockSource([first, second]);
      const { tui } = createMockTui();

      // Overlay navigation via ctrl+n / ctrl+p
      const overlay = new FleetOverlayComponent(
        tui,
        mockTheme,
        mock.source,
        mockContext,
        vi.fn(),
      );
      expect(overlay.render(100).join("\n")).toContain("Alpha output");
      overlay.handleInput("\x0e"); // ctrl+n -> tui.select.down
      expect(overlay.render(100).join("\n")).toContain("Beta output");
      overlay.handleInput("\x10"); // ctrl+p -> tui.select.up
      expect(overlay.render(100).join("\n")).toContain("Alpha output");
      overlay.dispose();

      // Picker navigation via ctrl+n / ctrl+p
      const done = vi.fn<(res: FleetPickerResult) => void>();
      const picker = new FleetPickerComponent(
        tui,
        mockTheme,
        mock.source,
        mockContext,
        done,
      );
      picker.handleInput("\x0e"); // ctrl+n -> beta
      picker.handleInput("\x10"); // ctrl+p -> alpha
      picker.handleInput("\x0e"); // ctrl+n -> beta
      picker.handleInput("\r");
      expect(done).toHaveBeenCalledWith({
        action: "open",
        sessionId: "00000000-0000-0002",
      });
    } finally {
      setKeybindings(previousKeybindings);
    }
  });

  it("supports mouse wheel navigation and mouse click selection/open", () => {
    const first = makeItem({
      session_id: "00000000-0000-0001" as SessionId,
      agent: "alpha",
    });
    const second = makeItem({
      session_id: "00000000-0000-0002" as SessionId,
      agent: "beta",
    });
    const third = makeItem({
      session_id: "00000000-0000-0003" as SessionId,
      agent: "gamma",
    });
    const mock = createMockSource([first, second, third]);
    const { tui } = createMockTui();
    const done = vi.fn<(res: FleetPickerResult) => void>();

    const picker = new FleetPickerComponent(
      tui,
      mockTheme,
      mock.source,
      mockContext,
      done,
    );

    const initialLines = picker.render(90);
    expect(initialLines.find((l) => l.includes("alpha"))).toContain("▸");

    // Wheel down moves selection to beta
    expect(
      picker.handleMouse(
        makeMouseEvent({
          type: "wheel",
          button: "none",
          x: 10,
          y: 2,
          wheelDelta: 1,
        }),
      ),
    ).toEqual({ handled: true, render: true });
    const afterWheelDown = picker.render(90);
    expect(afterWheelDown.find((l) => l.includes("beta"))).toContain("▸");

    // Wheel up moves selection back to alpha
    expect(
      picker.handleMouse(
        makeMouseEvent({
          type: "wheel",
          button: "none",
          x: 10,
          y: 2,
          wheelDelta: -1,
        }),
      ),
    ).toEqual({ handled: true, render: true });
    const afterWheelUp = picker.render(90);
    expect(afterWheelUp.find((l) => l.includes("alpha"))).toContain("▸");

    // Press on gamma selects gamma
    const gammaY = afterWheelUp.findIndex((line) => line.includes("gamma"));
    expect(gammaY).toBeGreaterThanOrEqual(0);
    expect(
      picker.handleMouse(
        makeMouseEvent({ type: "press", button: "left", x: 8, y: gammaY }),
      ),
    ).toEqual({ handled: true, render: true });
    expect(picker.render(90).find((l) => l.includes("gamma"))).toContain("▸");
    expect(done).not.toHaveBeenCalled();

    // Click on gamma opens Fleet View on gamma
    expect(
      picker.handleMouse(
        makeMouseEvent({ type: "click", button: "left", x: 8, y: gammaY }),
      ),
    ).toEqual({ handled: true, render: false });
    expect(done).toHaveBeenCalledWith({
      action: "open",
      sessionId: "00000000-0000-0003",
    });
  });
});

describe("formatFleetPlainSummary", () => {
  it("formats empty, list, and targeted session summaries", () => {
    expect(formatFleetPlainSummary([])).toBe("No subagent sessions.");

    const item = makeItem({
      session_id: "00000000-0000-0001" as SessionId,
      agent: "developer",
      output: "All green",
    });
    const listSummary = formatFleetPlainSummary([item]);
    expect(listSummary).toContain("Subagents: 1 active, 0 finished (1 total)");
    expect(listSummary).toContain("developer (00000000-0000-0001)");

    const targetSummary = formatFleetPlainSummary([item], "00000000-0000-0001");
    expect(targetSummary).toContain("Output: All green");

    expect(formatFleetPlainSummary([item], "00000000-0000-9999")).toContain(
      "not found",
    );
  });
});
