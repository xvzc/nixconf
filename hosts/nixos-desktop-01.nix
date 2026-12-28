{
  config,
  pkgs,
  lib,
  ctx,
  inputs,
  pub,
  ...
}:
let
  # freebsd-vm-01's netmode.
  netmodeFreebsd = import ../modules/nixos/virt/libvirt/netmode/freebsd.nix;
in
{
  imports = [
    ../modules/wallpaper.nix
    ./shared/nixos.nix
    ./shared/presets/dev.nix
    ./shared/features/wm/hyprland
    ./shared/features/essentials/tailscale
    ../modules/nixos/virt/libvirt
  ];

  config = lib.mkMerge [
    # ┏━━━━━━┓
    # ┃ BOOT ┃
    # ┗━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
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
    # ┏━━━━━━━━━━┓
    # ┃ HARDWARE ┃
    # ┗━━━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # Load the CPU vendor's microcode updates at boot.
    {
      hardware.cpu.amd.updateMicrocode = true;
    }
    # The proprietary-API driver (open kernel modules), with VA-API, and what
    # Wayland compositors need on it.
    {
      environment.sessionVariables = {
        GBM_BACKEND = "nvidia-drm";
        __GLX_VENDOR_LIBRARY_NAME = "nvidia";
        LIBVA_DRIVER_NAME = "nvidia";
        NVD_BACKEND = "direct";
        WLR_NO_HARDWARE_CURSORS = "1";
      };

      environment.systemPackages = [ pkgs.egl-wayland ];

      services.xserver.videoDrivers = [ "nvidia" ];
      hardware = {
        graphics = {
          enable = true;
          extraPackages = [ pkgs.nvidia-vaapi-driver ];
        };

        nvidia = {
          modesetting.enable = true;
          open = true;
          package = config.boot.kernelPackages.nvidiaPackages.beta;
          nvidiaSettings = true;
          powerManagement.enable = true;
        };
      };
    }
    # ┏━━━━━━━━━━━━┓
    # ┃ NETWORKING ┃
    # ┗━━━━━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # Networking: nftables firewall, and NetworkManager with a DHCP profile for
    # wired ethernet.
    {
      networking = {
        useDHCP = false;
        firewall.enable = true;
        nftables.enable = true;

        networkmanager.enable = true;
        networkmanager.ensureProfiles.profiles = {
          # See `man nmcli`, and "Connection details" in `man nmcli-examples`.
          # `nmcli con up wired` brings it up.
          wired = {
            connection = {
              auto-connect-priority = 1000;
              id = "wired";
              permissions = "";
              type = "ethernet";
            };
            ipv4 = {
              dns-search = "";
              method = "auto";
            };
            ipv6 = {
              addr-gen-mode = "stable-privacy";
              dns-search = "";
              method = "auto";
            };
          };
        };
      };

      users.users.${ctx.user}.extraGroups = [ "networkmanager" ];
    }
    # ┏━━━━━━━┓
    # ┃ AUDIO ┃
    # ┗━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # PipeWire, also serving PulseAudio clients.
    {
      users.users.${ctx.user}.extraGroups = [ "audio" ];
      services.pipewire = {
        enable = true;
        audio.enable = true;
        pulse.enable = true;
      };
    }
    # ┏━━━━━┓
    # ┃ SSH ┃
    # ┗━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    {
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
    # ┏━━━━━━━━━━━━━━━━┓
    # ┃ VIRTUALIZATION ┃
    # ┗━━━━━━━━━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    {
      # SpoofDPI integration tests: IPv4, IPv6-only (NAT64) and dual stack.
      # `ssh <guest>` works here by itself; macbook-air-m2 lists the guests too,
      # with their vmnet address and user.
      modules.virt.libvirt = {
        enable = true;

        networks = {
          # Host-only: the host reaches the guests here. No forward, so no
          # default route for them.
          vmnet = {
            bridge = "virbr1";
            address = "10.111.0.1/24";
          };

          # IPv4 out, through NAT to the uplink.
          vmnat = {
            bridge = "virbr2";
            forward = "nat";
            address = "10.111.1.1/24";
          };

          # IPv6 only, a bare bridge: nixos-vm-01 serves it (RA, DNS64, NAT64).
          vmnet6.bridge = "virbr3";
        };

        guests = {
          # The gateway of vmnet6.
          nixos-vm-01 = {
            flake = "nixos-vm-01";
            cpu = 2;
            memory = 2;
            disk = 10;
            interfaces = [
              {
                network = "vmnet";
                ip = "10.111.0.10";
              }
              {
                network = "vmnat";
                ip = "10.111.1.10";
              }
              { network = "vmnet6"; }
            ];
            user = "nezuko";
            authorizedKeys = [ pub.host.vm-shared.key ];
          };

          # Linux tests.
          nixos-vm-02 = {
            flake = "nixos-vm-02";
            dependsOn = [ "nixos-vm-01" ];
            interfaces = [
              {
                network = "vmnet";
                ip = "10.111.0.11";
              }
              {
                network = "vmnat";
                ip = "10.111.1.11";
              }
              { network = "vmnet6"; }
            ];
            user = "nezuko";
            authorizedKeys = [ pub.host.vm-shared.key ];
          };

          # FreeBSD tests.
          freebsd-vm-01 = {
            image = "freebsd-15.1";
            dependsOn = [ "nixos-vm-01" ];
            interfaces = [
              {
                network = "vmnet";
                ip = "10.111.0.12";
              }
              {
                network = "vmnat";
                ip = "10.111.1.12";
              }
              { network = "vmnet6"; }
            ];
            user = "nezuko";
            authorizedKeys = [ pub.host.vm-shared.key ];
            packages = [
              "go"
              "git"
              "gmake"
              "curl"
              "bind-tools"
              "bash"
            ];
            # `netmode`, as on nixos-vm-02: IPv4 only (vmnat), IPv6 only
            # (vmnet6, through nixos-vm-01's NAT64) or dual stack.
            inherit (netmodeFreebsd) files;
            # SpoofDPI's TUN mode uses a separate FIB. sysctl raises the count now,
            # loader.conf keeps it across reboots (sysrc rejects the dotted name).
            # Then netmode, in its default mode (dual) from now on.
            firstBoot = [
              "echo 'net.fibs=\"4\"' >> /boot/loader.conf"
              "sysctl net.fibs=4"
            ]
            ++ netmodeFreebsd.firstBoot;
          };

          # Windows tests: Windows Server 2025 Core, evaluation (180 days;
          # then `vm-guest reinstall windows-vm-01`). Its first start installs
          # it unattended, which takes about 30 minutes; it then has
          # `netmode`, in dual stack.
          windows-vm-01 = {
            image = "windows-server-2025";
            dependsOn = [ "nixos-vm-01" ];
            disk = 40;
            interfaces = [
              {
                network = "vmnet";
                ip = "10.111.0.13";
              }
              {
                network = "vmnat";
                ip = "10.111.1.13";
              }
              { network = "vmnet6"; }
            ];
            user = "nezuko";
            authorizedKeys = [ pub.host.vm-shared.key ];
          };
        };
      };
    }
    # ┏━━━━━━━━━┓
    # ┃ DESKTOP ┃
    # ┗━━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    {
      modules.wallpaper = "${inputs.assets}/wallpapers/duckgirl-darkmode.jpg";
    }
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    {
      system.stateVersion = "25.05";
      hm.users.default.home.stateVersion = "26.05";
    }
  ];
}
