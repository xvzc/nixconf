# pi-subagents-minimal

A minimal Pi extension for subagent invocation.

## Installation

```sh
pi install npm:@xvzc/pi-subagents-minimal
```

To use it locally, clone the repository, install dependencies, and register
the package as a Pi extension via its declared `./src/index.ts` entry
according to your Pi setup:

```sh
git clone <repo-url>
cd pi-subagents-minimal
npm install
```

## Quick start

1. Discover enabled roles: call `subagent_list` (takes no parameters).
2. Start work: call `subagent_call` with `type: "new"`, an `agent` name from
   the list, and a `prompt`. `new` and `resume` run in the background and
   return a queued acceptance promptly — do not poll with `subagent_output`.
3. Collect the result: when a completion signal names a session, call
   `subagent_output` with that `session_id`. Reads are non-consuming and may
   be repeated.
4. To continue the same session, call `subagent_call` with `type: "resume"`,
   the `session_id`, and the follow-up `prompt`. To intervene in a running
   session immediately, use `type: "steer"` with the `session_id`.
5. While subagents run, continue independent work. Completion notifications are
   pushed when children finish. For summaries only (never full output), call
   `subagent_status`.

## Tools

| Tool              | Purpose                                                                                | Key parameters                                                                                                                                           |
| ----------------- | -------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `subagent_call`   | Start (`new`), continue (`resume`), or immediately steer (`steer`) a subagent session. | `type`, `prompt`; `agent` (required for `new`); `session_id` (required for `resume`/`steer`); optional `model`, `thinking`, `workspaceDir` (`new` only). |
| `subagent_output` | Read the retained full report for one session.                                         | `session_id`.                                                                                                                                            |
| `subagent_list`   | List enabled subagent roles.                                                           | None.                                                                                                                                                    |
| `subagent_status` | Show lifecycle summaries of active and recent sessions.                                | None.                                                                                                                                                    |

Session IDs are 16 lowercase hex digits grouped `8-4-4`. Failures return a
coded `{ error: { code, message } }` envelope.

## Fleet View and `/subagents`

Inspect, steer, and abort subagent sessions interactively without interrupting
the main conversation. Completed sessions clear from Fleet View (and the bottom
picker) on the next user prompt, while remaining inspectable by ID via
`/subagents <session_id>`.

### Commands

| Command                                  | Behavior                                                                                 |
| ---------------------------------------- | ---------------------------------------------------------------------------------------- |
| `/subagents`                             | Open the Fleet View overlay in TUI mode, or print a plain-text summary in non-TUI modes. |
| `/subagents <session_id>`                | Open the Fleet View pre-selected on `<session_id>` (or warn if not found).               |
| `/subagents abort <session_id>`          | Abort an active queued or running subagent session and report the outcome.               |
| `/subagents steer <session_id> <prompt>` | Send a steering prompt to a running subagent session and report the outcome.             |

### Fleet View keybindings

The Fleet View adapts to terminal width: a split Master-Detail layout at
`innerWidth >= 72`, and a single-pane list with `Enter` drill-down below `72`.

| Key(s)                                                    | Action                                                       |
| --------------------------------------------------------- | ------------------------------------------------------------ |
| `↑` / `↓`, `k` / `j`, `tui.select.up` / `tui.select.down` | Move session selection                                       |
| `Enter`, `z`                                              | Toggle Detail Zoom (wide) or drill down into detail (narrow) |
| `Tab`, `1`, `2`                                           | Switch between `Output` and `Activity` detail tabs           |
| `Shift+K` / `Shift+J`                                     | Scroll detail pane up / down by one line                     |
| `PgUp` / `PgDn`, `g` / `G`                                | Page scroll or jump to top / bottom of detail pane           |
| `f`                                                       | Toggle live tail follow                                      |
| `s`                                                       | Open inline steer prompt for the selected running session    |
| `x`                                                       | Prompt inline abort confirmation for the selected session    |
| `r`                                                       | Refresh the view immediately                                 |
| `Esc` / `q` / `Ctrl+C`                                    | Back out of modal/zoom/detail or close the overlay           |

### Bottom agent picker

In TUI mode, pressing any `tui.select.up` or `tui.select.down` keybinding
(such as `↑` / `↓`, or `Ctrl+P` / `Ctrl+N` when configured in Pi's
`keybindings.json`) while the chat editor is empty and at least one subagent
session exists opens a compact inline bottom picker:

- `↑` / `↓`, `k` / `j`, or `tui.select.up` / `tui.select.down`: move selection
  across active and recent sessions.
- `Enter`: close the picker and open the Fleet View pre-selected on that
  session.
- `x`: inline abort confirmation (`x` / `y` / `Enter` confirms, `n` / `Esc`
  cancels) for active sessions.
- `Esc` / `q` / `Ctrl+C`: close the picker and return to the chat editor.

## Configuration

Optional JSON file named `pi-subagents-minimal.json`, loaded from two paths
with field-level precedence **defaults < global < project**:

- Global: `<agent-dir>/extensions/pi-subagents-minimal.json`
- Project: `<cwd>/.pi/pi-subagents-minimal.json`

| Field                    | Type    | Default | Bounds / values                                           |
| ------------------------ | ------- | ------- | --------------------------------------------------------- |
| `historyRetentionDays`   | integer | `7`     | `1`–`3650`                                                |
| `maxConcurrentSubagents` | integer | `8`     | `1`–`64`                                                  |
| `injectGuidelines`       | boolean | `true`  | `true` / `false`                                          |
| `agentsWidget`           | boolean | absent  | `true` / `false` (enable/disable the above-editor widget) |
| `defaultModel`           | string  | absent  | non-empty string                                          |
| `defaultThinking`        | string  | absent  | `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` |

Missing files are silent; malformed files, invalid known fields, and unknown
fields are ignored with a warning and never throw. The effective config is
frozen at activation. Example:

```json
{
  "historyRetentionDays": 7,
  "maxConcurrentSubagents": 8,
  "injectGuidelines": true
}
```

## Development

Commands from `package.json`:

```sh
npm install
npm run check   # format:check + lint + typecheck + test
npm test        # vitest run
npm run build   # emits to dist/
```

## Further detail

- Internal design/specification notes: [`.specs/README.md`](.specs/README.md).

## License

MIT — see [LICENSE](LICENSE).
