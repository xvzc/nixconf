import os from "node:os";
import path from "node:path";
import type {
  ContextUsage,
  ExtensionAPI,
  ExtensionContext,
  Theme,
  ThemeColor,
} from "@earendil-works/pi-coding-agent";
import {
  truncateToWidth,
  visibleWidth,
  type TuiMouseEvent,
  type TuiMouseEventResult,
} from "@earendil-works/pi-tui";

const BAR_WIDTH = 8;
const FILLED_CHAR = "━";
const EMPTY_CHAR = "─";
const TRUNCATION_ELLIPSIS_WIDTH = 3;

const BG_TASKS_STATE_EVENT = "pi-bg-tasks:state";
const BG_TASKS_QUERY_EVENT = "pi-bg-tasks:query";
const BG_TASKS_OPEN_EVENT = "pi-bg-tasks:open";

export type FooterThemeBg = Parameters<Theme["bg"]>[0];

export interface FooterTheme {
  fg(color: ThemeColor, text: string): string;
  bg?(color: FooterThemeBg, text: string): string;
}

export interface FooterModelInfo {
  id: string;
  reasoning?: boolean;
}

export interface HorizontalRange {
  start: number;
  end: number;
}

export interface RenderedFooterLine {
  line: string;
  bgBadgeRange: HorizontalRange | null;
}

export interface RenderFooterLineOptions {
  sessionLabel?: string | null;
  cwd: string;
  homeDir?: string;
  gitBranch?: string | null;
  bgRunningCount?: number;
  bgHovered?: boolean;
  extensionStatuses?: ReadonlyMap<string, string>;
  contextUsage?: ContextUsage;
  model?: FooterModelInfo;
  thinkingLevel?: string;
  theme: FooterTheme;
  width: number;
}

function sanitizeStatusText(text: string): string {
  return text
    .replace(/[\r\n\t]+/g, " ")
    .replace(/ +/g, " ")
    .trim();
}

export function formatDisplayCwd(
  cwd: string,
  homeDir: string = os.homedir(),
): string {
  if (!homeDir) {
    return cwd;
  }

  const resolvedCwd = path.resolve(cwd);
  const resolvedHome = path.resolve(homeDir);
  const relativeToHome = path.relative(resolvedHome, resolvedCwd);

  const isInsideHome =
    relativeToHome === "" ||
    (relativeToHome !== ".." &&
      !relativeToHome.startsWith(`..${path.sep}`) &&
      !path.isAbsolute(relativeToHome));

  if (!isInsideHome) {
    return cwd;
  }

  return relativeToHome === "" ? "~" : `~${path.sep}${relativeToHome}`;
}

export function renderContextBar(
  usage: ContextUsage | undefined,
  theme: FooterTheme,
): string {
  let rawPercent = 0;

  if (typeof usage?.percent === "number" && Number.isFinite(usage.percent)) {
    rawPercent = usage.percent;
  } else if (
    typeof usage?.tokens === "number" &&
    Number.isFinite(usage.tokens) &&
    typeof usage?.contextWindow === "number" &&
    Number.isFinite(usage.contextWindow) &&
    usage.contextWindow > 0
  ) {
    rawPercent = (usage.tokens / usage.contextWindow) * 100;
  }

  const percent = Math.min(100, Math.max(0, rawPercent));
  const filled =
    percent <= 0
      ? 0
      : Math.min(
          BAR_WIDTH,
          Math.max(1, Math.round((percent / 100) * BAR_WIDTH)),
        );
  const empty = BAR_WIDTH - filled;

  const filledColor: ThemeColor =
    percent < 50 ? "success" : percent < 80 ? "warning" : "error";

  const filledPart =
    filled > 0 ? theme.fg(filledColor, FILLED_CHAR.repeat(filled)) : "";
  const emptyPart = empty > 0 ? theme.fg("dim", EMPTY_CHAR.repeat(empty)) : "";

  return `${filledPart}${emptyPart}`;
}

function parseRunningCount(data: unknown): number | null {
  if (typeof data !== "object" || data === null) {
    return null;
  }
  const raw = (data as { runningCount?: unknown }).runningCount;
  if (typeof raw !== "number" || !Number.isFinite(raw)) {
    return null;
  }
  return Math.max(0, Math.floor(raw));
}

