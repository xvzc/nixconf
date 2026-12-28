# libvirt/KVM host with VM guests and the libvirt networks they use, defined
# here. A guest boots either an official VM image (`image`, ./images.nix),
# provisioned on its first boot from a cloud-init (NoCloud) seed, or an image of
# a NixOS configuration in this flake (`flake`). A Windows `image` is an
# installation ISO instead, installed unattended on the guest's first start
# (./windows).
#
# A switch defines the networks and the guests, and creates an `image` guest's
# disk when it has none; a `flake` guest's disk is built by `vm-guest` when it
# first starts the guest. A switch never starts or stops a guest, and leaves
# other libvirt objects alone. Use `vm-guest` to run the guests: see
# ./vm-guest.nix.
{
  config,
  lib,
  ctx,
  ...
}:
assert ctx.isLinux;
let
  cfg = config.modules.virt.libvirt;
  images = import ./images.nix;

  # A libvirt network. libvirt creates its bridge when it starts the network.
  networkType = lib.types.submodule {
    options = {
      bridge = lib.mkOption {
        type = lib.types.str;
        example = "virbr1";
        description = "Name of the bridge libvirt creates for the network.";
      };
      forward = lib.mkOption {
        type = with lib.types; nullOr (enum [ "nat" ]);
        default = null;
        description = "`nat`: guests reach out through NAT to the host's uplink. null: none, and guests get no default route from it.";
      };
      address = lib.mkOption {
        type = with lib.types; nullOr (strMatching "[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+/[0-9]+");
        default = null;
        example = "10.111.0.1/24";
        description = "The host's IPv4 address on the bridge, with the prefix length; libvirt's dnsmasq serves DHCP and DNS there. null: a bare bridge, without either, and no host address.";
      };
      dhcpRange = lib.mkOption {
        type = with lib.types; nullOr (strMatching "[0-9.]+-[0-9.]+");
        default = null;
        example = "10.111.0.100-10.111.0.200";
        description = "Addresses DHCP hands out to guests without a fixed one, as `start-end`. null: DHCP answers only the guests' fixed addresses.";
      };
    };
  };

  interfaceType = lib.types.submodule {
    options = {
      network = lib.mkOption {
        type = lib.types.str;
        description = "Name of the network in `networks`.";
      };
      ip = lib.mkOption {
        type = with lib.types; nullOr str;
        default = null;
        description = "Fixed address, assigned by the network's DHCP. Only on a network with an `address`. An `image` guest sets it statically on a network without `forward` instead, so that network gives it neither a default route nor DNS.";
      };
    };
  };

  fileType = lib.types.submodule {
    options = {
      content = lib.mkOption {
        type = lib.types.str;
        description = "The file's content.";
      };
      permissions = lib.mkOption {
        type = lib.types.strMatching "0[0-7]{3}";
        default = "0644";
        description = "The file's mode, in octal. The owner is root.";
      };
    };
  };

  guestType = lib.types.submodule (
    { name, config, ... }:
    {
      options = {
        image = lib.mkOption {
          type = with lib.types; nullOr str;
          default = null;
          example = "freebsd-15.1";
          description = "An image in ./images.nix, for `arch`, downloaded and set up on the first boot by its cloud-init seed (`packages`, `firstBoot`); a `windows` one is installed unattended instead, and set up by ./windows/setup.ps1. Set this or `flake`.";
        };
        flake = lib.mkOption {
          type = with lib.types; nullOr str;
          default = null;
          example = "nixos-vm-01";
          description = "A `nixosConfigurations` entry of this flake: `vm-guest` builds its qemu image when it creates the disk. Set this or `image`.";
        };
        arch = lib.mkOption {
          type = lib.types.enum [ "x86_64" ];
          default = "x86_64";
          description = "CPU architecture: of the domain, and of the image in ./images.nix. A `flake` guest's must match its configuration's system.";
        };
        cpu = lib.mkOption {
          type = lib.types.ints.positive;
          default = 2;
          description = "Number of vCPUs.";
        };
        memory = lib.mkOption {
          type = lib.types.ints.positive;
          default = 4;
          description = "Memory in GiB.";
        };
        disk = lib.mkOption {
          type = lib.types.ints.positive;
          default = 20;
          description = "Disk size in GiB, applied when the disk is created.";
        };
        interfaces = lib.mkOption {
          type = lib.types.listOf interfaceType;
          description = "Network interfaces, in this order (libvirt gives them PCI slots in it). Each one's MAC comes from the guest's and the network's name. An `image` guest's seed names each one after its network.";
        };
        sshAddress = lib.mkOption {
          type = lib.types.str;
          default =
            let
              ips = lib.filter (ip: ip != null) (map (i: i.ip) config.interfaces);
            in
            if ips == [ ] then
              throw "modules.virt.libvirt.guests.${name}: no interface has an ip; set sshAddress"
            else
              lib.head ips;
          defaultText = "the first interface's ip";
          description = "Address `ssh <guest>` and `vm-guest` use.";
        };
        dependsOn = lib.mkOption {
          type = with lib.types; listOf str;
          default = [ ];
          example = [ "nixos-vm-01" ];
          description = "Guests `vm-guest up` and `vm-guest ssh` start first, waiting for their ssh.";
        };
        user = lib.mkOption {
          type = lib.types.str;
          default = ctx.user;
          description = "Login user, in group wheel, with passwordless sudo.";
        };
        authorizedKeys = lib.mkOption {
          type = with lib.types; listOf str;
          default = [ ];
          description = "SSH public keys for `user`.";
        };
        packages = lib.mkOption {
          type = with lib.types; listOf str;
          default = [ ];
          description = "`image` guests: extra packages the seed installs on the first boot (sudo is always).";
        };
        firstBoot = lib.mkOption {
          type = with lib.types; listOf str;
          default = [ ];
          description = "`image` guests: shell commands the seed runs once, at the end of the first boot.";
        };
        files = lib.mkOption {
          type = lib.types.attrsOf fileType;
          default = { };
          example = {
            "/usr/local/etc/motd.local".content = "Hello\n";
          };
          description = "`image` guests: files the seed writes on the first boot, by absolute path, after `packages` are installed and before `firstBoot` runs. Their directory must exist by then: the seed creates none.";
        };
      };
    }
  );
