{
  lib,
  pkgs,
  config,
  ctx,
  ...
}:
# On macOS this runs the open-source tailscaled from nixpkgs as a launchd
# daemon, used through the CLI (`sudo tailscale up` once to log in); it
# conflicts with the Tailscale GUI app. Settings that exist on one platform
# only go under optionalAttrs, as mkIf still checks that the option exists.
{
  config = lib.mkMerge [
    {
      services.tailscale = {
        enable = true;
        # The newest release multiverse indexes, ahead of the pinned nixpkgs.
        package = pkgs.mv.tip.tailscale;
      };
    }

    (lib.optionalAttrs ctx.isLinux {
      # { hm.users.default = ./user.nix; }

      # 1. Enable the service and the firewall
      networking.firewall = {
        # Always allow traffic from your Tailscale network
        trustedInterfaces = [ "tailscale0" ];
        # Allow the Tailscale UDP port through the firewall
        allowedUDPPorts = [ config.services.tailscale.port ];
      };

      # 2. Force tailscaled to use nftables (Critical for clean nftables-only systems)
      # This avoids the "iptables-compat" translation layer issues.
      systemd.services.tailscaled.serviceConfig.Environment = [
        "TS_DEBUG_FIREWALL_MODE=nftables"
      ];

      # 3. Optimization: Prevent systemd from waiting for network online
      # (Optional but recommended for faster boot with VPNs)
      systemd.network.wait-online.enable = true;
      boot.initrd.systemd.network.wait-online.enable = true;
    })
  ];
}
