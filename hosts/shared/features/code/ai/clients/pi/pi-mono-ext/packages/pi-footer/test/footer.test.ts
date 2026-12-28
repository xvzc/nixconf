import { describe, expect, it, vi } from "vitest";
import {
  createEventBus,
  type ContextUsage,
  type ExtensionAPI,
  type ExtensionContext,
  type ReadonlyFooterDataProvider,
  type ThemeColor,
} from "@earendil-works/pi-coding-agent";
import {
  stripTerminalSequences,
  visibleWidth,
  type TuiMouseEvent,
} from "@earendil-works/pi-tui";
import piFooterExtension, {
  formatDisplayCwd,
  renderContextBar,
  renderFooterLine,
  renderFooterLineWithLayout,
  type FooterTheme,
  type FooterThemeBg,
} from "../src/index.ts";

const taggedTheme: FooterTheme = {
  fg(color: ThemeColor, text: string): string {
    return `<${color}>${text}</${color}>`;
  },
  bg(color: FooterThemeBg, text: string): string {
    return `<bg:${color}>${text}</bg:${color}>`;
  },
};

const ANSI_CODES: Partial<Record<ThemeColor, string>> = {
  dim: "\x1b[2m",
  accent: "\x1b[36m",
  success: "\x1b[32m",
  warning: "\x1b[33m",
  error: "\x1b[31m",
};

const ANSI_BG_CODES: Partial<Record<FooterThemeBg, string>> = {
  selectedBg: "\x1b[48;5;238m",
};

const ansiTheme: FooterTheme = {
  fg(color: ThemeColor, text: string): string {
    const code = ANSI_CODES[color] ?? "";
    return `${code}${text}\x1b[39m`;
  },
  bg(color: FooterThemeBg, text: string): string {
    const code = ANSI_BG_CODES[color] ?? "";
    return `${code}${text}\x1b[49m`;
  },
};

describe("renderContextBar", () => {
  it("renders all empty dim cells at 0%", () => {
    const usage: ContextUsage = {
      tokens: 0,
      contextWindow: 100_000,
      percent: 0,
    };
    expect(renderContextBar(usage, taggedTheme)).toBe("<dim>────────</dim>");
  });

  it("renders 1 green filled cell and 7 dim empty cells at 7%", () => {
    const usage: ContextUsage = {
      tokens: 7_000,
      contextWindow: 100_000,
      percent: 7,
    };
    expect(renderContextBar(usage, taggedTheme)).toBe(
      "<success>━</success><dim>───────</dim>",
    );
  });

  it("renders green (success) at 49.9%", () => {
    const usage: ContextUsage = {
      tokens: 49_900,
      contextWindow: 100_000,
      percent: 49.9,
    };
    expect(renderContextBar(usage, taggedTheme)).toBe(
      "<success>━━━━</success><dim>────</dim>",
    );
  });

  it("renders orange (warning) at 50%", () => {
    const usage: ContextUsage = {
      tokens: 50_000,
      contextWindow: 100_000,
      percent: 50,
    };
    expect(renderContextBar(usage, taggedTheme)).toBe(
      "<warning>━━━━</warning><dim>────</dim>",
    );
  });

  it("renders orange (warning) at 79.9%", () => {
    const usage: ContextUsage = {
      tokens: 79_900,
      contextWindow: 100_000,
      percent: 79.9,
    };
    expect(renderContextBar(usage, taggedTheme)).toBe(
      "<warning>━━━━━━</warning><dim>──</dim>",
    );
  });

  it("renders red (error) at 80%", () => {
    const usage: ContextUsage = {
      tokens: 80_000,
      contextWindow: 100_000,
      percent: 80,
    };
    expect(renderContextBar(usage, taggedTheme)).toBe(
      "<error>━━━━━━</error><dim>──</dim>",
    );
  });

  it("renders 8 red filled cells at 100%", () => {
    const usage: ContextUsage = {
      tokens: 100_000,
      contextWindow: 100_000,
      percent: 100,
    };
    expect(renderContextBar(usage, taggedTheme)).toBe(
      "<error>━━━━━━━━</error>",
    );
  });

  it("treats null/undefined/unknown usage as 0%", () => {
    expect(renderContextBar(undefined, taggedTheme)).toBe(
      "<dim>────────</dim>",
    );
    expect(
      renderContextBar(
        { tokens: null, contextWindow: 100_000, percent: null },
        taggedTheme,
      ),
    ).toBe("<dim>────────</dim>");
  });

  it("falls back to tokens / contextWindow when percent is null", () => {
    expect(
      renderContextBar(
        { tokens: 80_000, contextWindow: 100_000, percent: null },
        taggedTheme,
      ),
    ).toBe("<error>━━━━━━</error><dim>──</dim>");
  });
});

