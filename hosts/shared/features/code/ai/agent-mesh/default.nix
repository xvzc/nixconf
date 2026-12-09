# agent-mesh: shares agent sessions' state (busy/idle/waiting) and messages
# between devices. The Claude Code plugin (./plugins/claude) writes this
# device's agents as files; the daemon (./daemon, protocol v1 in PROTOCOL.md)
# relays them through the MQTT broker on the router and writes the other
# devices' records beside them, in ~/.cache/agent-mesh/.
#
# The broker (mosquitto on OpenWrt, reached over Tailscale) is set up by hand:
# mosquitto listens on localhost:1883, and Tailscale Serve exposes it to the
# tailnet. If daemons log "could not connect to the broker" while the router is
# up, check `tailscale serve status` on the router, and if it is empty, run:
#
#   tailscale serve --bg --tcp 1883 tcp://localhost:1883
{
  ctx,
  lib,
  ...
}:
let
  broker = "router.tailb7f463.ts.net";
in
{
  hm.users.default =
    { config, pkgs, ... }:
    let
      env = {
        AGENT_MESH_DEVICE = ctx.host;
        AGENT_MESH_BROKER = broker;
        AGENT_MESH_DIR = "${config.xdg.cacheHome}/agent-mesh";
      };

      daemon = pkgs.callPackage ./daemon/package.nix { };
    in
    lib.mkMerge [
      {
        home.packages = [
          # mosquitto_pub and mosquitto_sub, for looking at the broker by hand.
          pkgs.mosquitto
          # The read-only status view (tmux F11), with the daemon's environment.
          (pkgs.writeShellScriptBin "agent-mesh-status" ''
            export AGENT_MESH_DEVICE=${lib.escapeShellArg env.AGENT_MESH_DEVICE}
            export AGENT_MESH_DIR=${lib.escapeShellArg env.AGENT_MESH_DIR}
            exec ${daemon}/bin/agent-mesh-status "$@"
          '')
        ];

        # The plugin reads these from the session's environment.
        programs.claude-code.settings.env = {
          CLAUDE_CODE_PLUGIN_DIRS = "${
            builtins.path {
              path = ./plugins/claude;
              name = "agent-mesh";
            }
          }";
          inherit (env) AGENT_MESH_DEVICE AGENT_MESH_DIR;
        };
      }

      (lib.mkIf ctx.isDarwin {
        launchd.agents.agent-mesh = {
          enable = true;
          config = {
            ProgramArguments = [ (lib.getExe daemon) ];
            EnvironmentVariables = env;
            # Restart only after a failure: a daemon that exits 0 (takeover, or
            # another daemon holds the lock) must stay stopped.
            KeepAlive.SuccessfulExit = false;
            RunAtLoad = true;
            ThrottleInterval = 5;
            StandardErrorPath = "${config.home.homeDirectory}/Library/Logs/agent-mesh.log";
          };
        };
      })

      (lib.mkIf ctx.isLinux {
        systemd.user.services.agent-mesh = {
          Unit.Description = "Share agent session state between hosts over MQTT";
          Service = {
            ExecStart = lib.getExe daemon;
            Environment = lib.mapAttrsToList (name: value: "${name}=${value}") env;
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
