{ lib, pkgs, ... }:
let
  # Failures of the renderer's frontmatter tests (lib/tests); empty when they pass.
  frontmatterFailures = import ./lib/tests/from-frontmatter.nix { inherit lib; };
in
{
  imports = [
    ./clients/claude
    ./herdr.nix
    ./clients/opencode
    ./agent-mesh
    ./clients/pi
  ];

  # ┌────────┐
  # │ COMMON │
  # └────────┘
  nixpkgs.overlays = [
    (final: prev: {
      claude-code = final.mv.latest.claude-code;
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
