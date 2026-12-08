{
  lib,
  ctx,
  inputs,
  pub,
  ...
}:
{
  imports = [
    ../modules/wallpaper.nix
    ./shared/darwin.nix
    ./shared/presets/dev.nix
    ./shared/features/essentials/tailscale
    # A window manager, at most one: ./shared/features/wm/{yabai,
    # aerospace,omniwm,amethyst}.
  ];

  config = lib.mkMerge [
    # ┏━━━━━┓
    # ┃ SSH ┃
    # ┗━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # The hosts this machine logs into.
    {
      hm.users.default.programs.ssh.settings = {
        # Reached over Tailscale MagicDNS.
        nixos-desktop-01 = {
          hostname = "nixos-desktop-01.tailb7f463.ts.net";
          user = "mizuki";
          HostKeyAlias = "nixos-desktop-01";
          forwardAgent = true;
          identitiesOnly = true;
          identityFile = pub.host.nixos-desktop-01.file;
          StrictHostKeyChecking = "no";
        };
        # Windows on nixos-desktop-01's machine (dual boot), so the same LAN
        # address: HostKeyAlias keeps its host key apart in known_hosts.
        windows-desktop-01 = {
          hostname = "172.20.0.100";
          user = "anonymous";
          HostKeyAlias = "windows-desktop-01";
          # Password login: offering the agent's keys first uses up the
          # server's MaxAuthTries before the password prompt.
          PubkeyAuthentication = "no";
          PreferredAuthentications = "password,keyboard-interactive";
        };
        # Reached over Tailscale MagicDNS.
        router = {
          hostname = "router.tailb7f463.ts.net";
          user = "root";
          forwardAgent = true;
          identitiesOnly = true;
          identityFile = pub.host.router.file;
          StrictHostKeyChecking = "no";
        };
        # libvirt guest on nixos-desktop-01, with the address and user there.
        freebsd-vm-01 = {
          hostname = "10.111.111.10";
          user = "nezuko";
          proxyJump = "nixos-desktop-01";
          forwardAgent = true;
          identitiesOnly = true;
          identityFile = pub.host.vm-shared.file;
          # `vm-guest reinstall` makes a new host key: never remember one.
          StrictHostKeyChecking = "no";
          UserKnownHostsFile = "/dev/null";
          LogLevel = "ERROR";
        };
      };
    }
    # ┏━━━━━━━━━┓
    # ┃ DESKTOP ┃
    # ┗━━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    {
      modules.wallpaper = "${inputs.assets}/wallpapers/hood-in-rain.jpg";

      system.defaults.dock = {
        persistent-others = lib.mkForce [ ];
        persistent-apps = [
          "/Applications/Nix Apps/Firefox.app" # shared/features/gui/firefox installs it there
          "/Users/${ctx.user}/Applications/Home Manager Apps/WezTerm.app"
          "/Users/${ctx.user}/Applications/Home Manager Apps/Spotify.app"
        ];
      };
    }
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    {
      system.stateVersion = 7;
      hm.users.default.home.stateVersion = "26.05";
    }
  ];
}
