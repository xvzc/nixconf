import { basename, dirname } from "node:path";
import type { Api, Model } from "@earendil-works/pi-ai";
import {
  createAgentSession,
  createCodingTools,
  createReadOnlyTools,
  DefaultResourceLoader,
  ExtensionRunner,
  type ModelRegistry,
  SessionManager as PiSessionManager,
  type ResourceLoader,
  SettingsManager,
} from "@earendil-works/pi-coding-agent";
import { resolveExtensionSources } from "../agents/extensions.js";
import type {
  StoredError,
  StoredErrorDiagnostic,
  StoredUsage,
} from "../storage/schemas.js";
import type { ThinkingLevel } from "../types.js";
import { failureMessage } from "./failure-cause.js";

export const CHILD_TOOL_NAMES = Object.freeze([
  ...new Set([
    ...createCodingTools(process.cwd()).map((tool) => tool.name),
    ...createReadOnlyTools(process.cwd()).map((tool) => tool.name),
  ]),
]);

export interface ChildExtensionPrepareInput {
  cwd: string;
  agentDir: string;
  systemPrompt: string;
  extensions: string[];
  modelRegistry?: ModelRegistry;
}

export interface ChildExtensionPreparation {
  resourceLoader: ResourceLoader;
  settingsManager: SettingsManager;
  knownToolNames: readonly string[];
  knownSkillNames: readonly string[];
  dispose(): void;
}

export interface ChildSessionCreateInput {
  id: string;
  cwd: string;
  agentDir: string;
  parentSessionId: string;
  model: Model<Api>;
  modelRegistry: ModelRegistry;
  thinking: ThinkingLevel;
  systemPrompt: string;
  tools?: string[];
  skills?: string[];
  maxTurns?: number;
  extensionPreparation?: ChildExtensionPreparation;
}

export type ChildActivityEvent =
  | {
      kind: "tool_start";
      toolCallId: string;
      toolName: string;
      summary?: string;
    }
  | {
      kind: "tool_end";
      toolCallId: string;
      toolName: string;
      isError: boolean;
    }
  | { kind: "assistant_preview"; text: string };

