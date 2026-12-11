# skylark: a codebase intelligence CLI for agents, plus the agent skill for driving it.
{ inputs, pkgs, ... }:
let
  skylark = pkgs.callPackage ../pkgs/skylark.nix { src = inputs.skylark; };
in
{
  home.packages = [ skylark ];

  agentSkills.skylark = skylark.skill;
}
