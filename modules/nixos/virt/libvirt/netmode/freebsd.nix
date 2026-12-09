# `netmode` for a FreeBSD `image` guest, as entries of its `files`: the command
# (./freebsd.sh) at /usr/local/sbin/netmode, its rc.d script (./freebsd.rc),
# and /etc/resolvconf.conf, so that netmode alone writes /etc/resolv.conf.
#
# The guest has a NIC on each of `networks`: `mgmt`, never touched (reach the
# guest there), `ipv4` (DHCP, default route and `dns4`) and `ipv6` (RA, default
# route; `dns6`). netmode finds them by MAC.
#
# `netmode setup` configures rc.conf for it, once: run it from `firstBoot`,
# then `service netmode start`.
{
  lib,
  guest,
  networks,
  dns4,
  dns6,
}:
let
  inherit (import ../lib.nix { inherit lib; }) macOn;
  placeholders = {
    inherit (networks) mgmt ipv4 ipv6;
    mgmt_mac = macOn guest networks.mgmt;
    ipv4_mac = macOn guest networks.ipv4;
    ipv6_mac = macOn guest networks.ipv6;
    inherit dns4 dns6;
  };
  render = lib.replaceStrings (map (p: "@${p}@") (lib.attrNames placeholders)) (
    lib.attrValues placeholders
  );
in
{
  "/usr/local/sbin/netmode" = {
    content = render (builtins.readFile ./freebsd.sh);
    permissions = "0755";
  };
  "/usr/local/etc/rc.d/netmode" = {
    content = builtins.readFile ./freebsd.rc;
    permissions = "0755";
  };
  # resolvconf(8) still records what dhclient and rtsold learn, but leaves
  # /etc/resolv.conf alone.
  "/etc/resolvconf.conf".content = ''
    resolvconf=NO
  '';
}
