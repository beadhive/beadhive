let
  flake = builtins.getFlake (toString ../.);
  pkgs = import flake.inputs.nixpkgs { system = "x86_64-linux"; };
in
pkgs.stdenvNoCC.mkDerivation {
  name = "dolt-2.7.7-probe";
  src = pkgs.fetchurl {
    url = "https://github.com/dolthub/dolt/releases/download/v2.7.7/dolt-linux-amd64.tar.gz";
    hash = "sha256-CH07yk+M3mEoG+5FH2AYv1L1Z0VPV4oUkznvkfRmvZI=";
  };
  sourceRoot = "dolt-linux-amd64";
  installPhase = ''
    runHook preInstall
    mkdir -p "$out"
    cp -R . "$out/"
    runHook postInstall
  '';
}
