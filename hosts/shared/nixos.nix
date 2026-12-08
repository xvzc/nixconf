# Every NixOS host: named after the host, and its user (ctx.user).
{ ctx, pkgs, ... }:
{
  networking.hostName = ctx.host;

  # The host's user. Groups come from the settings that need them, and ssh keys
  # from the host.
  users.users.${ctx.user} = {
    isNormalUser = true;
    shell = pkgs.zsh;
    extraGroups = [ "wheel" ];
  };
}
