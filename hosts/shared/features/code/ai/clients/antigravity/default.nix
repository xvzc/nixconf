{ ... }:
{
  hm.users.default =
    { pkgs, ... }:
    {
      # The package only: ~/.gemini/antigravity-cli (settings, login) stays as agy
      # writes it.
      home.packages = [ pkgs.mv.tip.antigravity-cli ];
    };
}
