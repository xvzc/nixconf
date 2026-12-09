# Renders every agent in ../dotfiles/agents into a directory of the files that
# `artifact` makes from them.
#   mkAgents { inherit lib pkgs; } {
#     artifact = docs: { ... };      # the output files; see below
#     embed = { ... };               # optional; fills <embed:%key%/> placeholders
#     overrides.<name> = {           # optional; only for agents that need a change
#       enable = true;               # optional, default true; false generates nothing
#       frontmatter = { ... };       # optional; replaces or adds frontmatter fields
#     };
#   }
# An override for an agent with no file, and any other attribute, is an error.
#
# Each agent is read from ../dotfiles/agents/<name>.md, in the format render-markdown.nix
# describes, with `name` equal to `<name>`. An embed key that no enabled agent uses is
# an error.
#
# `artifact` takes `docs`, which has for each enabled agent `<name>`:
#   docs.<name> = {
#     text;  # the rendered Markdown file
#     body;  # its body before expansion
#     def;   # its frontmatter fields without `name`, with strings folded as in the
#            # Markdown file, plus `prompt`, the expanded body; string `tools` and
#            # `disallowedTools` become lists
#   };
# and returns the output files as { "<relative path>" = <text>; }.
{ lib, pkgs }:
let
  md = import ./render-markdown.nix { inherit lib; };

  agentsDir = ../dotfiles/agents;

  # Comma-separated tool names as a list.
  toolList = v: if builtins.isString v then map lib.trim (lib.splitString "," v) else v;

  allowedAttrs = [
    "enable"
    "frontmatter"
  ];

  # The agent's entry of `docs`.
  document =
    name: a: embed:
    let
      label = "mkAgents: agent '${name}'";
      doc = md.renderFile {
        inherit label name embed;
        file = "${name}.md";
        source = builtins.readFile (agentsDir + "/${name}.md");
        frontmatter = a.frontmatter or { };
      };
      fields = md.foldAll (removeAttrs doc.front [ "name" ]);
    in
    builtins.seq (md.checkAttrs label allowedAttrs a) {
      inherit (doc) body text;
      def =
        fields
        // lib.mapAttrs (_: toolList) (
          lib.filterAttrs (k: _: k == "tools" || k == "disallowedTools") fields
        )
        // {
          prompt = lib.removePrefix "\n" doc.expanded;
        };
    };
in
{
  artifact,
  embed ? { },
  overrides ? { },
}:
let
  names = map (lib.removeSuffix ".md") (
    builtins.attrNames (
      lib.filterAttrs (f: t: t == "regular" && lib.hasSuffix ".md" f) (builtins.readDir agentsDir)
    )
  );
  missing = builtins.filter (n: !builtins.elem n names) (builtins.attrNames overrides);

  docs = lib.concatMapAttrs (
    name: a:
    lib.optionalAttrs (md.isEnabled "mkAgents: agent '${name}'" a) {
      ${name} = document name a embed;
    }
  ) (lib.genAttrs names (n: overrides.${n} or { }));
in
if missing != [ ] then
  throw "mkAgents: overrides for agents with no ${toString agentsDir}/<name>.md: ${lib.concatStringsSep ", " missing}"
else
  builtins.seq (md.checkEmbedsUsed "mkAgents" embed (map (d: d.body) (builtins.attrValues docs))) (
    pkgs.linkFarm "agents" (
      lib.mapAttrs (path: text: pkgs.writeText (baseNameOf path) text) (artifact docs)
    )
  )
