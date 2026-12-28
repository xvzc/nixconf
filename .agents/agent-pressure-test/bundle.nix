# The <agent-config-dir> for INSTRUCTION.md: `agents`, a host's deployed Claude Code
# agents dir (`<agent>.md` and claude_agents.json), plus system.md, the global
# instructions. For pi, `agents` is its agents dir (`<agent>.md`) and `leadPrompt`, its
# APPEND_SYSTEM.md, becomes lead.md. `make agents` builds it and prints its directory.
{
  pkgs,
  agents,
  leadPrompt ? null,
}:
pkgs.symlinkJoin {
  name = "agents-bundle";
  paths = [
    agents
    (pkgs.linkFarm "system" (
      {
        "system.md" = ../../hosts/shared/features/code/ai/dotfiles/system.md;
      }
      // pkgs.lib.optionalAttrs (leadPrompt != null) { "lead.md" = leadPrompt; }
    ))
  ];
}
