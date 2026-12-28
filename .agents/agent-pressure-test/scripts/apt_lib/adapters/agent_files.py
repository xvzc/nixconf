"""Reads the agent files of a `make agents CLIENT=pi` bundle."""

import re

from .. import AptError

FRONTMATTER = re.compile(r"\A---\n(.*?)^---\n", re.S | re.M)
# `tools:` with its YAML block list, as `make agents CLIENT=pi` renders it.
TOOLS_KEY = re.compile(r"^tools:[ \t]*(.*)\n((?:[ \t]+-[ \t]+.*\n)*)", re.M)


def read_agent(path):
    """Returns (system prompt, pi tool names); no names means the CLI's default tools."""
    text = path.read_text()
    header = FRONTMATTER.match(text)
    if not header:
        return text.strip(), []
    tools = []
    key = TOOLS_KEY.search(header.group(1))
    if key:
        tools = [line.split("-", 1)[1].strip() for line in key.group(2).splitlines()]
        # Falling back to the default tools would give a restricted agent more of them.
        if key.group(1) or not tools:
            raise AptError(f"{path.name}: tools is not a YAML block list")
    return text[header.end():].strip(), tools