const ECMA48_STRING_PATTERN = /\x1b[\]_PX^][^\x07\x1b]*(?:\x07|\x1b\\|$)/g;
const ECMA48_CSI_PATTERN = /\x1b\[[0-?]*[ -/]*[@-~]/g;
const ECMA48_ESC_PATTERN = /\x1b[@-Z\\-_]/g;
const CONTROL_CHAR_PATTERN = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/g;
const MAX_TOOL_SUMMARY_CHARS = 160;
const MAX_ASSISTANT_PREVIEW_CHARS = 4000;
const ASSISTANT_PREVIEW_THROTTLE_MS = 150;

/**
 * Strip ECMA-48 escape/string sequences and C0/C1 control characters.
 * When `preserveNewlines` is false, collapses whitespace to a single trimmed line.
 */
export function sanitizeTerminalText(
  text: string,
  preserveNewlines = true,
): string {
  const stripped = text
    .replace(ECMA48_STRING_PATTERN, "")
    .replace(ECMA48_CSI_PATTERN, "")
    .replace(ECMA48_ESC_PATTERN, "")
    .replace(CONTROL_CHAR_PATTERN, "");
  return preserveNewlines ? stripped : stripped.replace(/\s+/g, " ").trim();
}

function sanitizeSingleLine(
  value: string,
  maxChars: number,
): string | undefined {
  const collapsed = sanitizeTerminalText(value, false);
  if (collapsed.length === 0) return undefined;
  return collapsed.length > maxChars
    ? `${collapsed.slice(0, maxChars - 1)}…`
    : collapsed;
}

function readSafeStringField(args: unknown, key: string): string | undefined {
  if (typeof args !== "object" || args === null || Array.isArray(args)) {
    return undefined;
  }
  try {
    const value = (args as Record<string, unknown>)[key];
    return typeof value === "string" ? value : undefined;
  } catch {
    return undefined;
  }
}

/**
 * Extract a bounded, single-line, terminal-safe summary from known safe scalar
 * tool arguments. Never falls back to raw JSON serialization.
 */
export function summarizeToolArgs(
  toolName: string,
  args: unknown,
): string | undefined {
  switch (toolName) {
    case "read":
    case "write":
    case "edit":
    case "ls": {
      const path = readSafeStringField(args, "path");
      return path === undefined
        ? undefined
        : sanitizeSingleLine(path, MAX_TOOL_SUMMARY_CHARS);
    }
    case "grep": {
      const pattern = readSafeStringField(args, "pattern");
      return pattern === undefined
        ? undefined
        : sanitizeSingleLine(pattern, MAX_TOOL_SUMMARY_CHARS);
    }
    case "find": {
      const pattern = readSafeStringField(args, "pattern");
      const path = readSafeStringField(args, "path");
      const safePattern =
        pattern === undefined
          ? undefined
          : sanitizeSingleLine(pattern, MAX_TOOL_SUMMARY_CHARS);
      const safePath =
        path === undefined
          ? undefined
          : sanitizeSingleLine(path, MAX_TOOL_SUMMARY_CHARS);
      if (safePattern && safePath) {
        return sanitizeSingleLine(
          `${safePattern} (${safePath})`,
          MAX_TOOL_SUMMARY_CHARS,
        );
      }
      return safePattern ?? safePath;
    }
    case "bash": {
      const command = readSafeStringField(args, "command");
      if (command === undefined) return undefined;
      for (const line of command.split(/\r?\n/)) {
        const summary = sanitizeSingleLine(line, MAX_TOOL_SUMMARY_CHARS);
        if (summary !== undefined) return summary;
      }
      return undefined;
    }
    default:
      return undefined;
  }
}

function extractMessageText(message: unknown): string | undefined {
  if (typeof message !== "object" || message === null) return undefined;
  const record = message as { role?: unknown; content?: unknown };
  if (record.role !== "assistant" || !Array.isArray(record.content)) {
    return undefined;
  }
  const parts: string[] = [];
  for (const block of record.content) {
    if (
      typeof block === "object" &&
      block !== null &&
      (block as { type?: unknown }).type === "text" &&
      typeof (block as { text?: unknown }).text === "string"
    ) {
      parts.push((block as { text: string }).text);
    }
  }
  return parts.length > 0 ? parts.join("") : undefined;
}

export interface ChildExecutionObservation {
  output?: string;
  usage?: StoredUsage;
  /** Confirmed usage for this prompt invocation; never persisted. */
  widgetUsage?: { turns: number; input: number; output: number };
  /** Provider error for the expanded output UI only; never persisted. */
  providerErrorMessage?: string;
  error?: StoredError;
  aborted?: boolean;
  maxTurnsReached?: boolean;
}

export interface ChildSessionHandle {
  prompt(
    prompt: string,
    onProgress?: (observation: ChildExecutionObservation) => void,
    onActivity?: (event: ChildActivityEvent) => void,
  ): Promise<ChildExecutionObservation>;
  configure(input: {
    model?: Model<Api>;
    thinking?: ThinkingLevel;
  }): Promise<void>;
  steer(prompt: string): Promise<void>;
  abort(): Promise<void>;
  dispose?(): void;
}

export interface ChildSessionFactory {
  readonly knownToolNames: readonly string[];
  prepareExtensions?(
    input: ChildExtensionPrepareInput,
  ): Promise<ChildExtensionPreparation>;
  create(input: ChildSessionCreateInput): Promise<ChildSessionHandle>;
}

export function filterSkills(
  resourceLoader: ResourceLoader,
  selectedNames: readonly string[],
): ResourceLoader {
  const selected = new Set(selectedNames);
  return {
    getExtensions: () => resourceLoader.getExtensions(),
    getSkills: () => {
      const loaded = resourceLoader.getSkills();
      return {
        ...loaded,
        skills: loaded.skills.filter((skill) => selected.has(skill.name)),
      };
    },
    getPrompts: () => resourceLoader.getPrompts(),
    getThemes: () => resourceLoader.getThemes(),
    getAgentsFiles: () => resourceLoader.getAgentsFiles(),
    getSystemPrompt: () => resourceLoader.getSystemPrompt(),
    getSystemPromptSource: () => resourceLoader.getSystemPromptSource(),
    getAppendSystemPrompt: () => resourceLoader.getAppendSystemPrompt(),
    getAppendSystemPromptSources: () =>
      resourceLoader.getAppendSystemPromptSources(),
    extendResources: (paths) => resourceLoader.extendResources(paths),
    reload: (options) => resourceLoader.reload(options),
  };
}

const ASSISTANT_ERROR: StoredError = Object.freeze({
  code: "CHILD_EXECUTION_FAILED",
  message: "The child assistant turn failed.",
});

const TURN_LIMIT_UNSUPPORTED_ERROR: StoredError = Object.freeze({
  code: "CHILD_TURN_LIMIT_UNSUPPORTED",
  message:
    "The child session runtime does not expose a turn-boundary hook to enforce the configured maximum number of turns.",
});

/** A completed assistant turn as read by Pi's turn-boundary hooks. */
interface TurnBoundaryContext {
  message: { stopReason?: string };
}

/** Pi 0.86 exit hook, invoked after `turn_end`. */
type LegacyShouldStopHook = (
  context: TurnBoundaryContext,
  signal?: AbortSignal,
) => boolean | Promise<boolean>;

type FinishTurnDecision = { action: "continue" } | { action: "end" };

/** Pi 0.87 exit hook, invoked after tool results and before `turn_end`. */
type FinishTurnHook = (
  turn: TurnBoundaryContext,
  signal?: AbortSignal,
) => FinishTurnDecision | void | Promise<FinishTurnDecision | void>;

/**
 * Structural view of the turn-boundary hooks across Pi versions. The declared
 * class fields also let the runner tell which runtime it is talking to when
 * neither hook has been installed as a function yet.
 */
interface TurnBoundaryAgent {
  shouldStopAfterTurn?: LegacyShouldStopHook;
  finishTurn?: FinishTurnHook;
}

function turnBoundaryHooks(agent: unknown): TurnBoundaryAgent {
  return typeof agent === "object" && agent !== null
    ? (agent as TurnBoundaryAgent)
    : {};
}

/** Build child sessions only through Pi's public SDK surface. */
export function createPiChildSessionFactory(): ChildSessionFactory {
  return {
    knownToolNames: CHILD_TOOL_NAMES,
    async prepareExtensions(input): Promise<ChildExtensionPreparation> {
      const additionalExtensionPaths = await resolveExtensionSources(
        input.extensions,
        input.cwd,
        input.agentDir,
      );
      const settingsManager = SettingsManager.inMemory();
      const resourceLoader = new DefaultResourceLoader({
        cwd: input.cwd,
        agentDir: input.agentDir,
        settingsManager,
        noExtensions: true,
        systemPrompt: input.systemPrompt,
        additionalExtensionPaths,
      });
      try {
        await resourceLoader.reload();
      } catch (error) {
        try {
          resourceLoader.getExtensions().runtime.invalidate();
        } catch {
          // Preserve the loader failure; cleanup is best-effort.
        }
        throw error;
      }
      const loaded = resourceLoader.getExtensions();
      const sourceLoaded = (source: string) =>
        loaded.extensions.some(
          (extension) => extension.resolvedPath === source,
        );
      if (
        loaded.errors.length > 0 ||
        additionalExtensionPaths.some((source) => !sourceLoaded(source))
      ) {
        loaded.runtime.invalidate();
        throw new Error("Selected extension loading failed.");
      }
      if (input.modelRegistry !== undefined) {
        const runner = new ExtensionRunner(
          loaded.extensions,
          loaded.runtime,
          input.cwd,
          PiSessionManager.inMemory(input.cwd),
          input.modelRegistry,
        );
        let discoveryFailed = false;
        const unsubscribe = runner.onError(() => {
          discoveryFailed = true;
        });
        try {
          const discovered = await runner.emitResourcesDiscover(
            input.cwd,
            "startup",
          );
          if (discoveryFailed) {
            throw new Error("Selected extension resource discovery failed.");
          }
          const resourceEntries = (
            entries: Array<{ path: string; extensionPath: string }>,
          ) =>
            entries.map(({ path, extensionPath }) => ({
              path,
              metadata: {
                source: extensionPath.startsWith("<")
                  ? `extension:${extensionPath.replace(/[<>]/g, "")}`
                  : `extension:${basename(extensionPath).replace(/\.(ts|js)$/, "")}`,
                scope: "temporary" as const,
                origin: "top-level" as const,
                ...(extensionPath.startsWith("<")
                  ? {}
                  : { baseDir: dirname(extensionPath) }),
              },
            }));
          resourceLoader.extendResources({
            skillPaths: resourceEntries(discovered.skillPaths),
            promptPaths: resourceEntries(discovered.promptPaths),
            themePaths: resourceEntries(discovered.themePaths),
          });
          for (const extension of loaded.extensions) {
            extension.handlers.delete("resources_discover");
          }
        } catch (error) {
          loaded.runtime.invalidate();
          throw error;
        } finally {
          unsubscribe();
        }
      }
      const knownToolNames = new Set(CHILD_TOOL_NAMES);
      for (const extension of loaded.extensions) {
        for (const name of extension.tools.keys()) {
          if (knownToolNames.has(name)) {
            loaded.runtime.invalidate();
            throw new Error("Selected extensions contain a tool conflict.");
          }
          knownToolNames.add(name);
        }
      }
      let disposed = false;
      return {
        resourceLoader,
        settingsManager,
        knownToolNames: [...knownToolNames],
        knownSkillNames: resourceLoader
          .getSkills()
          .skills.map((skill) => skill.name),
        dispose() {
          if (disposed) return;
          disposed = true;
          loaded.runtime.invalidate();
        },
      };
    },
    async create(input): Promise<ChildSessionHandle> {
      // Resolve the exact catalog object again at the creation boundary. This also
      // preserves extension-registered catalog models even when authentication for
      // them cannot be transferred through the public SDK.
      const concrete = input.modelRegistry.find(
        input.model.provider,
        input.model.id,
      );
      if (!concrete)
        throw new Error("The resolved child model is no longer registered.");

      const settingsManager =
        input.extensionPreparation?.settingsManager ??
        SettingsManager.inMemory();
      const baseResourceLoader =
        input.extensionPreparation?.resourceLoader ??
        new DefaultResourceLoader({
          cwd: input.cwd,
          agentDir: input.agentDir,
          settingsManager,
          noExtensions: true,
          systemPrompt: input.systemPrompt,
        });
      if (input.extensionPreparation === undefined)
        await baseResourceLoader.reload();
      const resourceLoader = filterSkills(
        baseResourceLoader,
        input.skills ?? [],
      );
      const { session } = await createAgentSession({
        cwd: input.cwd,
        agentDir: input.agentDir,
        model: concrete,
        thinkingLevel: input.thinking,
        ...(input.tools !== undefined ? { tools: [...input.tools] } : {}),
        resourceLoader,
        settingsManager,
        sessionManager: PiSessionManager.inMemory(input.cwd, {
          id: input.id,
          parentSession: input.parentSessionId,
        }),
      });

      // Pi 0.87 replaced `shouldStopAfterTurn` with `finishTurn`, and its
      // `AgentSession` installs its own `finishTurn`. Capture that host hook once
      // so every prompt composes it instead of stacking this runner's wrappers.
      const boundaryAgent = turnBoundaryHooks(session.agent);
      const supportsFinishTurn = "finishTurn" in boundaryAgent;
      const hostFinishTurn = supportsFinishTurn
        ? boundaryAgent.finishTurn
        : undefined;
      const turnLimitEnforceable =
        supportsFinishTurn || "shouldStopAfterTurn" in boundaryAgent;

      return {
        async prompt(
          prompt,
          progress,
          onActivity,
        ): Promise<ChildExecutionObservation> {
          const maxTurns = input.maxTurns;
          if (maxTurns !== undefined && !turnLimitEnforceable) {
            return { error: { ...TURN_LIMIT_UNSUPPORTED_ERROR } };
          }
          let turns = 0;
          let confirmedInput = 0;
          let confirmedOutput = 0;
          let pendingInput = 0;
          let pendingOutput = 0;
          let failureDiagnostic: StoredErrorDiagnostic | undefined;
          let failureCause: unknown;
          let aborted = false;
          let maxTurnsReached = false;
          let output: string | undefined;
          let streamedAssistantText = "";
          let lastPreviewText: string | undefined;
          let lastPreviewAtMs = Number.NEGATIVE_INFINITY;
          const emitActivity = (activityEvent: ChildActivityEvent): void => {
            if (!onActivity) return;
            try {
              onActivity(activityEvent);
            } catch {
              // Observer errors must never disrupt child execution.
            }
          };
          const observe = (): ChildExecutionObservation => {
            const stats = session.getSessionStats();
            return {
              ...(output !== undefined ? { output } : {}),
              usage: {
                turns: stats.assistantMessages,
                tool_uses: stats.toolCalls,
                total_tokens: stats.tokens.total,
              },
              ...(turns > 0
                ? {
                    widgetUsage: {
                      turns,
                      input: confirmedInput,
                      output: confirmedOutput,
                    },
                  }
                : {}),
            };
          };
          const unsubscribe = session.subscribe((event) => {
            if (event.type === "tool_execution_start") {
              const summary = summarizeToolArgs(event.toolName, event.args);
              emitActivity({
                kind: "tool_start",
                toolCallId: event.toolCallId,
                toolName: event.toolName,
                ...(summary !== undefined ? { summary } : {}),
              });
              return;
            }
            if (event.type === "tool_execution_end") {
              emitActivity({
                kind: "tool_end",
                toolCallId: event.toolCallId,
                toolName: event.toolName,
                isError: Boolean(event.isError),
              });
              return;
            }
            if (event.type === "message_start") {
              streamedAssistantText = "";
              return;
            }
            if (event.type === "message_update") {
              let rawText = extractMessageText(
                (event as { message?: unknown }).message,
              );
              if (rawText === undefined) {
                const sub = (
                  event as {
                    assistantMessageEvent?: {
                      type?: string;
                      delta?: unknown;
                      content?: unknown;
                    };
                  }
                ).assistantMessageEvent;
                if (
                  sub?.type === "text_delta" &&
                  typeof sub.delta === "string"
                ) {
                  streamedAssistantText += sub.delta;
                  rawText = streamedAssistantText;
                } else if (
                  sub?.type === "text_end" &&
                  typeof sub.content === "string"
                ) {
                  streamedAssistantText = sub.content;
                  rawText = streamedAssistantText;
                }
              }
              if (rawText !== undefined) {
                const sanitized = sanitizeTerminalText(rawText, true);
                const preview =
                  sanitized.length > MAX_ASSISTANT_PREVIEW_CHARS
                    ? sanitized.slice(-MAX_ASSISTANT_PREVIEW_CHARS)
                    : sanitized;
                if (preview.length > 0 && preview !== lastPreviewText) {
                  const now = Date.now();
                  if (now - lastPreviewAtMs >= ASSISTANT_PREVIEW_THROTTLE_MS) {
                    lastPreviewAtMs = now;
                    lastPreviewText = preview;
                    emitActivity({
                      kind: "assistant_preview",
                      text: preview,
                    });
                  }
                }
              }
              return;
            }
            if (
              event.type === "message_end" &&
              event.message.role === "assistant"
            ) {
              pendingInput += event.message.usage.input;
              pendingOutput += event.message.usage.output;
              const finalText =
                extractMessageText(event.message) ??
                (streamedAssistantText.length > 0
                  ? streamedAssistantText
                  : undefined);
              if (finalText !== undefined) {
                const sanitized = sanitizeTerminalText(finalText, true);
                const preview =
                  sanitized.length > MAX_ASSISTANT_PREVIEW_CHARS
                    ? sanitized.slice(-MAX_ASSISTANT_PREVIEW_CHARS)
                    : sanitized;
                if (preview.length > 0 && preview !== lastPreviewText) {
                  lastPreviewAtMs = Date.now();
                  lastPreviewText = preview;
                  emitActivity({
                    kind: "assistant_preview",
                    text: preview,
                  });
                }
              }
              return;
            }
            if (event.type !== "turn_end" || event.message.role !== "assistant")
              return;
            streamedAssistantText = "";
            turns += 1;
            confirmedInput += pendingInput;
            confirmedOutput += pendingOutput;
            pendingInput = 0;
            pendingOutput = 0;
            output = session.getLastAssistantText();
            if (event.message.stopReason === "error") {
              failureDiagnostic = {
                phase: "assistant_stop",
                assistant_turn: turns,
                stop_reason: event.message.stopReason,
              };
              try {
                failureCause = event.message.errorMessage;
              } catch {
                failureCause = undefined;
              }
            }
            if (event.message.stopReason === "aborted") aborted = true;
            progress?.(observe());
          });
          if (maxTurns !== undefined && supportsFinishTurn) {
            boundaryAgent.finishTurn = async (turn, signal) => {
              const hostDecision = await hostFinishTurn?.(turn, signal);
              const stopReason = turn.message.stopReason;
              if (
                stopReason !== "error" &&
                stopReason !== "aborted" &&
                turns + 1 >= maxTurns
              ) {
                maxTurnsReached = true;
                return { action: "end" };
              }
              return hostDecision;
            };
          } else if (maxTurns !== undefined) {
            boundaryAgent.shouldStopAfterTurn = () => {
              if (turns >= maxTurns) {
                maxTurnsReached = true;
                return true;
              }
              return false;
            };
          }

          try {
            await session.prompt(prompt, {
              expandPromptTemplates: false,
              source: "extension",
            });
          } catch (error) {
            if (failureDiagnostic === undefined) {
              failureDiagnostic = { phase: "prompt_throw" };
              failureCause = error;
            }
          } finally {
            unsubscribe();
          }
          return {
            ...observe(),
            ...(failureDiagnostic !== undefined
              ? {
                  error: {
                    code: ASSISTANT_ERROR.code,
                    message: failureMessage(
                      ASSISTANT_ERROR.message,
                      failureCause,
                      failureDiagnostic.phase === "assistant_stop"
                        ? "assistant_stop"
                        : "unknown",
                    ),
                    diagnostic: failureDiagnostic,
                  },
                }
              : {}),
            ...(failureDiagnostic?.phase === "assistant_stop" &&
            typeof failureCause === "string"
              ? { providerErrorMessage: failureCause }
              : {}),
            ...(aborted ? { aborted: true } : {}),
            ...(maxTurnsReached ? { maxTurnsReached: true } : {}),
          };
        },
        async configure(configuration): Promise<void> {
          if (configuration.model !== undefined) {
            await session.setModel(configuration.model);
          }
          if (configuration.thinking !== undefined) {
            session.setThinkingLevel(configuration.thinking);
          }
        },
        async steer(prompt): Promise<void> {
          await session.steer(prompt.trim());
        },
        async abort(): Promise<void> {
          await session.abort();
        },
        dispose(): void {
          session.dispose();
        },
      };
    },
  };
}
