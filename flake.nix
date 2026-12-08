{
  description = "NixOS configurations";

  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-26.05";
    multiverse.url = "github:fzakaria/nixpkgs-multiverse";
    nix-darwin = {
      url = "github:LnL7/nix-darwin/nix-darwin-26.05";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    home-manager = {
      url = "github:nix-community/home-manager/release-26.05";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    home-manager-master = {
      url = "github:nix-community/home-manager/master";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    nix-homebrew.url = "github:zhaofengli-wip/nix-homebrew";
    neovim-nightly-overlay.url = "github:nix-community/neovim-nightly-overlay";

    pi-xvzc = {
      url = "github:xvzc/pi";
      flake = false;
    };

    assets = {
      url = "github:xvzc/assets";
      flake = false;
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      ...
    }@inputs:
    let
      inherit (self) outputs;
      # inherit (nixpkgs) lib;

      mkSystem = import ./lib/mk-system.nix { inherit nixpkgs inputs outputs; };
    in
    {
      darwinConfigurations.macbook-air-m2 = mkSystem "macbook-air-m2" {
        system = "aarch64-darwin";
        user = "kazusa";
      };

      nixosConfigurations.nixos-desktop-01 = mkSystem "nixos-desktop-01" {
        system = "x86_64-linux";
        user = "mizuki";
      };

      # libvirt guests of nixos-desktop-01.
      nixosConfigurations.nixos-vm-01 = mkSystem "nixos-vm-01" {
        system = "x86_64-linux";
        user = "nezuko";
      };

      nixosConfigurations.nixos-vm-02 = mkSystem "nixos-vm-02" {
        system = "x86_64-linux";
        user = "nezuko";
      };

      devShells.aarch64-darwin.neovim-developer =
        let
          pkgs = nixpkgs.legacyPackages.aarch64-darwin;
        in
        pkgs.mkShell {
          inputsFrom = [
            inputs.neovim-nightly-overlay.devShells.aarch64-darwin.default
          ];

          buildInputs = with pkgs; [
            python313Packages.pynvim
            lua-language-server
          ];

          shellHook = # sh
            ''
              url="$(git config --get remote.origin.url 2>/dev/null || true)"
              if ! printf '%s' "$url" | grep -Eq "github.com/.*/neovim.git"; then
                [[ $(basename $(pwd)) != 'neovim' ]] && rm -rf runtime
                echo "Not a neovim repository" >&2 
                exit 1
              fi

              export name="nix:neovim-developer"
              exec zsh
            '';
        };
    };
}
