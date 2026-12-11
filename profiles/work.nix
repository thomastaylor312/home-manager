{ pkgs, ... }:
{
  imports = [
    ../modules/base.nix
    ../modules/skylark.nix
  ];

  home.username = "taylor";

  agentSkills.command-and-control = ../files/skills/command-and-control;

  # Rex's init.lua (from files/rex, shared by every profile) loads work.lua
  # when it's there. It brings back the gh-monitor and command-and-control tab.
  home.file = {
    ".config/rex/work.lua".source = ../files/rex-work/work.lua;
    ".config/rex/command_and_control_tab.lua".source = ../files/rex-work/command_and_control_tab.lua;
    ".local/bin/command-and-control" = {
      source = ../files/rex-work/command-and-control;
      executable = true;
    };
  };

  home.packages = with pkgs; [
    act
    argocd
    awscli2
    clusterctl
    delve
    docker-credential-gcr
    eksctl
    go_1_26
    gofumpt
    google-cloud-sdk
    k6
    k9s
    kargo
    kind
    kubectl
    kubelogin-oidc
    kubernetes-helm
    kustomize
    nats-server
    natscli
    oras
    otel-tui
    pgcli
    redis
    shellcheck
    tilt
    upbound
    wasm-tools
    zstd
    # Another temporary break
    #(azure-cli.withExtensions [ azure-cli.extensions.aks-preview ])
  ];

  programs.git.settings = {
    user.email = "taylor.thomas@akuity.io";
    url."ssh://git@github.com/".insteadOf = "https://github.com/";
  };

  programs.jujutsu.settings.remotes.origin.auto-track-bookmarks = "glob:taylor/*";

  programs.kubecolor = {
    enable = true;
    enableAlias = true;
  };

  # Only takes effect in configurations that include the GUI module.
  programs.vscode.profiles.default = {
    extensions = with pkgs.vscode-extensions; [
      pkgs.vscode-marketplace.adpyke.codesnap
      github.vscode-github-actions
      ms-kubernetes-tools.vscode-kubernetes-tools
      pkgs.vscode-marketplace.bytecodealliance.wit-idl
      pkgs.vscode-marketplace.redhat.vscode-yaml
      ms-vscode-remote.remote-ssh
      hashicorp.terraform
    ];
    userSettings = {
      "codesnap.containerPadding" = "0em";
      "codesnap.showWindowControls" = false;
    };
  };
}
