# T3 Code: control coding agents (Pi, Claude Code, etc.) from desktop, web, or
# mobile. Installs `t3` (CLI/server) and `t3code-desktop` (app) from nixpkgs,
# and runs `t3 serve` as a background user service so the host is reachable
# remotely. Run `t3 up` once on each host to sign in / pair T3 Connect.
{
  ctx,
  lib,
  ...
}:
{
  hm.users.default =
    { config, pkgs, ... }:
    let
      t3code = pkgs.mv.tip.t3code.override {
        enableCodex = false;
      };
      servicePath = lib.concatStringsSep ":" (
        [
          "${config.home.profileDirectory}/bin"
          "/etc/profiles/per-user/${ctx.user}/bin"
          "/run/current-system/sw/bin"
          "/nix/var/nix/profiles/default/bin"
          "/usr/local/bin"
          "/usr/bin"
          "/bin"
        ]
        ++ lib.optionals ctx.isDarwin [ "/opt/homebrew/bin" ]
      );
    in
    lib.mkMerge [
      {
        home.packages = [ t3code ];
      }

      (lib.mkIf ctx.isDarwin {
        launchd.agents.t3code = {
          enable = true;
          config = {
            ProgramArguments = [
              "${t3code}/bin/t3"
              "serve"
            ];
            EnvironmentVariables = {
              PATH = servicePath;
              SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
              NIX_SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
              NODE_EXTRA_CA_CERTS = "/etc/ssl/cert.pem";
            };
            KeepAlive.SuccessfulExit = false;
            RunAtLoad = true;
            ThrottleInterval = 5;
            StandardOutPath = "${config.home.homeDirectory}/Library/Logs/t3code.log";
            StandardErrorPath = "${config.home.homeDirectory}/Library/Logs/t3code.log";
          };
        };
      })

      (lib.mkIf ctx.isLinux {
        systemd.user.services.t3code = {
          Unit = {
            Description = "T3 Code background server";
            After = [ "network-online.target" ];
          };
          Service = {
            ExecStart = "${t3code}/bin/t3 serve";
            Environment = [ "PATH=${servicePath}" ];
            Restart = "on-failure";
            RestartSec = 5;
          };
          Install.WantedBy = [ "default.target" ];
        };
      })
    ];
}
// lib.optionalAttrs ctx.isLinux {
  users.users.${ctx.user}.linger = true;
}
