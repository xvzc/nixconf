# netmode's networks and resolvers, the same for every guest OS. A guest's NICs
# are named after their libvirt network, so the networks name its NICs too.
#
# `script` is ./netmode.sh with them filled in, for ./nixos.nix and
# ./freebsd.nix.
let
  values = {
    # Never touched: the guest is reached there.
    mgmt = "vmnet";
    # IPv4 out (DHCP, default route), and its resolver: libvirt's dnsmasq.
    ipv4 = "vmnat";
    dns4 = "10.111.1.1";
    # IPv6 out (RA, default route), and its resolver: nixos-vm-01's DNS64.
    ipv6 = "vmnet6";
    dns6 = "2001:470:24:923::1";
    # NixOS keeps the mode here; FreeBSD in rc.conf (netmode_mode).
    modeFile = "/var/lib/netmode/mode";
  };
in
values
// {
  script = builtins.replaceStrings (map (n: "@${n}@") (
    builtins.attrNames values
  )) (builtins.attrValues values) (builtins.readFile ./netmode.sh);
}
