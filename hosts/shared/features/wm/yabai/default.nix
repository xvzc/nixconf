{ ctx, ... }:
assert ctx.isDarwin;
# yabai with skhd and borders. The app bundles they ran as, the cleanup once
# yabai is gone and the one-window-manager rule were removed with the macOS
# system module; restore them from git history before using this again.
{
  imports = [
    ./yabai.nix
    ./skhd.nix
    ./jankyborders.nix
  ];
}
