# The gateway of vmnet6, the IPv6 network of nixos-desktop-01's SpoofDPI test
# guests. It routes native IPv6 through a Hurricane Electric 6in4 tunnel
# (tunnelbroker.net, tunnel 1047162), advertises HE's routed /64 on vmnet6
# (radvd), answers DNS with DNS64 for names without an AAAA (unbound), and
# translates 64:ff9b::/96 to IPv4 with stateful NAT64 (Jool), out over vmnat.
#
# The tunnel's IPv4 end at HE is the home's public address, which is dynamic:
# when it changes, update it on tunnelbroker.net. It is not needed here: the
# tunnel leaves from vmnat's private address, through two NATs.
{ pkgs, ... }:
let
  he = {
    # HE's tunnel server.
    server4 = "74.82.46.6";
    # The tunnel's own /64: HE's end and ours.
    server6 = "2001:470:23:923::1";
    client6 = "2001:470:23:923::2/64";
    # Routed to us through the tunnel, for vmnet6.
    routed = "2001:470:24:923::/64";
  };
  # 6in4 adds a 20-byte IPv4 header to a 1500-byte path.
  mtu = 1480;

  # The gateway on vmnet6, also its resolver.
  address = "2001:470:24:923::1";
  # RFC 6052's well-known prefix, shared by DNS64 and NAT64.
  nat64Prefix = "64:ff9b::/96";
in
{
  imports = [
    ./shared/nixos.nix
    ./shared/presets/vm.nix
  ];

  # For looking at what it serves: DNS64 answers and translated traffic.
  environment.systemPackages = with pkgs; [
    dig
    tcpdump
  ];

  # ┌────────────┐
  # │ NETWORKING │
  # └────────────┘
  # vmnat is the IPv4 uplink, with the default route and DNS from its DHCP;
  # he-ipv6 is the IPv6 uplink; vmnet6 has a fixed address and advertises
  # itself.
  services.resolved.enable = true;
  systemd.network = {
    netdevs."20-he-ipv6" = {
      netdevConfig = {
        Name = "he-ipv6";
        Kind = "sit";
        MTUBytes = toString mtu;
      };
      tunnelConfig = {
        # vmnat's DHCP address: the NATs on the way give HE the public one.
        Local = "dhcp4";
        Remote = he.server4;
        TTL = 255;
      };
    };
    networks = {
      "10-vmnat".networkConfig.Tunnel = [ "he-ipv6" ];
      "20-he-ipv6" = {
        matchConfig.Name = "he-ipv6";
        address = [ he.client6 ];
        routes = [ { Gateway = he.server6; } ];
        networkConfig = {
          IPv6AcceptRA = false;
          LinkLocalAddressing = "no";
        };
      };
      "10-vmnet6" = {
        matchConfig.Name = "vmnet6";
        address = [ "${address}/64" ];
        networkConfig = {
          IPv6AcceptRA = false;
          LinkLocalAddressing = "ipv6";
        };
      };
    };
  };

  # Proto 41 crosses libvirt's NAT and the home router's, whose connection
  # tracking forgets an idle flow (generic timeout, about 10 minutes). Traffic
  # every minute keeps it, so replies from HE still find their way in.
  systemd.services.he-keepalive = {
    description = "Keep the HE tunnel's NAT entries alive";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${pkgs.iputils}/bin/ping -6 -c 1 -W 5 ${he.server6}";
    };
  };
  systemd.timers.he-keepalive = {
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "30s";
      OnUnitActiveSec = "60s";
    };
  };

  # IPv6 forwarding, for vmnet6 and NAT64. Jool's NAT64 setup enables IPv4
  # forwarding as well; filterForward keeps the guest from routing anything
  # else between its NICs.
  boot.kernel.sysctl = {
    "net.ipv6.conf.all.forwarding" = 1;
    "net.ipv4.conf.all.forwarding" = 1;
  };
  networking.firewall = {
    filterForward = true;
    # vmnet6's guests have public addresses: they may go out through the
    # tunnel, and only replies (and the ICMPv6 the firewall always allows) come
    # back in. Nothing from the internet starts a connection to them.
    extraForwardRules = ''
      iifname "vmnet6" oifname "he-ipv6" accept
    '';
    interfaces.vmnet6 = {
      allowedTCPPorts = [ 53 ];
      allowedUDPPorts = [ 53 ];
    };
  };

  # ┌──────────────────┐
  # │ RA, DNS64, NAT64 │
  # └──────────────────┘
  services.radvd = {
    enable = true;
    config = ''
      interface vmnet6 {
        AdvSendAdvert on;
        MinRtrAdvInterval 30;
        MaxRtrAdvInterval 100;
        AdvLinkMTU ${toString mtu};
        prefix ${he.routed} {
          AdvOnLink on;
          AdvAutonomous on;
        };
        RDNSS ${address} {
        };
      };
    '';
  };

  # Recursive, for vmnet6 only. A name with an AAAA gets it; one with only an
  # A gets it synthesized into 64:ff9b::/96, reached through NAT64.
  services.unbound = {
    enable = true;
    resolveLocalQueries = false;
    settings.server = {
      interface = [ address ];
      access-control = [ "${he.routed} allow" ];
      module-config = ''"dns64 validator iterator"'';
      dns64-prefix = nat64Prefix;
      do-ip6 = true;
      prefer-ip4 = true;
    };
  };

  # Without pool4, Jool masquerades behind the guest's own IPv4 address.
  networking.jool = {
    enable = true;
    nat64.default.global.pool6 = nat64Prefix;
  };
}
