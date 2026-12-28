{ lib, pkgs, ... }:
let
  # Failures of the renderer's frontmatter tests (lib/tests); empty when they pass.
  frontmatterFailures = import ./lib/tests/from-frontmatter.nix { inherit lib; };
in
{
  imports = [
    ./clients/claude
    ./herdr.nix
    ./t3code.nix
    ./clients/opencode
    ./agent-mesh
    ./clients/pi
    ./clients/antigravity
  ];

  # ┌────────┐
  # │ COMMON │
  # └────────┘
  nixpkgs.overlays = [
    (final: prev: {
      # Ahead of multiverse: the release's own manifest (checksums of the
      # compressed binaries), from
      # https://downloads.claude.ai/claude-code-releases/<version>/manifest.zst.json.
      # Drop the override once mv.latest has this version.
      claude-code = final.mv.latest.claude-code.override {
        manifest = lib.importJSON ./clients/claude/claude-code-manifest.zst.json;
      };
      opencode = final.mv.tip.opencode;
    })
  ];

  # Run the frontmatter tests on every evaluation of a host that uses this feature.
  assertions = [
    {
      assertion = frontmatterFailures == [ ];
      message = "from-frontmatter tests failed: ${
        lib.concatMapStringsSep ", " (f: f.name) frontmatterFailures
      }";
    }
  ];

  hm.users.default.home.packages = [
    # Renders Mermaid diagrams as text, for agents to draw and check them.
    pkgs.mermaid-ascii
  ];
}
