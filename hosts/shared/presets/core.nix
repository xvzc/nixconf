# Every machine: system basics and the primary user's shell environment.
{ pkgs, ... }:
{
  time.timeZone = "Asia/Seoul";

  environment.systemPackages = with pkgs; [
    btop
    coreutils
    cmake
    curl
    gcc
    gnumake
    gnupg
    home-manager
    htop
    jq
    mv.tip.openssh
    openssl
    unzip
    vim
    wget
    zip

    mv.tip.nodejs
    (pkgs.python313.withPackages (
      ppkgs: with ppkgs; [
        pip
      ]
    ))
  ];

  hm.users.default = {
    home.sessionVariables = {
      NIXOS_SYSTEM = pkgs.stdenv.hostPlatform.system;
      NIXOS_CONFIG = "$HOME/nixconf";
    };

    home.sessionPath = [
      "$HOME/.local/bin"
    ];
  };
}
