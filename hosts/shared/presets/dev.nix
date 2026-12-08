# Development machines: core.nix, the feature modules they use, and the
# system and home settings that go with them.
{
  config,
  lib,
  pkgs,
  ctx,
  inputs,
  ...
}:
let
  inherit (config.modules) wallpaper;
in
{
  imports = [
    ./core.nix

    ../features/essentials/git
    ../features/essentials/zsh

    ../features/utils/bat
    ../features/utils/devenv
    ../features/utils/eza
    ../features/utils/fd
    ../features/utils/fzf

    ../features/code/ai
    ../features/code/jetbrains
    ../features/code/neovim

    ../features/terms/ghostty
    ../features/terms/kitty
    ../features/terms/tmux
    ../features/terms/wezterm

    ../features/gui/1password
    ../features/gui/discord
    ../features/gui/firefox
  ]
  # ┌────────┐
  # │ DARWIN │
  # └────────┘
  ++ lib.optionals ctx.isDarwin [
    # ../features/utils/karabiner
  ]
  # ┌───────┐
  # │ LINUX │
  # └───────┘
  ++ lib.optionals ctx.isLinux [
    ../features/essentials/chrony
    ../features/utils/kime
  ];

  config = lib.mkMerge [
    # ┌────────┐
    # │ COMMON │
    # └────────┘
    {
      environment.pathsToLink = [
        "/share/terminfo"
      ];

      fonts.packages = with pkgs; [
        noto-fonts
        noto-fonts-color-emoji
        font-awesome
        material-design-icons
        nanum-square-neo
        d2coding

        nerd-fonts.jetbrains-mono
        nerd-fonts.d2coding
      ];

      hm.users.default = {
        home.sessionPath = [
          "$HOME/.local/share/JetBrains/Toolbox/scripts"
        ];

        xdg.configFile."assets" = {
          source = inputs.assets;
          recursive = true;
        };

        home.packages = with pkgs; [
          awscli2
          # cava
          fastfetch
          mv.tip.google-chrome
          ripgrep
          slack
          # spoofdpi
          spotify
          tree
          mv.tip.codex

          nixd
          nixfmt
          mv.tip.lazygit
          mv.tip.bash-language-server
          mv.tip.typstyle
          shellcheck
          shfmt
          tree-sitter
        ];

        # Hosts are added as `programs.ssh.settings.<name>` by the machine
        # files and modules that need them.
        programs.ssh = {
          enable = true;
          enableDefaultConfig = false;
          includes = [ "~/.ssh/config.d/*" ];
        };
      };
    }
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # ┌────────┐
    # │ DARWIN │
    # └────────┘
    (lib.optionalAttrs ctx.isDarwin {
      environment.systemPackages = [
        pkgs.pam-reattach
      ];

      security.pam.services.sudo_local = {
        touchIdAuth = true;
        reattach = true;
      };

      nix-homebrew = {
        enable = true;
        user = ctx.user;
        enableRosetta = false;
        # mutableTaps = true; # disable `brew tap <name>`
      };

      homebrew = {
        enable = true;

        casks = [
          # "docker"
          "duckduckgo"
        ];

        masApps = {
          "KakaoTalk" = 869223134;
        };
      };

      environment.systemPath = lib.mkAfter [
        "/opt/homebrew/bin"
      ];

      hm.users.default = {
        targets.darwin.keybindings = {
          "₩" = [ "insertText:" ] ++ [ "`" ];
        };

        home.packages = with pkgs; [
          pngpaste
          # im-select
          mv.tip.macism
        ];

        home.activation.setWallpaper =
          lib.mkIf (wallpaper != null) # sh
            ''
              # System Events, not Finder: given a path, Finder starts tracking its
              # directory, and resyncing all of /nix/store after a build blocks
              # Finder (and the desktop it draws) for minutes.
              run /usr/bin/osascript <<EOF
                tell application "System Events"
                  tell every desktop
                    set picture to "${wallpaper}"
                  end tell
                end tell
              EOF
            '';
      };
    })
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # ┌───────┐
    # │ LINUX │
    # └───────┘
    (lib.optionalAttrs ctx.isLinux {
      environment.systemPackages = with pkgs; [
        lm_sensors
        pamixer
        tcpdump
        dig
        lsof
      ];

      virtualisation.docker = {
        enable = true;
        package = pkgs.docker_29;
      };
      users.users.${ctx.user}.extraGroups = [ "docker" ];

      hm.users.default = {
        home.packages = with pkgs; [
          feh
          # electron-chromedriver_35
          desktop-file-utils
          mv.tip.wine-staging
          clipse
        ];
      };
    })
  ];
}
