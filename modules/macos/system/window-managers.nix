# Window managers. Each is a feature in hosts/shared/features/wm, on
# when a host imports it. This keeps what holds whichever one is on: at most
# one at a time, the user agents of those that are off unloaded, yabai's
# boot-arg dropped once nothing declares it, and the app bundles yabai's tools
# (and aerospace's borders) run as.
{
  lib,
  ctx,
  config,
  ...
}:
let
  agents = config.launchd.user.agents;
  on = {
    yabai = agents ? yabai;
    aerospace = config.services.aerospace.enable;
    omniwm = agents ? omniwm;
    amethyst = agents ? amethyst;
  };

  previewAbi = "-arm64e_preview_abi";
  previewAbiDeclared = lib.elem previewAbi (
    lib.splitString " " (config.system.nvram.variables."boot-args" or "")
  );
in
{
  assertions = [
    {
      assertion = lib.count lib.id (lib.attrValues on) <= 1;
      message = "Only one window manager at a time; on: ${
        lib.concatStringsSep ", " (lib.attrNames (lib.filterAttrs (_: lib.id) on))
      }.";
    }
  ];

  nixpkgs.overlays = [
    (
      final: prev:
      let
        mkMacAppBundle = import ../../../lib/mk-mac-app-bundle.nix { pkgs = final; };
      in
      {
        skhd = mkMacAppBundle {
          package = final.mv.tip.skhd;
          identifier = "local.nix.skhd";
        };
        yabai = mkMacAppBundle {
          package = final.mv.tip.yabai;
          identifier = "local.nix.yabai";
        };
        jankyborders = mkMacAppBundle {
          package = final.mv.tip.jankyborders;
          identifier = "local.nix.borders";
          mainProgram = "borders";
        };
      }
    )
  ];

  # A window manager that is off may still have its user agent from an older
  # generation: nix-darwin only cleans /Library/Launch{Agents,Daemons}, not
  # ~/Library/LaunchAgents, and KeepAlive relaunches the app whenever it is
  # quit. Unload it and remove its plist.
  system.activationScripts.postActivation.text = lib.mkMerge [
    (lib.mkIf (!on.yabai) (
      lib.mkOrder 1200 (
        # sh
        ''
          launchctl bootout "gui/$(id -u ${ctx.user})/org.nixos.skhd" 2>/dev/null ||
            echo "skhd agent not loaded (yabai is disabled); nothing to unload"
          launchctl bootout "gui/$(id -u ${ctx.user})/org.nixos.yabai" 2>/dev/null ||
            echo "yabai agent not loaded (yabai is disabled); nothing to unload"
          rm -f "/Users/${ctx.user}/Library/LaunchAgents/org.nixos.skhd.plist"
          rm -f "/Users/${ctx.user}/Library/LaunchAgents/org.nixos.yabai.plist"
        ''
      )
    ))

    # system.nvram.variables does not unset what it set before, so the
    # -arm64e_preview_abi flag that yabai adds to boot-args stays after yabai
    # is gone. Drop it whenever the configuration no longer declares it in
    # boot-args; any other boot-args are kept. Takes effect on the next boot.
    (lib.mkIf (!previewAbiDeclared) (
      lib.mkOrder 1210 (
        # sh
        ''
          # nvram exits 1 when boot-args is not set.
          boot_args=$({ nvram boot-args 2>/dev/null || true; } | cut -f2-)
          case " $boot_args " in
            *" ${previewAbi} "*)
              # grep exits 1 when the flag was the only boot-arg; the
              # activation script runs with set -e and pipefail.
              rest=$(printf '%s\n' "$boot_args" | tr -s ' ' '\n' | { grep -vx -e '${previewAbi}' -e "" || true; } | paste -sd ' ' -)
              if [ -n "$rest" ]; then
                nvram boot-args="$rest"
              else
                nvram -d boot-args
              fi
              ;;
          esac
        ''
      )
    ))

    (lib.mkIf (!on.aerospace) (
      lib.mkOrder 1200 ''
        launchctl bootout "gui/$(id -u ${ctx.user})/org.nixos.aerospace" 2>/dev/null || true
        rm -f "/Users/${ctx.user}/Library/LaunchAgents/org.nixos.aerospace.plist"
      ''
    ))

    (lib.mkIf (!on.omniwm) (
      lib.mkOrder 1200 ''
        launchctl bootout "gui/$(id -u ${ctx.user})/org.nixos.omniwm" 2>/dev/null || true
        rm -f "/Users/${ctx.user}/Library/LaunchAgents/org.nixos.omniwm.plist"
      ''
    ))

    (lib.mkIf (!on.amethyst) (
      lib.mkOrder 1200 ''
        launchctl bootout "gui/$(id -u ${ctx.user})/org.nixos.amethyst" 2>/dev/null || true
        rm -f "/Users/${ctx.user}/Library/LaunchAgents/org.nixos.amethyst.plist"
      ''
    ))
  ];
}