describe("formatDisplayCwd", () => {
  it("shortens home directory prefix to ~", () => {
    expect(formatDisplayCwd("/Users/kazusa", "/Users/kazusa")).toBe("~");
    expect(formatDisplayCwd("/Users/kazusa/nixconf", "/Users/kazusa")).toBe(
      "~/nixconf",
    );
  });

  it("leaves paths outside home directory unchanged", () => {
    expect(formatDisplayCwd("/Users/kazusa-other/repo", "/Users/kazusa")).toBe(
      "/Users/kazusa-other/repo",
    );
    expect(formatDisplayCwd("/tmp/project", "/Users/kazusa")).toBe(
      "/tmp/project",
    );
  });
});

describe("renderFooterLine", () => {
  it("renders cwd, branch, sorted sanitized statuses, bar without percentage, and model", () => {
    const statuses = new Map<string, string>([
      ["z-task", "2 running\nnow"],
      ["a-sync", "  ok\t"],
      ["empty", "   \n  "],
    ]);

    const line = renderFooterLine({
      sessionLabel: "nixconf-01a2b8a",
      cwd: "/Users/kazusa/nixconf",
      homeDir: "/Users/kazusa",
      gitBranch: "main",
      extensionStatuses: statuses,
      contextUsage: { tokens: 42_000, contextWindow: 100_000, percent: 42 },
      model: { id: "claude-sonnet-4", reasoning: true },
      thinkingLevel: "high",
      theme: ansiTheme,
      width: 110,
    });

    const plain = stripTerminalSequences(line);
    expect(visibleWidth(line)).toBe(110);
    expect(plain).not.toContain("%");
    expect(plain).not.toContain("42");
    expect(
      plain.startsWith(
        "nixconf-01a2b8a · ~/nixconf (main) · ok · 2 running now",
      ),
    ).toBe(true);
    expect(plain.endsWith("━━━───── · claude-sonnet-4 (high)")).toBe(true);
  });

  it("omits thinking level when off or model is non-reasoning", () => {
    const offLine = stripTerminalSequences(
      renderFooterLine({
        cwd: "/Users/kazusa/nixconf",
        homeDir: "/Users/kazusa",
        contextUsage: { tokens: 10_000, contextWindow: 100_000, percent: 10 },
        model: { id: "claude-sonnet-4", reasoning: true },
        thinkingLevel: "off",
        theme: ansiTheme,
        width: 80,
      }),
    );
    expect(offLine.endsWith("━─────── · claude-sonnet-4")).toBe(true);

    const nonReasoningLine = stripTerminalSequences(
      renderFooterLine({
        cwd: "/Users/kazusa/nixconf",
        homeDir: "/Users/kazusa",
        contextUsage: { tokens: 10_000, contextWindow: 100_000, percent: 10 },
        model: { id: "gpt-4o", reasoning: false },
        thinkingLevel: "high",
        theme: ansiTheme,
        width: 80,
      }),
    );
    expect(nonReasoningLine.endsWith("━─────── · gpt-4o")).toBe(true);
  });

  it("falls back to no-model when model is undefined", () => {
    const plain = stripTerminalSequences(
      renderFooterLine({
        cwd: "/tmp/work",
        homeDir: "/Users/kazusa",
        theme: ansiTheme,
        width: 60,
      }),
    );
    expect(plain.endsWith("──────── · no-model")).toBe(true);
  });

  it("never overflows narrow terminal widths", () => {
    const widths = [0, 1, 5, 10, 15, 20, 25, 30, 35, 40, 50, 80];
    for (const width of widths) {
      const line = renderFooterLine({
        cwd: "/Users/kazusa/very/deep/nested/project/directory/name",
        homeDir: "/Users/kazusa",
        gitBranch: "feature/long-branch-name",
        bgRunningCount: 2,
        extensionStatuses: new Map([["bg", "3 tasks running"]]),
        contextUsage: { tokens: 85_000, contextWindow: 100_000, percent: 85 },
        model: { id: "claude-opus-4-6", reasoning: true },
        thinkingLevel: "high",
        theme: ansiTheme,
        width,
      });

      expect(visibleWidth(line)).toBeLessThanOrEqual(width);
      expect(stripTerminalSequences(line)).not.toContain("%");
    }
  });

  it("omits bg badge and returns null range when bgRunningCount is 0", () => {
    const result = renderFooterLineWithLayout({
      sessionLabel: "nixconf-01a2b8a",
      cwd: "/Users/kazusa/nixconf",
      homeDir: "/Users/kazusa",
      gitBranch: "main",
      bgRunningCount: 0,
      theme: ansiTheme,
      width: 100,
    });

    const plain = stripTerminalSequences(result.line);
    expect(plain).not.toContain(" bg");
    expect(result.bgBadgeRange).toBeNull();
  });

  it("renders bg badge after git branch and before extension statuses with accurate hit range", () => {
    const result = renderFooterLineWithLayout({
      sessionLabel: "nixconf-01a2b8a",
      cwd: "/Users/kazusa/nixconf",
      homeDir: "/Users/kazusa",
      gitBranch: "main",
      bgRunningCount: 2,
      extensionStatuses: new Map([["tasks", "1 active"]]),
      theme: ansiTheme,
      width: 110,
    });

    const plain = stripTerminalSequences(result.line);
    expect(
      plain.startsWith("nixconf-01a2b8a · ~/nixconf (main) · 2 bg · 1 active"),
    ).toBe(true);
    expect(result.bgBadgeRange).not.toBeNull();
    expect(
      plain.slice(result.bgBadgeRange!.start, result.bgBadgeRange!.end),
    ).toBe("2 bg");
  });

  it("applies hover background highlight without changing badge width", () => {
    const baseOpts = {
      sessionLabel: "nixconf-01a2b8a",
      cwd: "/Users/kazusa/nixconf",
      homeDir: "/Users/kazusa",
      gitBranch: "main",
      bgRunningCount: 2,
      theme: taggedTheme,
      width: 100,
    };

    const normal = renderFooterLineWithLayout({
      ...baseOpts,
      width: 200,
      bgHovered: false,
    });
    const hovered = renderFooterLineWithLayout({
      ...baseOpts,
      width: 200,
      bgHovered: true,
    });

    expect(normal.line).toContain("<accent>2 bg</accent>");
    expect(normal.line).not.toContain("<bg:selectedBg>");
    expect(hovered.line).toContain(
      "<bg:selectedBg><accent>2 bg</accent></bg:selectedBg>",
    );
    expect(hovered.bgBadgeRange).toEqual(normal.bgBadgeRange);

    const normalAnsi = renderFooterLineWithLayout({
      ...baseOpts,
      theme: ansiTheme,
      bgHovered: false,
    });
    const hoveredAnsi = renderFooterLineWithLayout({
      ...baseOpts,
      theme: ansiTheme,
      bgHovered: true,
    });
    expect(visibleWidth(hoveredAnsi.line)).toBe(visibleWidth(normalAnsi.line));
    expect(stripTerminalSequences(hoveredAnsi.line)).toBe(
      stripTerminalSequences(normalAnsi.line),
    );
  });

  it("returns null bgBadgeRange when narrow width truncates the badge away", () => {
    const result = renderFooterLineWithLayout({
      sessionLabel: "nixconf-01a2b8a",
      cwd: "/Users/kazusa/nixconf",
      homeDir: "/Users/kazusa",
      gitBranch: "main",
      bgRunningCount: 2,
      model: { id: "claude-sonnet-4", reasoning: true },
      thinkingLevel: "high",
      theme: ansiTheme,
      width: 50,
    });

    expect(result.bgBadgeRange).toBeNull();
  });
});

