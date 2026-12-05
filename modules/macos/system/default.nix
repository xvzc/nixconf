# Every Darwin host imports this (lib/mk-system.nix).
{ lib, ... }:
{
  imports = [
    ./networking.nix
    ./system-preferences.nix
    ./users.nix
    ./window-managers.nix
  ];

  options.modules.system.preferences.enable =
    lib.mkEnableOption "the macOS system preferences in ./system-preferences.nix"
    // {
      default = true;
    };
}
