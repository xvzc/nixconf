# The Linux guest of nixos-desktop-01's SpoofDPI tests. `netmode` switches it
# between IPv4 only (vmnat), IPv6 only (vmnet6, through nixos-vm-01's NAT64)
# and dual stack; vmnet, for ssh, stays up in every mode.
{ config, pkgs, ... }:
let
  stateDir = "/var/lib/netmode";
  # The resolvers of each mode: libvirt's dnsmasq on vmnat, and nixos-vm-01's
  # DNS64 on vmnet6.
  dns4 = "10.111.1.1";
  dns64 = "2001:db8:64::1";

  netmode = pkgs.writeShellApplication {
    name = "netmode";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.iproute2
      config.systemd.package
    ];
    text = ''
      usage() {
        cat <<'USAGE'
      Usage: netmode <mode>

        ipv4-only  vmnat up, vmnet6 down; DNS from vmnat
        ipv6-only  vmnet6 up, vmnat down; DNS64 from nixos-vm-01
        dual       both up; DNS64 from nixos-vm-01
        status     the mode, links, default routes and resolv.conf

      A mode is kept across reboots. vmnet is never touched.
      USAGE
      }

      mode_file=${stateDir}/mode

      # Atomically, so a resolver never reads a partial file.
      write_resolv_conf() {
        local tmp
        tmp=$(mktemp /etc/.resolv.conf.XXXXXX)
        printf 'nameserver %s\n' "$1" >"$tmp"
        chmod 644 "$tmp"
        mv -f "$tmp" /etc/resolv.conf
      }

      # Waits up to $3 seconds for an IPv$1 default route on link $2.
      wait_default_route() {
        local family=$1 link=$2 timeout=$3 i
        for ((i = 0; i < timeout; i++)); do
          if [ -n "$(ip "-$family" route show default dev "$link")" ]; then
            return 0
          fi
          sleep 1
        done
        echo "netmode: no IPv$family default route on $link after ''${timeout}s" >&2
        return 1
      }

      assert_no_default_route() {
        local family=$1 routes
        routes=$(ip "-$family" route show default)
        if [ -n "$routes" ]; then
          echo "netmode: unexpected IPv$family default route:" >&2
          echo "$routes" >&2
          return 1
        fi
      }

      status() {
        echo "mode: $(cat "$mode_file" 2>/dev/null || echo "unset (dual at boot)")"
        echo
        networkctl --no-pager list vmnat vmnet6
        echo
        echo "IPv4 default routes:"
        ip -4 route show default
        echo "IPv6 default routes:"
        ip -6 route show default
        echo
        echo "/etc/resolv.conf:"
        cat /etc/resolv.conf 2>/dev/null || echo "(none)"
      }

      mode=''${1:-}
      case $mode in
        ipv4-only | ipv6-only | dual) ;;
        status) status; exit ;;
        "" | -h | --help | help) usage; exit ;;
        *) usage >&2; exit 2 ;;
      esac

      if [ "$EUID" -ne 0 ]; then
        echo "netmode: run as root" >&2
        exit 1
      fi

      # The new link comes up before the old one goes down.
      case $mode in
        ipv4-only)
          networkctl up vmnat
          networkctl down vmnet6
          write_resolv_conf ${dns4}
          ;;
        ipv6-only)
          networkctl up vmnet6
          networkctl down vmnat
          write_resolv_conf ${dns64}
          ;;
        dual)
          networkctl up vmnat vmnet6
          write_resolv_conf ${dns64}
          ;;
      esac

      # Kept even if the routes below fail to show: nixos-vm-01 may still be
      # booting.
      mkdir -p ${stateDir}
      echo "$mode" >"$mode_file"

      # IPv6 waits longer: its route comes from nixos-vm-01's RA.
      case $mode in
        ipv4-only)
          wait_default_route 4 vmnat 30
          assert_no_default_route 6
          ;;
        ipv6-only)
          wait_default_route 6 vmnet6 120
          assert_no_default_route 4
          ;;
        dual)
          wait_default_route 4 vmnat 30
          wait_default_route 6 vmnet6 120
          ;;
      esac
      echo "netmode: $mode"
    '';
  };
in
{
  imports = [
    ./shared/nixos.nix
    ./shared/vm.nix
    ./shared/presets/core.nix
  ];

  # ┌────────────┐
  # │ NETWORKING │
  # └────────────┘
  # netmode brings vmnat and vmnet6 up and down, and owns /etc/resolv.conf.
  systemd.network.networks = {
    "10-vmnat".linkConfig = {
      ActivationPolicy = "manual";
      RequiredForOnline = "no";
    };
    "10-vmnet6" = {
      matchConfig.Name = "vmnet6";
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
      if [ -r ${stateDir}/mode ]; then
        mode=$(cat ${stateDir}/mode)
      fi
      exec ${netmode}/bin/netmode "$mode"
    '';
  };

  # ┌──────────┐
  # │ PACKAGES │
  # └──────────┘
  environment.systemPackages = with pkgs; [
    netmode

    curl
    dig
    gcc
    git
    gnumake
    go
    iproute2
    iptables
    libpcap
    mv.tip.devenv
    nftables
    tcpdump
  ];

  # Go's default, set here too: a go.mod that needs a newer Go than nixpkgs'
  # downloads that toolchain.
  environment.variables.GOTOOLCHAIN = "auto";

  # Toolchains that GOTOOLCHAIN=auto downloads, and what they link internally,
  # expect /lib64/ld-linux-x86-64.so.2, which NixOS only has through nix-ld.
  programs.nix-ld.enable = true;
}