function createMouseEvent(overrides: Partial<TuiMouseEvent>): TuiMouseEvent {
  return {
    type: "move",
    button: "none",
    x: 0,
    y: 0,
    screenX: 0,
    screenY: 0,
    width: 100,
    height: 1,
    shift: false,
    alt: false,
    ctrl: false,
    ...overrides,
  };
}

describe("piFooterExtension lifecycle", () => {
  function createHarness() {
    const handlers = new Map<string, (...args: any[]) => any>();
    const commands = new Map<string, { handler: (...args: any[]) => any }>();
    const events = createEventBus();
    const emitSpy = vi.spyOn(events, "emit");

    const pi = {
      events,
      on: vi.fn((event: string, handler: (...args: any[]) => any) => {
        handlers.set(event, handler);
      }),
      registerCommand: vi.fn((name: string, options: any) => {
        commands.set(name, options);
      }),
      getThinkingLevel: vi.fn(() => "medium"),
    } as unknown as ExtensionAPI;

    piFooterExtension(pi);

    return { pi, events, emitSpy, handlers, commands };
  }

  function createContext(hasUI: boolean) {
    const setFooter = vi.fn();
    const ctx = {
      hasUI,
      cwd: "/Users/kazusa/nixconf",
      model: { id: "claude-sonnet-4", reasoning: true },
      sessionManager: {
        getSessionName: vi.fn(() => "nixconf-01a2b8a"),
        getSessionId: vi.fn(() => "01a2b8a999999"),
      },
      getContextUsage: vi.fn(() => ({
        tokens: 25_000,
        contextWindow: 100_000,
        percent: 25,
      })),
      ui: {
        setFooter,
      },
    } as unknown as ExtensionContext;

    return { ctx, setFooter };
  }

  it("installs footer on session_start when hasUI is true and skips when false", () => {
    const { handlers } = createHarness();
    const onSessionStart = handlers.get("session_start");
    expect(onSessionStart).toBeDefined();

    const headless = createContext(false);
    onSessionStart!({}, headless.ctx);
    expect(headless.setFooter).not.toHaveBeenCalled();

    const interactive = createContext(true);
    onSessionStart!({}, interactive.ctx);
    expect(interactive.setFooter).toHaveBeenCalledTimes(1);
    expect(typeof interactive.setFooter.mock.calls[0]?.[0]).toBe("function");
  });

  it("toggles footer off and back on via /footer command", async () => {
    const { handlers, commands } = createHarness();
    const onSessionStart = handlers.get("session_start")!;
    const footerCmd = commands.get("footer")!;
    expect(footerCmd).toBeDefined();

    const { ctx, setFooter } = createContext(true);
    onSessionStart({}, ctx);
    expect(setFooter).toHaveBeenCalledTimes(1);

    await footerCmd.handler("", ctx);
    expect(setFooter).toHaveBeenCalledTimes(2);
    expect(setFooter).toHaveBeenLastCalledWith(undefined);

    await footerCmd.handler("", ctx);
    expect(setFooter).toHaveBeenCalledTimes(3);
    expect(typeof setFooter.mock.calls[2]?.[0]).toBe("function");
  });

  it("subscribes to onBranchChange, triggers render, and unsubscribes on dispose", () => {
    const { handlers } = createHarness();
    const onSessionStart = handlers.get("session_start")!;
    const { ctx, setFooter } = createContext(true);

    onSessionStart({}, ctx);
    const factory = setFooter.mock.calls[0]![0];

    const unsubscribe = vi.fn();
    let branchListener: (() => void) | undefined;
    const footerData: ReadonlyFooterDataProvider = {
      getGitBranch: () => "main",
      getExtensionStatuses: () => new Map([["tasks", "1 active"]]),
      getAvailableProviderCount: () => 1,
      onBranchChange: (cb) => {
        branchListener = cb;
        return unsubscribe;
      },
    };
    const tui = { requestRender: vi.fn() };

    const component = factory(tui, ansiTheme, footerData);
    const lines = component.render(100);
    expect(lines).toHaveLength(1);
    expect(visibleWidth(lines[0]!)).toBe(100);
    expect(stripTerminalSequences(lines[0]!)).toContain(
      "nixconf-01a2b8a · ~/nixconf (main) · 1 active",
    );
    expect(stripTerminalSequences(lines[0]!)).toContain(
      "claude-sonnet-4 (medium)",
    );

    branchListener?.();
    expect(tui.requestRender).toHaveBeenCalledTimes(1);

    component.dispose?.();
    expect(unsubscribe).toHaveBeenCalledTimes(1);
  });

  it("queries and tracks pi-bg-tasks:state events and cleans up on dispose", () => {
    const { handlers, events, emitSpy } = createHarness();
    const onSessionStart = handlers.get("session_start")!;
    const { ctx, setFooter } = createContext(true);

    onSessionStart({}, ctx);
    const factory = setFooter.mock.calls[0]![0];

    const footerData: ReadonlyFooterDataProvider = {
      getGitBranch: () => "main",
      getExtensionStatuses: () => new Map(),
      getAvailableProviderCount: () => 1,
      onBranchChange: () => () => {},
    };
    const tui = { requestRender: vi.fn() };

    const component = factory(tui, ansiTheme, footerData);
    expect(emitSpy).toHaveBeenCalledWith("pi-bg-tasks:query", undefined);

    events.emit("pi-bg-tasks:state", { runningCount: 2 });
    expect(tui.requestRender).toHaveBeenCalledTimes(1);

    // Same count does not re-render
    events.emit("pi-bg-tasks:state", { runningCount: 2 });
    expect(tui.requestRender).toHaveBeenCalledTimes(1);

    const rendered = stripTerminalSequences(component.render(100)[0]!);
    expect(rendered).toContain("nixconf-01a2b8a · ~/nixconf (main) · 2 bg");

    component.dispose?.();
    events.emit("pi-bg-tasks:state", { runningCount: 3 });
    expect(tui.requestRender).toHaveBeenCalledTimes(1);
  });

  it("handles mouse hover, press, and click on the bg badge", () => {
    const { handlers, events } = createHarness();
    const onSessionStart = handlers.get("session_start")!;
    const { ctx, setFooter } = createContext(true);

    onSessionStart({}, ctx);
    const factory = setFooter.mock.calls[0]![0];

    const footerData: ReadonlyFooterDataProvider = {
      getGitBranch: () => "main",
      getExtensionStatuses: () => new Map(),
      getAvailableProviderCount: () => 1,
      onBranchChange: () => () => {},
    };
    const tui = { requestRender: vi.fn() };

    const openSpy = vi.fn();
    events.on("pi-bg-tasks:open", openSpy);

    const component = factory(tui, ansiTheme, footerData);
    events.emit("pi-bg-tasks:state", { runningCount: 2 });

    const rendered = stripTerminalSequences(component.render(100)[0]!);
    const badgeStart = rendered.indexOf("2 bg");
    expect(badgeStart).toBeGreaterThan(0);

    // Move outside badge when not hovered -> undefined
    expect(
      component.handleMouse?.(createMouseEvent({ type: "move", x: 0, y: 0 })),
    ).toBeUndefined();

    // Move inside badge -> hover on, request render
    expect(
      component.handleMouse?.(
        createMouseEvent({ type: "move", x: badgeStart, y: 0 }),
      ),
    ).toEqual({ handled: true, render: true });

    // Move within badge again -> unchanged, undefined
    expect(
      component.handleMouse?.(
        createMouseEvent({ type: "move", x: badgeStart + 1, y: 0 }),
      ),
    ).toBeUndefined();

    // Re-render while hovered includes selectedBg ANSI code
    expect(component.render(100)[0]).toContain("\x1b[48;5;238m");

    // Left press inside badge suppresses terminal selection
    expect(
      component.handleMouse?.(
        createMouseEvent({
          type: "press",
          button: "left",
          x: badgeStart,
          y: 0,
        }),
      ),
    ).toEqual({ handled: true, render: false });
    expect(openSpy).not.toHaveBeenCalled();

    // Left click inside badge emits pi-bg-tasks:open
    expect(
      component.handleMouse?.(
        createMouseEvent({
          type: "click",
          button: "left",
          x: badgeStart,
          y: 0,
        }),
      ),
    ).toEqual({ handled: true, render: false });
    expect(openSpy).toHaveBeenCalledTimes(1);

    // Right click inside badge does not emit
    expect(
      component.handleMouse?.(
        createMouseEvent({
          type: "click",
          button: "right",
          x: badgeStart,
          y: 0,
        }),
      ),
    ).toBeUndefined();
    expect(openSpy).toHaveBeenCalledTimes(1);

    // Left click outside badge or wrong row does not emit
    expect(
      component.handleMouse?.(
        createMouseEvent({ type: "click", button: "left", x: 0, y: 0 }),
      ),
    ).toBeUndefined();
    expect(
      component.handleMouse?.(
        createMouseEvent({
          type: "click",
          button: "left",
          x: badgeStart,
          y: 1,
        }),
      ),
    ).toBeUndefined();
    expect(openSpy).toHaveBeenCalledTimes(1);

    // Move outside badge -> hover off, request render
    expect(
      component.handleMouse?.(
        createMouseEvent({ type: "move", x: badgeStart + 10, y: 0 }),
      ),
    ).toEqual({ handled: true, render: true });

    // Dropping running count to 0 resets hover state
    component.handleMouse?.(
      createMouseEvent({ type: "move", x: badgeStart, y: 0 }),
    );
    events.emit("pi-bg-tasks:state", { runningCount: 0 });
    component.render(100);
    expect(
      component.handleMouse?.(
        createMouseEvent({
          type: "click",
          button: "left",
          x: badgeStart,
          y: 0,
        }),
      ),
    ).toBeUndefined();
    expect(openSpy).toHaveBeenCalledTimes(1);

    component.dispose?.();
  });
});
