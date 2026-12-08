# The desktop wallpaper, set per host (hosts/<host>.nix). Home Manager modules
# read it as `osConfig.modules.wallpaper`.
{ lib, ... }:
{
  options.modules.wallpaper = lib.mkOption {
    type = lib.types.nullOr lib.types.path;
    default = null;
    description = "Desktop wallpaper image, or null for none.";
  };
}
