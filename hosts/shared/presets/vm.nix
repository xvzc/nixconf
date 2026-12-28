# Every NixOS guest of modules/nixos/virt/libvirt: booted from its
# `system.build.images.qemu` image, reached over ssh on vmnet, and switched
# with `nbs <guest>`.
{
  config,
  lib,
  modulesPath,
  ctx,
  pub,
  ...
}:
let
  inherit (import ../../../modules/nixos/virt/libvirt/lib.nix { inherit lib; }) mkMac;

  # The guest's NICs, each named after its libvirt network.
  networks = [
    "vmnet"
    "vmnat"
    "vmnet6"
  ];
in
{
  imports = [
    (modulesPath + "/profiles/qemu-guest.nix")
    ../features/utils/devenv
  ];

  # ┌──────┐
  # │ BOOT │
  # └──────┘
  # The qemu image sets the bootloader and root filesystem only in its own
  # variant of this configuration; the system `nbs` switches to needs them too.
  boot.loader.grub.devices = [ "/dev/vda" ];
  fileSystems."/" = {
    device = "/dev/disk/by-label/nixos";
    fsType = "ext4";
    autoResize = true;
  };
  boot.growPartition = true;
  # libvirt gives the guest a serial console only.
  boot.kernelParams = [ "console=ttyS0" ];

  # ┌────────────┐
  # │ NETWORKING │
  # └────────────┘
  networking = {
    useNetworkd = true;
    useDHCP = false;
    networkmanager.enable = false;
    firewall.enable = true;
    nftables.enable = true;
  };

  # Each NIC by its MAC, which the host derives from the guest's and the
  # network's name.
  systemd.network.links = lib.listToAttrs (
    map (
      network:
      lib.nameValuePair "10-${network}" {
        matchConfig.MACAddress = mkMac "${config.networking.hostName}:${network}";
        linkConfig.Name = network;
      }
    ) networks
  );

  # IPv4 only, from the host's DHCP reservations.
  systemd.network.networks = {
    # Host-only: never a default route or DNS from it, whatever DHCP offers.
    "10-vmnet" = {
      matchConfig.Name = "vmnet";
      networkConfig = {
        DHCP = "ipv4";
        IPv6AcceptRA = false;
        LinkLocalAddressing = "no";
      };
      dhcpV4Config = {
        UseRoutes = false;
        UseGateway = false;
        UseDNS = false;
      };
    };
    # IPv4 out, through the host's NAT.
    "10-vmnat" = {
      matchConfig.Name = "vmnat";
      networkConfig = {
        DHCP = "ipv4";
        IPv6AcceptRA = false;
        LinkLocalAddressing = "no";
      };
    };
  };

  # ┌─────┐
  # │ SSH │
  # └─────┘
  # Reached from the host on vmnet only; `nbs` needs passwordless sudo.
  services.openssh = {
    enable = true;
    openFirewall = false;
    settings = {
      PermitRootLogin = "no";
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
    };
  };
  networking.firewall.interfaces.vmnet.allowedTCPPorts = config.services.openssh.ports;
  users.users.${ctx.user}.openssh.authorizedKeys.keys = [ pub.host.vm-shared.key ];
  security.sudo.wheelNeedsPassword = false;

  # ┌───────┐
  # │ SHELL │
  # └───────┘
  # The user's shell (../nixos.nix). Home Manager's zsh writes the dotfiles that
  # load its session variables.
  programs.zsh.enable = true;
  hm.users.default.programs.zsh.enable = true;

  # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  system.stateVersion = "26.05";
  hm.users.default.home.stateVersion = "26.05";
}
