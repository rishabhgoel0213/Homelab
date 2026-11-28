{ pkgs, ... }:

let
  ardia = pkgs.writeShellApplication {
    name = "ardia";
    runtimeInputs = with pkgs; [
      coreutils
      openssh
      python3
    ];
    text = ''
      exec ${pkgs.python3}/bin/python3 ${./bin/ardia-remote.py} "$@"
    '';
  };
in
{
  environment.systemPackages = [
    ardia
  ];
}
