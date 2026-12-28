{ lib, pkgs, ... }:
let
  mkSkills = import ../../lib/mk-skills.nix { inherit lib pkgs; };
  mkAgents = import ../../lib/mk-agents.nix { inherit lib pkgs; };
  mkModelList = import ../../lib/mk-model-list.nix { inherit lib; };

  # The shared skills, as Claude Code gets them.
  skills = mkSkills {
    overrides = {
      architectural-decision-record.frontmatter.disable-model-invocation = true;
      prompt-engineering.frontmatter.disable-model-invocation = true;
    };
  };

  # The shared agents as subagent definitions (`<name>.md` each) for
  # `@xvzc/pi-subagents-minimal` (fail-closed: omitted `tools`/`skills` become
  # empty lists, so each role explicitly declares its allow policy). No lead
  # here: it is pi's own session (see `lead` below).
  agents = mkAgents {
    artifact = docs: lib.mapAttrs' (name: d: lib.nameValuePair "${name}.md" d.text) docs;
    embed = {
      # For the agents that only run as subagents, at <embed:%delegated%?/>.
      delegated = ''
        You are running as a subagent. The brief is your assignment and its approval,
        within its stated scope and authority.
      '';
    };
    overrides = {
      lead.enable = false;
      architect.frontmatter = {
        tools = [
          "read"
          "grep"
          "find"
          "ls"
        ];
        skills = true;
        disallowed_skills = [ "tmux" ];
      };
      developer.frontmatter = {
        tools = true;
        skills = true;
        disallowed_skills = [ "tmux" ];
      };
      documenter.frontmatter = {
        tools = true;
        skills = true;
        disallowed_skills = [ "tmux" ];
      };
      reviewer.frontmatter = {
        tools = [
          "read"
          "grep"
          "find"
          "ls"
          "bash"
        ];
        skills = true;
        disallowed_skills = [ "tmux" ];
      };
      scout.frontmatter = {
        tools = true;
        disallowed_tools = [
          "edit"
          "write"
        ];
        extensions = [ "npm:pi-web-access" ];
        skills = true;
        disallowed_skills = [ "tmux" ];
      };
    };
  };

  # The lead agent's prompt, for pi's own session: APPEND_SYSTEM.md, after pi's
  # default system prompt.
  lead = mkAgents {
    artifact = docs: { "APPEND_SYSTEM.md" = docs.lead.def.prompt; };
    embed = {
      # Tags list what each model is good at, strongest first. IDs are pi's
      # `<provider>/<model>`, as subagent launches take them.
      modelList = mkModelList [
        {
          id = "google-ai-ultra/gemini-4-carbon";
          tags = ''
            reasoning, architecture, orchestration, review, debugging, coding,
            investigation, long-horizon
          '';
        }
        {
          id = "google-ai-ultra/gemini-4-neon";
          tags = ''
            coding, debugging, codebase, investigation, implementation, review,
            tool-use
          '';
        }
        {
          id = "google-ai-ultra/gemini-helium";
          tags = ''
            straightforward, mechanical, repetitive, lookup, classification,
            documentation, parallel, codebase, coding, tool-use
          '';
        }
      ];
    };
    overrides = {
      architect.enable = false;
      developer.enable = false;
      documenter.enable = false;
      reviewer.enable = false;
      scout.enable = false;
    };
  };
