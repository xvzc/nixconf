{
  nixpkgs,
  inputs,
  outputs,
}:
host:
{
  system,
  user,
  ...
}@args:
let
  inherit (nixpkgs) lib;

  isDarwin = lib.elem system lib.platforms.darwin;
  isLinux = lib.elem system lib.platforms.linux;
  # "darwin" or "linux", from the system.
  platform =
    assert lib.assertMsg (isDarwin || isLinux) "${host}: unsupported system ${system}";
    if isDarwin then "darwin" else "linux";

  ctx = {
    inherit
      host
      platform
      isDarwin
      isLinux
      ;
    inherit (args) user;
  };

  platforms = {
    darwin = {
      builder = inputs.nix-darwin.lib.darwinSystem;
      modules = [
        inputs.nix-homebrew.darwinModules.nix-homebrew
        inputs.home-manager.darwinModules.home-manager
      ];
    };

    linux = {
      builder = nixpkgs.lib.nixosSystem;
      modules = [
        inputs.home-manager.nixosModules.home-manager
      ];
    };
  };

  pub = import ../pub.nix;
in
platforms.${platform}.builder {
  inherit system;

  modules = lib.lists.flatten [
    {
      nixpkgs.config.allowUnfree = true;
    }

    platforms.${platform}.modules

    ./hm.nix

    ../config.nix
    ../hosts/${host}.nix
    (builtins.filter builtins.pathExists [
      ../hosts/hardware-configurations/${host}.nix
    ])

    {
      home-manager.extraSpecialArgs = {
        inherit
          ctx
          inputs
          outputs
          pub
          ;
      };
      home-manager.useGlobalPkgs = true;
      home-manager.useUserPackages = true;
      home-manager.users.${user}.home.enableNixpkgsReleaseCheck = false;
    }
  ];

  specialArgs = {
    inherit
      ctx
      inputs
      outputs
      pub
      ;
  };
}