export function renderFooterLineWithLayout(
  options: RenderFooterLineOptions,
): RenderedFooterLine {
  const {
    sessionLabel,
    cwd,
    homeDir,
    gitBranch,
    bgRunningCount,
    bgHovered,
    extensionStatuses,
    contextUsage,
    model,
    thinkingLevel,
    theme,
    width,
  } = options;

  if (width <= 0) {
    return { line: "", bgBadgeRange: null };
  }

  const displayCwd = formatDisplayCwd(cwd, homeDir);
  const cleanSession = sessionLabel ? sanitizeStatusText(sessionLabel) : "";
  let baseLeftText = cleanSession
    ? `${cleanSession} · ${displayCwd}`
    : displayCwd;

  if (gitBranch && gitBranch.trim().length > 0) {
    baseLeftText += ` (${gitBranch.trim()})`;
  }

  let left = theme.fg("dim", baseLeftText);
  let rawBadgeRange: HorizontalRange | null = null;

  const runningCount =
    typeof bgRunningCount === "number" && Number.isFinite(bgRunningCount)
      ? Math.floor(bgRunningCount)
      : 0;

  if (runningCount > 0) {
    const separator = " · ";
    const badgeText = `${runningCount} bg`;
    const badgeStart = visibleWidth(baseLeftText) + visibleWidth(separator);
    const badgeEnd = badgeStart + visibleWidth(badgeText);
    rawBadgeRange = { start: badgeStart, end: badgeEnd };

    const fgBadge = theme.fg("accent", badgeText);
    const styledBadge =
      bgHovered && theme.bg ? theme.bg("selectedBg", fgBadge) : fgBadge;
    left += theme.fg("dim", separator) + styledBadge;
  }

  if (extensionStatuses && extensionStatuses.size > 0) {
    const statuses = [...extensionStatuses.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([, value]) => sanitizeStatusText(value))
      .filter((value) => value.length > 0);

    if (statuses.length > 0) {
      left += theme.fg("dim", ` · ${statuses.join(" · ")}`);
    }
  }

  const bar = renderContextBar(contextUsage, theme);
  const modelId = model?.id ?? "no-model";
  const modelLabel =
    model?.reasoning && thinkingLevel && thinkingLevel !== "off"
      ? `${modelId} (${thinkingLevel})`
      : modelId;
  const right = `${bar}${theme.fg("dim", " · ")}${theme.fg("dim", modelLabel)}`;

  const leftWidth = visibleWidth(left);
  const rightWidth = visibleWidth(right);

  if (leftWidth + 1 + rightWidth <= width) {
    const padding = " ".repeat(width - leftWidth - rightWidth);
    return { line: `${left}${padding}${right}`, bgBadgeRange: rawBadgeRange };
  }

  if (rightWidth >= width) {
    return { line: truncateToWidth(right, width), bgBadgeRange: null };
  }

  const maxLeftWidth = width - rightWidth - 1;
  if (maxLeftWidth <= 0) {
    return { line: truncateToWidth(right, width), bgBadgeRange: null };
  }

  const truncatedLeft = truncateToWidth(left, maxLeftWidth);
  const truncatedLeftWidth = visibleWidth(truncatedLeft);
  const keptWidth =
    maxLeftWidth <= TRUNCATION_ELLIPSIS_WIDTH
      ? 0
      : Math.max(0, truncatedLeftWidth - TRUNCATION_ELLIPSIS_WIDTH);

  let bgBadgeRange: HorizontalRange | null = null;
  if (rawBadgeRange !== null) {
    const visibleEnd = Math.min(rawBadgeRange.end, keptWidth);
    if (visibleEnd > rawBadgeRange.start) {
      bgBadgeRange = { start: rawBadgeRange.start, end: visibleEnd };
    }
  }

  const gap = Math.max(1, width - truncatedLeftWidth - rightWidth);
  return {
    line: `${truncatedLeft}${" ".repeat(gap)}${right}`,
    bgBadgeRange,
  };
}

export function renderFooterLine(options: RenderFooterLineOptions): string {
  return renderFooterLineWithLayout(options).line;
}

export default function piFooterExtension(pi: ExtensionAPI): void {
  let enabled = true;

  const installFooter = (ctx: ExtensionContext): void => {
    ctx.ui.setFooter((tui, theme, footerData) => {
      let bgRunningCount = 0;
      let bgHovered = false;
      let bgBadgeRange: HorizontalRange | null = null;

      const unsubBranch = footerData.onBranchChange(() => tui.requestRender());
      const unsubBgState = pi.events.on(BG_TASKS_STATE_EVENT, (data) => {
        const nextCount = parseRunningCount(data);
        if (nextCount === null || nextCount === bgRunningCount) {
          return;
        }
        bgRunningCount = nextCount;
        if (bgRunningCount <= 0) {
          bgHovered = false;
        }
        tui.requestRender();
      });

      pi.events.emit(BG_TASKS_QUERY_EVENT, undefined);

      return {
        dispose(): void {
          unsubBranch();
          unsubBgState();
        },
        invalidate() {},
        handleMouse(event: TuiMouseEvent): TuiMouseEventResult | undefined {
          const isHit =
            bgBadgeRange !== null &&
            event.y === 0 &&
            event.x >= bgBadgeRange.start &&
            event.x < bgBadgeRange.end;

          if (event.type === "move") {
            if (bgHovered !== isHit) {
              bgHovered = isHit;
              return { handled: true, render: true };
            }
            return undefined;
          }

          if (event.type === "press" && event.button === "left" && isHit) {
            return { handled: true, render: false };
          }

          if (event.type === "click" && event.button === "left" && isHit) {
            pi.events.emit(BG_TASKS_OPEN_EVENT, undefined);
            return { handled: true, render: false };
          }

          return undefined;
        },
        render(width: number): string[] {
          const sessionName = ctx.sessionManager?.getSessionName?.()?.trim();
          const sessionId = ctx.sessionManager?.getSessionId?.()?.trim();
          const sessionLabel =
            sessionName || (sessionId ? sessionId.slice(0, 7) : undefined);
          const { line, bgBadgeRange: nextRange } = renderFooterLineWithLayout({
            sessionLabel,
            cwd: ctx.cwd || process.cwd(),
            gitBranch: footerData.getGitBranch(),
            bgRunningCount,
            bgHovered,
            extensionStatuses: footerData.getExtensionStatuses(),
            contextUsage: ctx.getContextUsage?.(),
            model: ctx.model,
            thinkingLevel: pi.getThinkingLevel?.(),
            theme,
            width,
          });
          bgBadgeRange = nextRange;
          return [line];
        },
      };
    });
  };

  pi.on("session_start", (_event, ctx) => {
    void _event;
    if (ctx.hasUI && enabled) {
      installFooter(ctx);
    }
  });

  pi.registerCommand("footer", {
    description:
      "Toggle between the custom 1-line footer and the default footer",
    handler: async (_args, ctx) => {
      void _args;
      enabled = !enabled;
      if (!ctx.hasUI) {
        return;
      }
      if (enabled) {
        installFooter(ctx);
      } else {
        ctx.ui.setFooter(undefined);
      }
    },
  });
}
