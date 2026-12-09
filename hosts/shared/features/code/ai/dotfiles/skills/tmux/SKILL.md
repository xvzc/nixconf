---
name: tmux
description: Use before running any tmux command while `$TMUX` is set, such as creating, driving, reading, or killing panes and windows, running programs to drive or watch, such as TUIs, REPLs, or servers, for testing or debugging, or showing code to the user. For the main agent only; subagents do not use tmux.
---

# Using tmux

This skill is for the main agent, the one that talks to the user. A subagent
does not use tmux: if you are running as a subagent, do not follow it, and
return the need for tmux in your report instead.

## Scope

Your own pane is `$TMUX_PANE`. Your work session is the session it is in; find
its name with `tmux display -p -t "$TMUX_PANE" '#{session_name}'`. Split your own
pane, or create a new window there.

Act only within your work session and on your own pane. Do not create, change,
or read panes, windows, or options in other sessions.

Target the work session by exact name with `=`, such as `-t "=<name>"`; without
`=`, tmux also matches a session whose name only starts with `<name>`. Name the
session when you talk to the user, and use pane IDs you created as targets
after that. Without `-t`, tmux targets the user's current client, which can be
a different session.

## Ownership

- Touch only your own pane and the panes and windows you created, which carry
  `@agent`. Do not send keys to, capture, resize, move, or kill any other
  pane or window, unless the user asks you to.
- Listing panes and reading their metadata, such as IDs and `@agent`, is
  allowed so that you can find your own panes.

## Managing Windows and Panes

- `-d` keeps focus where the user has it.
- Always pass the command to run, such as `zsh` or the program you run.
  A session can set `default-command`, and a window or pane created without a
  command runs it instead, which may start another agent.
- The default shell is `zsh`. Use another shell only when the task needs it.
- Tag the pane that each new window or split creates with `@agent`, so you can
  find it again even after the conversation is summarized:

  ```sh
  tmux set-option -p -t "$pane" @agent 1
  tmux lsp -s -t "=<name>" -f '#{@agent}' -F '#{pane_id} #{pane_current_command}'
  ```

### Windows

Create windows in your work session, one per task, such as running programs,
or showing code when your window is already split.

```sh
pane=$(tmux new-window -d -t "=<name>:" -P -F '#{pane_id}' -c "$PWD" zsh)
```

### Panes

Split only your own pane or a window you created: your pane, to show code beside
it, or a window you run programs in, to run one more process in it.

```sh
# Beside your own pane, on the right.
pane=$(tmux split-window -d -h -t "$TMUX_PANE" -P -F '#{pane_id}' -c "$PWD" zsh)
# In a window you run programs in, where $pane is a pane of that window.
pane2=$(tmux split-window -d -t "$pane" -P -F '#{pane_id}' -c "$PWD" zsh)
```

### Closing

Close the windows and panes you created when the task that needed them ends,
unless the user wants to keep them. Check `@agent` before every kill:

```sh
[ "$(tmux display -p -t "$pane" '#{@agent}')" = 1 ] && tmux kill-pane -t "$pane"
[ "$(tmux display -p -t "$pane" '#{@agent}')" = 1 ] && tmux kill-window -t "$pane"
```

`kill-window` closes the window that holds `$pane`, with every pane in it. Use it
only for a window you created; for a pane split from your own, use `kill-pane`,
since its window also holds your own pane.

## Interacting with Panes

### Sending input

Send text and keys with `send-keys`. Key names such as `Enter`, `C-c`, and
`Escape` are sent as keys; add `-l` to send text literally, so that words in it
such as "Enter" are typed as text.

```sh
tmux send-keys -t "$pane" '<command>' Enter
tmux send-keys -t "$pane" -l '<text>'
tmux send-keys -t "$pane" C-c
```

### Reading the screen

`capture-pane -p` prints the visible screen. Add `-e` to keep colors when they
matter, `-J` to join lines the pane wrapped, and `-S -<n>` to include <n> lines
of scrollback above the screen.

```sh
tmux capture-pane -p -J -t "$pane"
tmux capture-pane -p -J -S -200 -t "$pane"
```

To read a pane's output after its command exits, set
`tmux set-option -p -t "$pane" remain-on-exit on` before running it, and kill
the pane after you read the output.

### Waiting for a command

Instead of sleeping, end the command with a signal on a channel of your own,
and wait for it. Run the wait with a timeout, since it blocks until the signal
arrives:

```sh
tmux send-keys -t "$pane" '<command>; tmux wait-for -S <channel>' Enter
tmux wait-for <channel>
```

### Focus

Change focus only to show the user something they asked to see, and tell them
you did. Otherwise, keep focus where it is.

```sh
tmux select-window -t "$pane"
tmux select-pane -t "$pane"
```

## Uses

Combine steps that need no judgment between them, such as starting a server,
waiting for it, and sending a request, into one command, and print only what the
next decision needs. Split them only where a result decides what to do next.

### Running programs

Run programs you need to drive or watch, such as TUIs, REPLs, key bindings, or a
server and its client, in one window you create for the task. This includes
testing, debugging, reproducing a bug, and checking a change by hand. When the
task needs more than one process, split that window into panes, one process per
pane, instead of creating more windows. Drive and read them as Interacting with
Panes describes.

### Showing code

When the user asks to see a location, open it in nvim, such as
`nvim +<line> <file>`, or `nvim -d <a> <b>` for a diff, in a pane you create.
Do not open panes for this unless the user asks.

- If your window has only your pane (`tmux display -p -t "$TMUX_PANE"
  '#{window_panes}'` prints `1`), split it and show the code on the right:

  ```sh
  pane=$(tmux split-window -d -h -t "$TMUX_PANE" -P -F '#{pane_id}' -c "$PWD" nvim +<line> <file>)
  ```

- If your window is already split, show the code in a new window in your work
  session, and focus that window:

  ```sh
  pane=$(tmux new-window -d -t "=<name>:" -P -F '#{pane_id}' -c "$PWD" nvim +<line> <file>)
  tmux select-window -t "$pane"
  ```

When the user asks to open it in the nvim they are using instead, do so without
sending keys. Its server socket is `${TMPDIR}nvim.$USER/*/nvim.<pid>.0`, where
`<pid>` is the nvim process in the user's pane or its `--embed` child. If more
than one nvim runs, ask which one.

```sh
nvim --server "$sock" --remote-expr "execute('edit +<line> <file>')"
```
