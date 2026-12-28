# `netmode` for a NixOS guest of ../ with a NIC on each of ./config.nix's
# networks, named after it (hosts/shared/presets/vm.nix): the command
# (./netmode.sh), and the networkd and resolver settings it needs. The
# persisted mode is applied at boot, dual stack by default.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  netmodeConfig = import ./config.nix;
  inherit (netmodeConfig) ipv4 ipv6 modeFile;

  # POSIX sh, with its own `set -u`: the same script as on FreeBSD.
  netmode = pkgs.writeShellApplication {
    name = "netmode";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.iproute2
      config.systemd.package
    ];
    bashOptions = [ ];
    text = lib.removePrefix "#!/bin/sh\n" netmodeConfig.script;
  };
in
{
  environment.systemPackages = [ netmode ];

  # netmode brings the IPv4 and IPv6 links up and down, and owns
  # /etc/resolv.conf. The IPv4 network's unit comes from
  # hosts/shared/presets/vm.nix.
  systemd.network.networks = {
    "10-${ipv4}".linkConfig = {
      ActivationPolicy = "manual";
      RequiredForOnline = "no";
    };
    "10-${ipv6}" = {
      matchConfig.Name = ipv6;
      linkConfig = {
        ActivationPolicy = "manual";
        RequiredForOnline = "no";
      };
      networkConfig = {
        DHCP = "no";
        IPv6AcceptRA = true;
      };
      ipv6AcceptRAConfig.UseDNS = false;
    };
  };
  # SpoofDPI adds its own routes and routing policy rules.
  systemd.network.config.networkConfig = {
    ManageForeignRoutes = false;
    ManageForeignRoutingPolicyRules = false;
  };
  services.resolved.enable = false;
  networking.resolvconf.enable = false;

  # The persisted mode at boot, dual stack by default. Wanted only, so a
  # failure leaves the boot alone.
  systemd.services.netmode-default = {
    description = "Apply the persisted netmode";
    wants = [ "systemd-networkd.service" ];
    after = [ "systemd-networkd.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig.Type = "oneshot";
    script = ''
      mode=dual
      if [ -r ${modeFile} ]; then
        mode=$(cat ${modeFile})
      fi
      exec ${lib.getExe netmode} "$mode"
    '';
  };
}