in
{
  imports = [
    ./host.nix
    ./guests.nix
    ./vm-guest.nix
  ];

  options.modules.virt.libvirt = {
    enable = lib.mkEnableOption "the libvirt/KVM host and its guests";

    networks = lib.mkOption {
      type = lib.types.attrsOf networkType;
      default = { };
      description = "libvirt networks, by name.";
    };

    stateDir = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/libvirt/nix-vm";
      internal = true;
      description = "Guest disks and applied definitions. Group libvirtd may write, so `vm-guest reinstall` needs no root.";
    };

    guests = lib.mkOption {
      type = lib.types.attrsOf guestType;
      default = { };
      description = "VM guests, by name (also their hostname).";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = lib.concatLists (
      lib.mapAttrsToList (
        name: g:
        let
          opt = "modules.virt.libvirt.guests.${name}";
          windows = g.image != null && (images.${g.image}.${g.arch}.kind or null) == "windows";
          unknown = lib.filter (d: !(cfg.guests ? ${d})) g.dependsOn;
          missing = lib.filter (i: !(cfg.networks ? ${i.network})) g.interfaces;
          noDhcp = lib.filter (
            i: i.ip != null && cfg.networks ? ${i.network} && cfg.networks.${i.network}.address == null
          ) g.interfaces;
        in
        [
          {
            assertion = (g.image == null) != (g.flake == null);
            message = "${opt}: set one of image and flake.";
          }
          {
            assertion = g.image == null || images ? ${g.image}.${g.arch};
            message = "${opt}.image: no ${toString g.image} for ${g.arch} in images.nix.";
          }
          {
            assertion = missing == [ ];
            message = "${opt}.interfaces: no such networks: ${toString (map (i: i.network) missing)}.";
          }
          {
            assertion = noDhcp == [ ];
            message = "${opt}.interfaces: ip set on networks without an address (no DHCP): ${
              toString (map (i: i.network) noDhcp)
            }.";
          }
          {
            assertion = unknown == [ ];
            message = "${opt}.dependsOn: no such guests: ${toString unknown}.";
          }
          {
            assertion = g.flake == null || (g.firstBoot == [ ] && g.packages == [ ] && g.files == { });
            message = "${opt}: firstBoot, packages and files go in an image's seed; configure a flake guest in its host file.";
          }
          {
            assertion = !windows || (g.firstBoot == [ ] && g.packages == [ ] && g.files == { });
            message = "${opt}: a Windows guest has no seed for firstBoot, packages and files; it is set up by ./windows/setup.ps1.";
          }
          {
            # Its NetBIOS name.
            assertion = !windows || builtins.match "[A-Za-z0-9-]{1,15}" name != null;
            message = "${opt}: a Windows guest's name is its computer name: at most 15 letters, digits and hyphens.";
          }
          {
            assertion = !windows || g.authorizedKeys != [ ];
            message = "${opt}.authorizedKeys: a Windows guest is reached by ssh key only.";
          }
        ]
      ) cfg.guests
    );

    # `ssh <guest>` here, as its first authorized key. Other machines that
    # reach a guest list it themselves (through this one, with proxyJump).
    hm.users.default.programs.ssh.settings = lib.mapAttrs (
      _: g:
      lib.mapAttrs (_: lib.mkDefault) {
        hostname = g.sshAddress;
        inherit (g) user;
        forwardAgent = true;
        identitiesOnly = true;
        identityFile = builtins.toFile "key.pub" (lib.head g.authorizedKeys);
        # `vm-guest reinstall` makes a new host key: never remember one.
        StrictHostKeyChecking = "no";
        UserKnownHostsFile = "/dev/null";
        LogLevel = "ERROR";
      }
    ) (lib.filterAttrs (_: g: g.authorizedKeys != [ ]) cfg.guests);
  };
}
