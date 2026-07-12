{
  description = "Manage stacked GitHub pull requests with Jujutsu";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs =
    { nixpkgs, flake-utils, ... }:
    flake-utils.lib.eachDefaultSystem (
      system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        jj-stacked-prs = pkgs.writeShellApplication {
          name = "jj-stacked-prs";
          runtimeInputs = with pkgs; [
            gh
            python3
          ];
          text = ''
            exec python3 ${./jj_stacked_prs.py} "$@"
          '';
        };
      in
      {
        packages = {
          inherit jj-stacked-prs;
          default = jj-stacked-prs;
        };
      }
    );
}
