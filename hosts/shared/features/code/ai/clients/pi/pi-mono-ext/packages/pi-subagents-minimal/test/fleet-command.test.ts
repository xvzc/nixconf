import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type {
  ExtensionAPI,
  ExtensionContext,
  Theme,
  ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import {
  getKeybindings,
  KeybindingsManager,
  setKeybindings,
  TUI_KEYBINDINGS,
  type TUI,
} from "@earendil-works/pi-tui";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_CONFIG } from "../src/config.js";
import extension, { TOOL_NAMES } from "../src/index.js";
import {
  FleetOverlayComponent,
  FleetPickerComponent,
  type FleetPickerResult,
} from "../src/runtime/fleet-view.js";
import {
  type FleetInspectorSource,
  type FleetSessionItem,
  SessionManager,
} from "../src/runtime/session-manager.js";
import type { SessionId, SessionService } from "../src/types.js";

const tempRoots: string[] = [];

afterEach(() => {
  while (tempRoots.length > 0) {
    rmSync(tempRoots.pop() as string, { recursive: true, force: true });
  }
});

function isolatedConfigOptions(): { agentDir: string; cwd: string } {
  const root = mkdtempSync(join(tmpdir(), "pi-subagents-minimal-fleet-cmd-"));
  tempRoots.push(root);
  return { agentDir: join(root, "agent"), cwd: join(root, "work") };
}

function makeItem(overrides: Partial<FleetSessionItem> = {}): FleetSessionItem {
  return {
    session_id: "00000000-0000-0001" as SessionId,
    agent: "developer",
    status: "running",
    phase: "working · turn 1",
    model: "acme/model",
    thinking: "medium",
    createdAt: "2026-01-01T00:00:00.000Z",
    startedAt: "2026-01-01T00:00:01.000Z",
    elapsedMs: 4_000,
    turns: 1,
    toolUses: 1,
    canSteer: true,
    canAbort: true,
    canResume: false,
    restoredFromDisk: false,
    output: "Working on it",
    activity: [],
    ...overrides,
  };
}

interface MockFleetService extends SessionService, FleetInspectorSource {}

function createMockHarness(initialItems: FleetSessionItem[]) {
  let items = [...initialItems];
  const tools: ToolDefinition[] = [];
  const commands = new Map<
    string,
    {
      description: string;
      handler: (args: string, ctx: ExtensionContext) => Promise<void>;
    }
  >();
  const eventHandlers = new Map<
    string,
    Array<(event: unknown, ctx: ExtensionContext) => unknown>
  >();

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
    completed_at: "2026-01-01T00:00:05.000Z",
  }));
  const shutdown = vi.fn(async () => undefined);

  const sessions: MockFleetService = {
    call: vi.fn(async () => ({})),
    output: vi.fn(async () => ({})),
    shutdown,
    listFleetSessions: () => [...items],
    getFleetSession: (id) => items.find((item) => item.session_id === id),
    subscribeFleet: () => () => undefined,
    steerFleetSession,
    abortFleetSession,
  };

  const pi = {
    registerTool: (tool: ToolDefinition) => {
      tools.push(tool);
    },
    registerCommand: (
      name: string,
      opts: {
        description: string;
        handler: (args: string, ctx: ExtensionContext) => Promise<void>;
      },
    ) => {
      commands.set(name, opts);
    },
    on: (
      name: string,
      handler: (event: unknown, ctx: ExtensionContext) => unknown,
    ) => {
      const list = eventHandlers.get(name) ?? [];
      list.push(handler);
      eventHandlers.set(name, list);
    },
  } as unknown as ExtensionAPI;

  return {
    pi,
    sessions,
    tools,
    commands,
    eventHandlers,
    steerFleetSession,
    abortFleetSession,
    shutdown,
    setItems(next: FleetSessionItem[]) {
      items = [...next];
    },
  };
}

const mockTheme: Theme = {
  fg: (_color: string, text: string) => text,
  bold: (text: string) => text,
} as unknown as Theme;

const mockTui = { requestRender: vi.fn() } as unknown as TUI;

