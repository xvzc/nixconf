# The gateway of vmnet6, the IPv6-only network of nixos-desktop-01's SpoofDPI
# test guests: it advertises the prefix (radvd), answers DNS with DNS64
# (unbound), and translates to IPv4 with stateful NAT64 (Jool), out over vmnat.
{ pkgs, ... }:
let
  prefix = "2001:db8:64::/64";
  address = "2001:db8:64::1";
  # RFC 6052's well-known prefix, shared by DNS64 and NAT64.
  nat64Prefix = "64:ff9b::/96";
in
{
  imports = [
    ./shared/nixos.nix
    ./shared/vm.nix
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
  # vmnet6 has a fixed address and advertises itself.
  services.resolved.enable = true;
  systemd.network.networks."10-vmnet6" = {
    matchConfig.Name = "vmnet6";
    address = [ "${address}/64" ];
    networkConfig = {
      IPv6AcceptRA = false;
      LinkLocalAddressing = "ipv6";
    };
  };

  # IPv6 forwarding, for radvd and NAT64. Jool's NAT64 setup enables IPv4
  # forwarding as well; filterForward keeps the guest from routing between its
  # NICs.
  boot.kernel.sysctl = {
    "net.ipv6.conf.all.forwarding" = 1;
    "net.ipv4.conf.all.forwarding" = 1;
  };
  networking.firewall = {
    filterForward = true;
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
        AdvLinkMTU 1500;
        prefix ${prefix} {
          AdvOnLink on;
          AdvAutonomous on;
        };
        RDNSS ${address} {
        };
      };
    '';
  };

  # Recursive, for vmnet6 only. Every AAAA answer is synthesized, so clients
  # always reach IPv4 through NAT64.
  services.unbound = {
    enable = true;
    resolveLocalQueries = false;
    settings.server = {
      interface = [ address ];
      access-control = [ "${prefix} allow" ];
      module-config = ''"dns64 validator iterator"'';
      dns64-prefix = nat64Prefix;
      dns64-synthall = true;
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
