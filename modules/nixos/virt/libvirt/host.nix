{
  config,
  lib,
  ctx,
  ...
}:
let
  cfg = config.modules.virt.libvirt;
  bridgesOf = pred: lib.mapAttrsToList (_: n: n.bridge) (lib.filterAttrs (_: pred) cfg.networks);
in
lib.mkIf cfg.enable {
  virtualisation.libvirtd.enable = true;
  programs.virt-manager.enable = true;

  users.users.${ctx.user}.extraGroups = [ "libvirtd" ];
  environment.variables.LIBVIRT_DEFAULT_URI = "qemu:///system";

  # setgid, so files made by the service (root) and by `vm-guest` (the user) share
  # the group. Others may traverse: qemu runs as its own user.
  systemd.tmpfiles.rules = [ "d ${cfg.stateDir} 2775 root libvirtd -" ];

  # Guests get DHCP and DNS from libvirt's dnsmasq on the networks with an
  # address,
  # and reach out through NAT on those that forward. A bare bridge is in
  # neither list: the host has no address there.
  networking.firewall.trustedInterfaces = bridgesOf (n: n.address != null);
  networking.nat = {
    enable = true;
    internalInterfaces = bridgesOf (n: n.forward == "nat");
  };

  # A bare bridge gives the host no route for what its guests send, so with
  # br_netfilter loaded (Docker loads it) the reverse-path filter would drop the
  # traffic bridged between them.
  networking.firewall.extraReversePathFilterRules = lib.mkIf config.networking.nftables.enable (
    lib.concatMapStrings (b: ''
      iifname "${b}" accept
    '') (bridgesOf (n: n.address == null))
  );
}