describe("/subagents command and bottom picker integration", () => {
  it("keeps TOOL_NAMES strictly 4 tools and registers /subagents command", async () => {
    const harness = createMockHarness([makeItem()]);
    await extension(
      harness.pi,
      { sessions: harness.sessions },
      isolatedConfigOptions(),
    );

    expect(TOOL_NAMES).toEqual([
      "subagent_call",
      "subagent_output",
      "subagent_list",
      "subagent_status",
    ]);
    expect(harness.tools.map((t) => t.name)).toEqual([...TOOL_NAMES]);
    expect(harness.commands.has("subagents")).toBe(true);
  });

  it("opens FleetOverlayComponent in TUI mode for /subagents and /subagents <id>", async () => {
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
    const harness = createMockHarness([first, second]);
    await extension(
      harness.pi,
      { sessions: harness.sessions },
      isolatedConfigOptions(),
    );
    const cmd = harness.commands.get("subagents")!;
    const notify = vi.fn();
    const renderedSnapshots: string[] = [];
    const custom = vi.fn(
      async (
        factory: (
          tui: TUI,
          theme: Theme,
          kb: unknown,
          done: (v: unknown) => void,
        ) => { render(w: number): string[]; dispose?(): void },
        options?: unknown,
      ) => {
        const component = factory(mockTui, mockTheme, {}, () => undefined);
        expect(component).toBeInstanceOf(FleetOverlayComponent);
        renderedSnapshots.push(component.render(100).join("\n"));
        component.dispose?.();
        return options;
      },
    );

    const ctx = {
      cwd: "/work",
      mode: "tui",
      sessionManager: { getSessionId: () => "parent-1" },
      ui: { notify, custom },
    } as unknown as ExtensionContext;

    // /subagents
    await cmd.handler("", ctx);
    expect(custom).toHaveBeenCalledTimes(1);
    expect(custom.mock.calls[0]?.[1]).toEqual({
      overlay: true,
      overlayOptions: {
        width: "88%",
        maxHeight: "85%",
        anchor: "center",
      },
    });
    expect(renderedSnapshots[0]).toContain("Alpha output");

    // /subagents <id> pre-selects second session
    await cmd.handler("00000000-0000-0002", ctx);
    expect(custom).toHaveBeenCalledTimes(2);
    expect(renderedSnapshots[1]).toContain("Beta output");

    // /subagents <unknown> warns and does not open overlay
    await cmd.handler("00000000-0000-9999", ctx);
    expect(custom).toHaveBeenCalledTimes(2);
    expect(notify).toHaveBeenCalledWith(
      expect.stringContaining("not found"),
      "warning",
    );
  });

  it("handles /subagents abort <id> and /subagents steer <id> <prompt>", async () => {
    const harness = createMockHarness([makeItem()]);
    await extension(
      harness.pi,
      { sessions: harness.sessions },
      isolatedConfigOptions(),
    );
    const cmd = harness.commands.get("subagents")!;
    const notify = vi.fn();
    const ctx = {
      cwd: "/work",
      mode: "tui",
      sessionManager: { getSessionId: () => "parent-1" },
      ui: { notify },
    } as unknown as ExtensionContext;

    await cmd.handler("abort 00000000-0000-0001", ctx);
    expect(harness.abortFleetSession).toHaveBeenCalledWith(
      "00000000-0000-0001",
      ctx,
    );
    expect(notify).toHaveBeenCalledWith(
      expect.stringContaining("Aborted subagent session 00000000-0000-0001"),
      "info",
    );

    await cmd.handler(
      "steer 00000000-0000-0001 focus on edge cases please",
      ctx,
    );
    expect(harness.steerFleetSession).toHaveBeenCalledWith(
      "00000000-0000-0001",
      "focus on edge cases please",
      ctx,
    );
    expect(notify).toHaveBeenCalledWith(
      expect.stringContaining("Steered subagent session 00000000-0000-0001"),
      "info",
    );

    // Missing or extra args show usage warning
    await cmd.handler("abort", ctx);
    await cmd.handler("abort 00000000-0000-0001 extra", ctx);
    await cmd.handler("steer 00000000-0000-0001", ctx);
    expect(notify).toHaveBeenCalledWith(
      "Usage: /subagents abort <session_id>",
      "warning",
    );
    expect(notify).not.toHaveBeenCalledWith(
      expect.stringContaining("not found"),
      "warning",
    );
    expect(notify).toHaveBeenCalledWith(
      "Usage: /subagents steer <session_id> <prompt>",
      "warning",
    );
  });

  it("falls back to plain-text notify in non-TUI mode (rpc) without calling ui.custom", async () => {
    const harness = createMockHarness([
      makeItem({
        session_id: "00000000-0000-0001" as SessionId,
        agent: "alpha",
        output: "RPC output preview",
      }),
    ]);
    await extension(
      harness.pi,
      { sessions: harness.sessions },
      isolatedConfigOptions(),
    );
    const cmd = harness.commands.get("subagents")!;
    const notify = vi.fn();
    const custom = vi.fn();
    const ctx = {
      cwd: "/work",
      mode: "rpc",
      sessionManager: { getSessionId: () => "parent-1" },
      ui: { notify, custom },
    } as unknown as ExtensionContext;

    await cmd.handler("", ctx);
    expect(custom).not.toHaveBeenCalled();
    expect(notify).toHaveBeenCalledWith(
      expect.stringContaining("Subagents: 1 active, 0 finished (1 total)"),
      "info",
    );

    await cmd.handler("00000000-0000-0001", ctx);
    expect(custom).not.toHaveBeenCalled();
    expect(notify).toHaveBeenCalledWith(
      expect.stringContaining("Output: RPC output preview"),
      "info",
    );
  });

  it("triggers bottom picker on down only when editor is empty, sessions exist, and no UI is open, then opens Fleet View on Enter", async () => {
    const first = makeItem({
      session_id: "00000000-0000-0001" as SessionId,
      agent: "alpha",
      output: "Alpha details",
    });
    const second = makeItem({
      session_id: "00000000-0000-0002" as SessionId,
      agent: "beta",
      output: "Beta details",
    });
    const harness = createMockHarness([]);
    await extension(
      harness.pi,
      { sessions: harness.sessions },
      isolatedConfigOptions(),
    );

    let terminalListener:
      ((data: string) => { consume?: boolean } | undefined) | undefined;
    const unsubscribeSpy = vi.fn(() => {
      terminalListener = undefined;
    });
    let editorText = "";
    const openedOverlays: string[] = [];

    const custom = vi.fn(
      async (
        factory: (
          tui: TUI,
          theme: Theme,
          kb: unknown,
          done: (result: unknown) => void,
        ) => {
          render(w: number): string[];
          handleInput?(data: string): void;
          dispose?(): void;
        },
        options?: { overlay?: boolean },
      ) => {
        if (options?.overlay === false) {
          let resolved: FleetPickerResult;
          const picker = factory(mockTui, mockTheme, {}, (res) => {
            resolved = res as FleetPickerResult;
          });
          expect(picker).toBeInstanceOf(FleetPickerComponent);
          // Select second item and press Enter
          picker.handleInput?.("\x1b[B");
          picker.handleInput?.("\r");
          return resolved;
        }
        const overlay = factory(mockTui, mockTheme, {}, () => undefined);
        expect(overlay).toBeInstanceOf(FleetOverlayComponent);
        openedOverlays.push(overlay.render(100).join("\n"));
        overlay.dispose?.();
        return undefined;
      },
    );

    const ctx = {
      cwd: "/work",
      mode: "tui",
      sessionManager: { getSessionId: () => "parent-1" },
      ui: {
        notify: vi.fn(),
        custom,
        getEditorText: () => editorText,
        onTerminalInput: (
          handler: (data: string) => { consume?: boolean } | undefined,
        ) => {
          terminalListener = handler;
          return unsubscribeSpy;
        },
      },
    } as unknown as ExtensionContext;

    // Trigger session_start
    for (const h of harness.eventHandlers.get("session_start") ?? []) {
      await h({}, ctx);
    }
    expect(terminalListener).toBeDefined();

    // 1. No sessions -> does NOT consume down
    expect(terminalListener?.("\x1b[B")).toBeUndefined();
    expect(custom).not.toHaveBeenCalled();

    // Add sessions
    harness.setItems([first, second]);

    // 2. Editor has text -> does NOT consume down
    editorText = "hello";
    expect(terminalListener?.("\x1b[B")).toBeUndefined();
    expect(custom).not.toHaveBeenCalled();
    editorText = "";

    // 3. Non-select key -> does NOT consume
    expect(terminalListener?.("a")).toBeUndefined();
    expect(terminalListener?.("\x1b[C")).toBeUndefined();
    expect(custom).not.toHaveBeenCalled();

    // 4. UI prompt open -> does NOT consume down
    for (const h of harness.eventHandlers.get("ui_prompt_start") ?? []) {
      h({ type: "ui_prompt_start", reason: "ui_prompt" }, ctx);
    }
    expect(terminalListener?.("\x1b[B")).toBeUndefined();
    expect(custom).not.toHaveBeenCalled();
    for (const h of harness.eventHandlers.get("ui_prompt_end") ?? []) {
      h({ type: "ui_prompt_end", reason: "ui_prompt" }, ctx);
    }

    // 5. Empty editor + sessions exist + no UI open -> consumes down, opens picker, then opens overlay on selected session
    expect(terminalListener?.("\x1b[B")).toEqual({ consume: true });
    await vi.waitFor(() => {
      expect(custom).toHaveBeenCalledTimes(2);
    });
    expect(custom.mock.calls[0]?.[1]).toEqual({ overlay: false });
    expect(custom.mock.calls[1]?.[1]).toMatchObject({ overlay: true });
    expect(openedOverlays[0]).toContain("Beta details");

    // 6. session_shutdown cleans up onTerminalInput listener
    for (const h of harness.eventHandlers.get("session_shutdown") ?? []) {
      await h({ type: "session_shutdown", reason: "quit" }, ctx);
    }
    expect(unsubscribeSpy).toHaveBeenCalledTimes(1);
    expect(harness.shutdown).toHaveBeenCalledTimes(1);
  });

  it("does not consume down when TUI has an overlay, focused component is a selector, or autocomplete is showing", async () => {
    const harness = createMockHarness([makeItem()]);
    await extension(
      harness.pi,
      { sessions: harness.sessions },
      isolatedConfigOptions(),
    );

    let terminalListener:
      ((data: string) => { consume?: boolean } | undefined) | undefined;
    let overlayOpen = false;
    let focusedComponent: Record<string, unknown> | null = {
      getText: () => "",
      setText: () => undefined,
      isShowingAutocomplete: () => false,
    };
    const probedTui = {
      requestRender: vi.fn(),
      hasOverlay: () => overlayOpen,
      getFocusedComponent: () => focusedComponent,
    } as unknown as TUI;

    const custom = vi.fn(async () => ({ action: "close" as const }));
    const ctx = {
      cwd: "/work",
      mode: "tui",
      sessionManager: { getSessionId: () => "parent-1" },
      ui: {
        notify: vi.fn(),
        custom,
        getEditorText: () => "",
        setWidget: (
          _key: string,
          factory: ((tui: TUI, theme: Theme) => unknown) | undefined,
        ) => {
          if (typeof factory === "function") {
            factory(probedTui, mockTheme);
          }
        },
        onTerminalInput: (
          handler: (data: string) => { consume?: boolean } | undefined,
        ) => {
          terminalListener = handler;
          return () => undefined;
        },
      },
    } as unknown as ExtensionContext;

    for (const h of harness.eventHandlers.get("session_start") ?? []) {
      await h({}, ctx);
    }

    // 1. Built-in/non-extension overlay active -> do NOT consume
    overlayOpen = true;
    expect(terminalListener?.("\x1b[B")).toBeUndefined();
    expect(custom).not.toHaveBeenCalled();
    overlayOpen = false;

    // 2. Focused component is a selector (no getText/setText) -> do NOT consume
    focusedComponent = { handleInput: () => undefined };
    expect(terminalListener?.("\x1b[B")).toBeUndefined();
    expect(custom).not.toHaveBeenCalled();

    // 3. Focused editor is showing Tab autocomplete -> do NOT consume
    focusedComponent = {
      getText: () => "",
      setText: () => undefined,
      isShowingAutocomplete: () => true,
    };
    expect(terminalListener?.("\x1b[B")).toBeUndefined();
    expect(custom).not.toHaveBeenCalled();

    // 4. Focused editor without autocomplete and no overlay -> consumes down
    focusedComponent = {
      getText: () => "",
      setText: () => undefined,
      isShowingAutocomplete: () => false,
    };
    expect(terminalListener?.("\x1b[B")).toEqual({ consume: true });
    await vi.waitFor(() => {
      expect(custom).toHaveBeenCalledTimes(1);
    });
  });

  it("triggers bottom picker on configured tui.select.down (ctrl+n) and tui.select.up (ctrl+p) with all safety guards", async () => {
    const previousKeybindings = getKeybindings();
    setKeybindings(
      new KeybindingsManager(TUI_KEYBINDINGS, {
        "tui.select.down": ["down", "ctrl+n"],
        "tui.select.up": ["up", "ctrl+p"],
      }),
    );
    try {
      const harness = createMockHarness([makeItem()]);
      await extension(
        harness.pi,
        { sessions: harness.sessions },
        isolatedConfigOptions(),
      );

      let terminalListener:
        ((data: string) => { consume?: boolean } | undefined) | undefined;
      let editorText = "";
      let overlayOpen = false;
      let focusedComponent: Record<string, unknown> | null = {
        getText: () => "",
        setText: () => undefined,
        isShowingAutocomplete: () => false,
      };
      const probedTui = {
        requestRender: vi.fn(),
        hasOverlay: () => overlayOpen,
        getFocusedComponent: () => focusedComponent,
      } as unknown as TUI;

      const custom = vi.fn(async () => ({ action: "close" as const }));
      const ctx = {
        cwd: "/work",
        mode: "tui",
        sessionManager: { getSessionId: () => "parent-1" },
        ui: {
          notify: vi.fn(),
          custom,
          getEditorText: () => editorText,
          setWidget: (
            _key: string,
            factory: ((tui: TUI, theme: Theme) => unknown) | undefined,
          ) => {
            if (typeof factory === "function") {
              factory(probedTui, mockTheme);
            }
          },
          onTerminalInput: (
            handler: (data: string) => { consume?: boolean } | undefined,
          ) => {
            terminalListener = handler;
            return () => undefined;
          },
        },
      } as unknown as ExtensionContext;

      for (const h of harness.eventHandlers.get("session_start") ?? []) {
        await h({}, ctx);
      }

      // Non-empty editor -> does NOT consume ctrl+n or ctrl+p
      editorText = "draft";
      expect(terminalListener?.("\x0e")).toBeUndefined();
      expect(terminalListener?.("\x10")).toBeUndefined();
      expect(custom).not.toHaveBeenCalled();
      editorText = "";

      // Overlay open -> does NOT consume ctrl+n or ctrl+p
      overlayOpen = true;
      expect(terminalListener?.("\x0e")).toBeUndefined();
      expect(terminalListener?.("\x10")).toBeUndefined();
      expect(custom).not.toHaveBeenCalled();
      overlayOpen = false;

      // Selector focused -> does NOT consume ctrl+n or ctrl+p
      focusedComponent = { handleInput: () => undefined };
      expect(terminalListener?.("\x0e")).toBeUndefined();
      expect(terminalListener?.("\x10")).toBeUndefined();
      expect(custom).not.toHaveBeenCalled();
      focusedComponent = {
        getText: () => "",
        setText: () => undefined,
        isShowingAutocomplete: () => false,
      };

      // Key release (Kitty protocol release event) -> does NOT consume
      expect(terminalListener?.("\x1b[110;5:3u")).toBeUndefined();
      expect(terminalListener?.("\x1b[112;5:3u")).toBeUndefined();
      expect(custom).not.toHaveBeenCalled();

      // Empty editor + no overlay + editor focused -> ctrl+n opens picker
      expect(terminalListener?.("\x0e")).toEqual({ consume: true });
      await vi.waitFor(() => {
        expect(custom).toHaveBeenCalledTimes(1);
      });

      // Empty editor + no overlay + editor focused -> ctrl+p opens picker
      expect(terminalListener?.("\x10")).toEqual({ consume: true });
      await vi.waitFor(() => {
        expect(custom).toHaveBeenCalledTimes(2);
      });

      // Default up arrow (tui.select.up) also opens picker
      expect(terminalListener?.("\x1b[A")).toEqual({ consume: true });
      await vi.waitFor(() => {
        expect(custom).toHaveBeenCalledTimes(3);
      });
    } finally {
      setKeybindings(previousKeybindings);
    }
  });

  it("disposes open overlay/picker on session_shutdown and allows reopening in a new session", async () => {
    const harness = createMockHarness([makeItem()]);
    await extension(
      harness.pi,
      { sessions: harness.sessions },
      isolatedConfigOptions(),
    );

    const cmd = harness.commands.get("subagents")!;
    const disposedSpy = vi.fn();
    let resolveUi!: (value: unknown) => void;
    let firstOverlayDone = false;

    const custom = vi.fn(
      (
        factory: (
          tui: TUI,
          theme: Theme,
          kb: unknown,
          done: (value: unknown) => void,
        ) => { dispose?(): void },
      ) =>
        new Promise((resolve) => {
          resolveUi = resolve;
          const component = factory(mockTui, mockTheme, {}, (val) => {
            resolve(val);
          });
          const origDispose = component.dispose?.bind(component);
          component.dispose = () => {
            disposedSpy();
            origDispose?.();
          };
        }),
    );

    const ctx = {
      cwd: "/work",
      mode: "tui",
      sessionManager: { getSessionId: () => "parent-1" },
      ui: { notify: vi.fn(), custom },
    } as unknown as ExtensionContext;

    const overlayPromise = cmd.handler("", ctx).then(() => {
      firstOverlayDone = true;
    });
    await Promise.resolve();
    expect(custom).toHaveBeenCalledTimes(1);
    expect(firstOverlayDone).toBe(false);

    // session_shutdown while overlay is open disposes component and resolves pending UI
    for (const h of harness.eventHandlers.get("session_shutdown") ?? []) {
      await h({ type: "session_shutdown", reason: "reload" }, ctx);
    }
    await overlayPromise;
    expect(disposedSpy).toHaveBeenCalledTimes(1);
    expect(firstOverlayDone).toBe(true);

    // Subsequent session can open Fleet View cleanly (isFleetUiOpen was reset)
    const secondPromise = cmd.handler("", ctx);
    await Promise.resolve();
    expect(custom).toHaveBeenCalledTimes(2);
    resolveUi(undefined);
    await secondPromise;
  });

  it("does not clear completed sessions on /subagents input, but clears them on a normal user prompt", async () => {
    const paths = isolatedConfigOptions();
    const model = { provider: "acme", id: "model" };
    const sessions = new SessionManager({
      config: DEFAULT_CONFIG,
      agentDir: paths.agentDir,
      createId: () => "00000000-0000-00a1",
      registry: {
        findForSession: () => ({
          name: "worker",
          description: "Worker",
          systemPrompt: "Work",
          tools: [],
          disallowedTools: [],
          skills: [],
          disallowedSkills: [],
          extensions: [],
        }),
        findCurrent: () => undefined,
        list: async () => ({ agents: [], warnings: [] }),
        snapshot: () => ({ agents: [], warnings: [] }),
      } as unknown as NonNullable<
        ConstructorParameters<typeof SessionManager>[0]["registry"]
      >,
      childFactory: {
        prepareExtensions: async () => ({
          knownToolNames: [],
          knownSkillNames: [],
          dispose: () => undefined,
        }),
        create: async () => ({
          prompt: async () => ({ output: "finished work" }),
          steer: async () => undefined,
          abort: async () => undefined,
          dispose: () => undefined,
        }),
      },
      createStore: () => ({
        writeSession: async () => undefined,
      }),
      cleanup: async () => ({ warnings: [] }),
    });

    const eventHandlers = new Map<
      string,
      Array<(event: unknown, ctx: ExtensionContext) => unknown>
    >();
    const pi = {
      registerTool: () => undefined,
      registerCommand: () => undefined,
      on: (
        name: string,
        handler: (event: unknown, ctx: ExtensionContext) => unknown,
      ) => {
        const list = eventHandlers.get(name) ?? [];
        list.push(handler);
        eventHandlers.set(name, list);
      },
    } as unknown as ExtensionAPI;

    await extension(pi, { sessions }, paths);

    const ctx = {
      cwd: paths.cwd,
      mode: "tui",
      model,
      thinkingLevel: "medium",
      modelRegistry: {
        getAll: () => [model],
        find: (provider: string, id: string) =>
          provider === model.provider && id === model.id ? model : undefined,
      },
      sessionManager: { getSessionId: () => "parent-1" },
      ui: { notify: vi.fn() },
    } as unknown as ExtensionContext;

    await sessions.call(
      { type: "new", agent: "worker", prompt: "do the job" },
      ctx,
    );
    await vi.waitFor(() => {
      expect(sessions.getFleetSession("00000000-0000-00a1", ctx)?.status).toBe(
        "completed",
      );
    });
    expect(
      sessions.listFleetSessions(ctx).map((item) => item.session_id),
    ).toEqual(["00000000-0000-00a1"]);

    const inputHandlers = eventHandlers.get("input") ?? [];
    expect(inputHandlers).toHaveLength(1);

    // Submitting /subagents (including with leading whitespace or args) must not clear completed sessions
    for (const text of [
      "/subagents",
      "  /subagents",
      "/subagents 00000000-0000-00a1",
    ]) {
      for (const h of inputHandlers) {
        h({ source: "interactive", text }, ctx);
      }
      expect(
        sessions.listFleetSessions(ctx).map((item) => item.session_id),
      ).toEqual(["00000000-0000-00a1"]);
    }

    // Submitting a normal user prompt clears completed sessions from Fleet View
    for (const h of inputHandlers) {
      h(
        { source: "interactive", text: "now continue with the next task" },
        ctx,
      );
    }
    expect(sessions.listFleetSessions(ctx)).toEqual([]);
    // Still inspectable by explicit ID lookup
    expect(sessions.getFleetSession("00000000-0000-00a1", ctx)?.status).toBe(
      "completed",
    );
  });
});
