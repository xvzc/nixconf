{ ctx, ... }:
assert ctx.isDarwin;
# yabai with skhd and borders. Its packages, the cleanup once it is gone and
# the one-window-manager rule are in modules/macos/system/window-managers.nix.
{
  imports = [
    ./yabai.nix
    ./skhd.nix
    ./jankyborders.nix
  ];
}
