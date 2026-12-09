# The <agent-config-dir> for INSTRUCTION.md: `agents`, a host's deployed Claude Code
# agents dir (`<agent>.md` and claude_agents.json), plus system.md, the global
# instructions. `make agents` builds it and prints its directory.
{ pkgs, agents }:
pkgs.symlinkJoin {
  name = "agents-bundle";
  paths = [
    agents
    (pkgs.linkFarm "system" {
      "system.md" = ../../hosts/shared/features/code/ai/dotfiles/system.md;
    })
  ];
}
