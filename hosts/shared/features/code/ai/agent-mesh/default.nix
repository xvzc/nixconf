# agent-mesh: shares agent sessions' state (busy/idle/waiting) and messages
# between devices. Client plugins (./plugins/claude, ./plugins/pi) and the
# daemon (./daemon, protocol v1 in PROTOCOL.md) all read their configuration
# from ~/.config/agent-mesh/config.json. The daemon exchanges records directly
# with peer daemons over P2P HTTP on Tailscale (:7788) and writes the other
# devices' records beside them, in ~/.cache/agent-mesh/.
{
  ctx,
  lib,
  ...
}:
let
  tailnet = "tailb7f463.ts.net";
  port = 7788;
  hosts = [
    "macbook-air-m2"
    "nixos-desktop-01"
    "nixos-vm-01"
    "nixos-vm-02"
  ];
  peers = map (h: {
    device = h;
    url = "http://${h}.${tailnet}:${toString port}";
  }) (lib.filter (h: h != ctx.host) hosts);
in
{
  hm.users.default =
    { config, pkgs, ... }:
    let
      daemon = pkgs.callPackage ./daemon/package.nix { };
      configFile = (pkgs.formats.json { }).generate "agent-mesh-config.json" {
        device = ctx.host;
        bind = "0.0.0.0";
        inherit port peers;
        dir = "${config.xdg.cacheHome}/agent-mesh";
        log_level = "INFO";
      };
    in
    lib.mkMerge [
      {
        home.packages = [ daemon ];

        xdg.configFile."agent-mesh/config.json" = {
          source = configFile;
          force = true;
        };

        programs.claude-code.settings.env = {
          CLAUDE_CODE_PLUGIN_DIRS = "${
            builtins.path {
              path = ./plugins/claude;
              name = "agent-mesh";
            }
          }";
        };
      }

      (lib.mkIf ctx.isDarwin {
        launchd.agents.agent-mesh = {
          enable = true;
          config = {
            ProgramArguments = [ (lib.getExe daemon) ];
            # Restart only after a failure: a daemon that exits 0 (another
            # daemon already holds the lock) must stay stopped.
            KeepAlive.SuccessfulExit = false;
            RunAtLoad = true;
            ThrottleInterval = 5;
            StandardErrorPath = "${config.home.homeDirectory}/Library/Logs/agent-mesh.log";
          };
        };
      })

      (lib.mkIf ctx.isLinux {
        systemd.user.services.agent-mesh = {
          Unit.Description = "Share agent session state between hosts over P2P HTTP";
          Service = {
            ExecStart = lib.getExe daemon;
            Restart = "on-failure";
            RestartSec = 5;
          };
          Install.WantedBy = [ "default.target" ];
        };
      })
    ];
}
// lib.optionalAttrs ctx.isLinux {
  # Keep the user's systemd services (the daemon) running with nobody logged
  # in, such as after an ssh session that started tmux has ended.
  users.users.${ctx.user}.linger = true;
}
