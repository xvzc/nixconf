# The Linux guest of nixos-desktop-01's SpoofDPI tests. `netmode` switches it
# between IPv4 only (vmnat), IPv6 only (vmnet6, through nixos-vm-01's NAT64)
# and dual stack; vmnet, for ssh, stays up in every mode. See
# modules/nixos/virt/libvirt/netmode.
{ pkgs, ... }:
{
  imports = [
    ./shared/nixos.nix
    ./shared/vm.nix
    ./shared/presets/core.nix
    ../modules/nixos/virt/libvirt/netmode/nixos.nix
  ];

  # ┌──────────┐
  # │ PACKAGES │
  # └──────────┘
  environment.systemPackages = with pkgs; [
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
