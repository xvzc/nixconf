#!/usr/bin/env python3
"""PreToolUse hook of an Antigravity CLI run: lets the agent call only its allowed tools.

Usage: antigravity_gate.py <tool,tool,...> [--search-commands-only]

A hook refusal lets the run go on, while a refused permission ends a headless turn. agy
runs the tool call when a hook fails, so every failure here is printed as a refusal.
"""

import json
import shlex
import sys

SEARCH_COMMANDS = ("ls", "grep", "find")
# find actions that run a program or change files.
FIND_ACTIONS = ("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls")


def is_search_command(command):
    """True for one ls, grep or find call without shell operators or substitutions."""
    if "\n" in command or "`" in command or "$(" in command:
        return False
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    words = list(lexer)
    if not words or words[0] not in SEARCH_COMMANDS:
        return False
    if any(set(word) <= set(lexer.punctuation_chars) for word in words):
        return False
    return words[0] != "find" or not set(words) & set(FIND_ACTIONS)


def refusal(call, allowed_tools, search_commands_only):
    """Returns why the tool call is refused, or None."""
    name = call["name"]
    if name not in allowed_tools:
        return f"{name} is not one of this agent's tools"
    if search_commands_only and name == "run_command" and not is_search_command(call["args"]["CommandLine"]):
        return "only a single ls, grep or find command, without pipes or redirects, can be run"
    return None


def main():
    try:
        allowed_tools = sys.argv[1].split(",")
        reason = refusal(json.load(sys.stdin)["toolCall"], allowed_tools,
                         "--search-commands-only" in sys.argv[2:])
    except Exception as e:  # any failure must refuse, see the module docstring
        reason = f"the tool gate failed: {e!r}"
    print(json.dumps({"decision": "deny", "reason": reason} if reason else {"decision": "allow"}))


if __name__ == "__main__":
    main()