in
{
  hm.users.default =
    {
      pkgs,
      inputs,
      config,
      ...
    }:
    let
      cfg = config.programs.pi-coding-agent;
      subagentsConfig = (pkgs.formats.json { }).generate "pi-subagents-minimal.json" {
        historyRetentionDays = 7;
        maxConcurrentSubagents = 8;
        injectGuidelines = false;
      };
      tasksConfig = (pkgs.formats.json { }).generate "pi-tasks.json" {
        maxAttempts = 8;
        enableAssignment = true;
        injectGuidelines = true;
      };
      extensionsDir = pkgs.runCommandLocal "pi-extensions" { } ''
        mkdir -p "$out"
        for pkg in ${./pi-mono-ext/packages}/*; do
          cp -r "$pkg" "$out/$(basename "$pkg")"
        done
        chmod -R u+w "$out"
        mkdir -p "$out/agent-mesh"
        cp -r ${../../agent-mesh/plugins/pi}/. "$out/agent-mesh/"
        chmod -R u+w "$out/agent-mesh"
        find "$out" -type d \( -name test -o -name .specs \) -prune -exec rm -rf {} +
        find "$out" -name '*.test.ts' -delete
        mkdir -p "$out/pi-subagents-minimal/node_modules"
        ln -s "${pkgs.mv.tip.pi-coding-agent}/lib/node_modules/pi-monorepo/node_modules/yaml" \
          "$out/pi-subagents-minimal/node_modules/yaml"
        cp ${subagentsConfig} "$out/pi-subagents-minimal.json"
        cp ${tasksConfig} "$out/pi-tasks.json"
      '';
    in
    {
      # ┏━━━━┓
      # ┃ PI ┃
      # ┗━━━━┛
      imports = [
        "${inputs.home-manager-master}/modules/programs/pi-coding-agent.nix"
      ];

      home.sessionVariables = {
        PI_ASK_USER_DISPLAY_MODE = "inline";
      };

      home.packages = [
        pkgs.mv.tip.openspec
      ];

      # In pi's default directory, ~/.pi/agent. Its runtime state (auth.json,
      # sessions/, npm/, ...) stays pi's own.
      programs.pi-coding-agent = {
        enable = true;
        package = pkgs.mv.tip.pi-coding-agent;
        extraPackages = [ ];
        context = ../../dotfiles/system.md;
        keybindings = lib.importJSON ./keybindings.json;
        # Read-only: what pi changes while it runs (such as the default model)
        # is not kept.
        settings = {
          defaultShell = "zsh";
          includeCoAuthoredBy = false;
          quietStartup = false;
          tuiMode = "fullscreen";
          defaultThinkingLevel = "medium";
          doubleEscapeAction = "none";
          hideThinkingBlock = true;
          showLastPrompt = false;
          defaultToolPresentation = "collapsed";
          showHardwareCursor = true;
          packages = [
            "npm:pi-web-access"
            "npm:pi-ask-user"
          ];
          defaultProvider = "google-ai-ultra";
          defaultModel = "gemini-4-neon";
          # The models of the lead's model list (`lead` above).
          enabledModels = [
            "google-ai-ultra/gemini-4-carbon"
            "google-ai-ultra/gemini-4-neon"
            "google-ai-ultra/gemini-helium"
          ];
          pi-ask-user.displayMode = "inline";
        };
      };

      # `force`: each replaces what is there (an earlier link or a file pi
      # wrote) on every switch, with no backup left behind.
      home.file = {
        "${cfg.configDir}/settings.json".force = true;
        "${cfg.configDir}/keybindings.json".force = true;
        "${cfg.configDir}/AGENTS.md".force = true;
        "${cfg.configDir}/APPEND_SYSTEM.md" = {
          source = "${lead}/APPEND_SYSTEM.md";
          force = true;
        };
        "${cfg.configDir}/agents" = {
          source = agents;
          force = true;
        };
        "${cfg.configDir}/skills" = {
          source = skills;
          force = true;
        };
        "${cfg.configDir}/prompts" = {
          source = ../../dotfiles/prompts;
          force = true;
        };
        "${cfg.configDir}/extensions" = {
          source = extensionsDir;
          force = true;
        };
        # GitHub's MCP server, with the token gh holds.
        "${cfg.configDir}/mcp.json" = {
          source = (pkgs.formats.json { }).generate "mcp.json" {
            mcpServers.github = {
              url = "https://api.githubcopilot.com/mcp/";
              headers.Authorization = "!echo Bearer $(gh auth token)";
            };
          };
          force = true;
        };
      };
    };
}
