# `netmode` for a FreeBSD `image` guest with a NIC on each of ./config.nix's
# networks, as its `files` and `firstBoot`:
#
# - files: the command (./netmode.sh) at /usr/local/sbin/netmode, its rc.d
#   script (./freebsd.rc), and /etc/resolvconf.conf, so that netmode alone
#   writes /etc/resolv.conf.
# - firstBoot: `netmode setup` configures rc.conf for it, then the default
#   mode (dual) is applied.
let
  netmode = import ./config.nix;
in
{
  files = {
    "/usr/local/sbin/netmode" = {
      content = netmode.script;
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
  };
  firstBoot = [
    "/usr/local/sbin/netmode setup"
    "service netmode start"
  ];
}
