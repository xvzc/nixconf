{
  pkgs,
  lib,
  ctx,
  pub,
  ...
}:
{
  imports = [
    ./shared/presets/dev.nix
    ./shared/features/wm/hyprland
    ./shared/features/essentials/tailscale
    ../modules/nixos/virt/libvirt
  ];

  config = lib.mkMerge [
    # ┏━━━━━━━━┓
    # ┃ SYSTEM ┃
    # ┗━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    {
      boot.kernelPackages = pkgs.linuxPackages;
      boot.kernelParams = [
        "console=tty3"
      ];

      boot = {
        loader = {
          efi = {
            canTouchEfiVariables = true;
          };
          grub = {
            enable = true;
            default = 0;
            efiSupport = true;
            configurationLimit = 5;
            useOSProber = true;
            devices = [ "nodev" ];
            gfxmodeEfi = "1024x768x32";
            theme = "${pkgs.kdePackages.breeze-grub}/grub/themes/breeze";
            splashImage = null;
          };
        };
      };
    }
    # ┏━━━━━━━━━━━━━━━━┓
    # ┃ MODULE OPTIONS ┃
    # ┗━━━━━━━━━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    {

      modules.system = {
        hardware = {
          cpu = "amd";
          gpu = "nvidia";
        };
        audio = "pipewire";
      };

      # SpoofDPI integration tests on FreeBSD. `ssh freebsd-vm-01` works here
      # by itself; macbook-air-m2 lists it too, with this address and user.
      modules.virt.libvirt = {
        enable = true;
        # libvirt's own default network.
        bridges = [ "virbr0" ];
        guests.freebsd-vm-01 = {
          os = "freebsd";
          version = "15.1";
          ip = "10.111.111.10";
          user = "nezuko";
          authorizedKeys = [ pub.host.vm-shared.key ];
          # SpoofDPI's TUN mode uses a separate FIB. sysctl raises the count now,
          # loader.conf keeps it across reboots (sysrc rejects the dotted name).
          firstBoot = [
            "echo 'net.fibs=\"4\"' >> /boot/loader.conf"
            "sysctl net.fibs=4"
          ];
        };
      };

      # OpenSSH server, logged into with its key from pub.nix; sudo over ssh
      # takes the forwarded agent, local sudo keeps the password.
      services.openssh = {
        enable = true;
        settings = {
          PermitRootLogin = "no";
          PasswordAuthentication = false;
          # Otherwise PAM still prompts for the password.
          KbdInteractiveAuthentication = false;
        };
      };
      users.users.${ctx.user}.openssh.authorizedKeys.keys = [ pub.host.nixos-desktop-01.key ];
      security.pam.sshAgentAuth.enable = true;
      security.pam.services.sudo.sshAgentAuth = true;

      hm.users.default.programs.ssh.settings = {
        # Reached over Tailscale MagicDNS.
        router = {
          hostname = "router.tailb7f463.ts.net";
          user = "root";
          forwardAgent = true;
          identitiesOnly = true;
          identityFile = pub.host.router.file;
          StrictHostKeyChecking = "no";
        };
      };
    }
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    {
      system.stateVersion = "25.05";
      hm.users.default.home.stateVersion = "26.05";
    }
  ];
}
