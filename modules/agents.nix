# The AI coding agents, along with their shared instructions, subagents and skills.
{
  config,
  inputs,
  lib,
  pkgs,
  ...
}:
let
  # Each agent reads the same skill format from its own directory.
  skillDirs = {
    claude = ".claude/skills";
    codex = ".codex/skills";
  };

  obsidianSkills = "${inputs.obsidian-skills}/plugins/obsidian/skills";

  # Hook entries for ~/.claude/settings.json, keyed by event.
  claudeHooks =
    let
      oneScreen = "${config.home.homeDirectory}/.claude/hooks/one-screen";
    in
    {
      # Puts the one-screen skill's rules in context at the start of every session, and a short
      # reminder of them with every prompt, so they hold without invoking the skill.
      SessionStart = [
        {
          matcher = "startup|resume|clear|compact";
          hooks = [
            {
              type = "command";
              command = "\"${oneScreen}/session-start.sh\"";
              timeout = 5;
            }
          ];
        }
      ];
      UserPromptSubmit = [
        {
          hooks = [
            {
              type = "command";
              command = "cat \"${oneScreen}/reminder.txt\"";
              timeout = 5;
            }
          ];
        }
      ];
    };
  claudeHooksJson = pkgs.writeText "claude-hooks.json" (builtins.toJSON claudeHooks);

  # Generated at build time so new shells don't pay for launching omp just to produce completions.
  ompZshCompletions = pkgs.runCommand "omp-zsh-completions" { } ''
    export HOME="$TMPDIR"
    mkdir -p "$out/share/zsh/site-functions"
    ${config.programs.omp.package}/bin/omp completions zsh > "$out/share/zsh/site-functions/_omp"
  '';
in
{
  imports = [ inputs.omp.homeManagerModules.default ];

  options.agentSkills = lib.mkOption {
    type = lib.types.attrsOf lib.types.path;
    default = { };
    example = lib.literalExpression "{ my-skill = ./files/skills/my-skill; }";
    description = ''
      Skill directories, keyed by skill name. Each one is linked into the skills directory of every
      coding agent, so any module can contribute skills without knowing which agents exist.
    '';
  };

  options.agentSkillVariants = lib.mkOption {
    type = lib.types.attrsOf (lib.types.attrsOf lib.types.path);
    default = { };
    example = lib.literalExpression "{ codex.my-skill = ./files/skills/my-skill-codex; }";
    description = ''
      Per-agent replacements for entries in `agentSkills`, keyed by agent and then skill name, for
      skills that ship a copy tailored to one agent. Agents without an entry get the `agentSkills`
      copy.
    '';
  };

  config = {
    agentSkills = {
      gh-notifications-triage = ../files/skills/gh-notifications-triage;
      one-screen = ../files/skills/one-screen;
      writing-style = ../files/skills/writing-style;
    }
    // lib.mapAttrs (name: _: "${obsidianSkills}/${name}") (builtins.readDir obsidianSkills);

    home.packages = [ ompZshCompletions ];

    home.file = {
      ".claude/CLAUDE.md".source = ../files/GLOBAL_AGENTS.md;
      ".claude/agents/code-review.md".source = ../files/agents/claude-code-review.md;
      ".claude/hooks/one-screen".source = ../files/claude-hooks/one-screen;
      ".codex/AGENTS.md".source = ../files/GLOBAL_AGENTS.md;
      # This might not work because it references claude specific tools, but figured I might as well
      # try it out
      ".codex/prompts/code-review.md".source = ../files/agents/claude-code-review.md;
      # Only overrides go here; omp merges this onto its built-in server list, which already covers the
      # other language servers installed for helix.
      ".omp/agent/lsp.json".text = builtins.toJSON {
        servers.taplo = {
          command = "taplo";
          args = [
            "lsp"
            "stdio"
          ];
          fileTypes = [ ".toml" ];
          # omp only checks the launch directory for these, so include common repo roots alongside
          # taplo's own config files.
          rootMarkers = [
            ".taplo.toml"
            "taplo.toml"
            ".git"
            ".jj"
          ];
        };
      };
    }
    // lib.concatMapAttrs (
      name: source:
      lib.mapAttrs' (
        agent: dir:
        lib.nameValuePair "${dir}/${name}" {
          source = config.agentSkillVariants.${agent}.${name} or source;
        }
      ) skillDirs
    ) config.agentSkills;

    # Claude Code rewrites settings.json itself (plugins, /config), so it stays a plain file and only
    # these hooks are merged in. The hooks merged last time are recorded so that changed or removed
    # entries are taken back out, leaving hooks added by anything else alone.
    home.activation.claudeHooks = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      settings="$HOME/.claude/settings.json"
      state="${config.xdg.stateHome}/claude-hooks/hooks.json"
      if [ -L "$settings" ]; then
        warnEcho "Not merging Claude Code hooks: $settings is a symlink"
      else
        run mkdir -p "$HOME/.claude" "$(dirname "$state")"
        old="{}"
        [ -e "$state" ] && old="$(cat "$state")"
        current="{}"
        [ -e "$settings" ] && current="$(cat "$settings")"
        merged="$(
          printf '%s' "$current" | ${lib.getExe pkgs.jq} \
            --argjson old "$old" \
            --slurpfile new ${claudeHooksJson} \
            '
              $new[0] as $new
              | .hooks = (
                  reduce ($new | to_entries[]) as $e (
                    (.hooks // {}) | with_entries(.value -= ($old[.key] // []));
                    .[$e.key] = ((.[$e.key] // []) - $e.value) + $e.value
                  )
                  | with_entries(select(.value != []))
                )
              | if .hooks == {} then del(.hooks) else . end
            '
        )" || {
          errorEcho "Failed to merge Claude Code hooks into $settings"
          exit 1
        }
        if [ "$merged" != "$current" ]; then
          # cp writes into the existing file, so it keeps its permissions (Claude Code creates it as
          # 0600).
          [ -e "$settings" ] || run install -m 600 /dev/null "$settings"
          tmp="$(mktemp)"
          printf '%s\n' "$merged" > "$tmp"
          run cp "$tmp" "$settings"
          rm -f "$tmp"
        fi
        run install -m 644 ${claudeHooksJson} "$state"
      fi
    '';

    programs.omp.enable = true;

    programs.opencode = {
      enable = true;
      context = ../files/GLOBAL_AGENTS.md;
    };
  };
}
