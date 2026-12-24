{ config, lib, pkgs, ... }:
let
  themes = "${config.homelab.paths.t3codeState}/userdata/themes";
  scenes = pkgs.runCommand "dusk-landscapes" { } ''
    mkdir "$out"
    for svg in ${./wallpapers}/*.svg; do
      ${pkgs.librsvg}/bin/rsvg-convert "$svg" -o "$out/$(basename "$svg" .svg).png"
    done
  '';
in
{
  config = lib.mkIf config.homelab.t3code.enable {
    systemd.services.t3code-wallpaper = {
      description = "Shuffle the Dusk landscape in T3 Code";
      serviceConfig = {
        Type = "oneshot";
        User = "rishabh";
        Group = "users";
        UMask = "0077";
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        ReadWritePaths = [ themes ];
      };
      path = [ pkgs.diffutils ];
      script = ''
        ${builtins.readFile ./bin/rotate-wallpaper}
        rotate_wallpaper ${scenes} ${lib.escapeShellArg themes}
      '';
    };
    systemd.timers.t3code-wallpaper = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*-*-* 00/2:00:00 UTC";
        Persistent = true;
        AccuracySec = "1s";
      };
    };
  };
}
