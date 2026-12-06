{
  config,
  lib,
  pkgs,
  ...
}:

let
  inherit (config) homelab;
  cfg = homelab.catan;
  stateDirectory = "${homelab.paths.stateRoot}/catan";
  python = pkgs.python3.withPackages (ps: [ ps.numpy ]);
in
{
  options.homelab.catan = {
    enable = lib.mkEnableOption "private Catan board pace generator web app";

    port = lib.mkOption {
      type = lib.types.port;
      default = 8744;
      description = "Loopback port used by the Catan board pace generator web server.";
    };

    sourceDir = lib.mkOption {
      type = lib.types.str;
      default = "${homelab.paths.projectsRoot}/catan";
      description = "Project directory containing the Catan board generator code and public model artifact.";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.tmpfiles.rules = [
      "d ${stateDirectory} 0700 rishabh users -"
    ];

    systemd.services.catan = {
      description = "Catan Board Pace Generator web server";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ];
      environment = {
        PYTHONDONTWRITEBYTECODE = "1";
        PYTHONPATH = "${cfg.sourceDir}/src";
      };
      serviceConfig = {
        Type = "simple";
        User = "rishabh";
        Group = "users";
        WorkingDirectory = stateDirectory;
        ExecStart = "${python}/bin/python3 -m catan_pace.server --host 127.0.0.1 --port ${toString cfg.port} --model ${lib.escapeShellArg "${cfg.sourceDir}/artifacts/public_model.json"} --state-dir ${lib.escapeShellArg stateDirectory} --web-dir ${lib.escapeShellArg "${cfg.sourceDir}/src/catan_pace/web"}";
        Restart = "on-failure";
        RestartSec = "3s";
        UMask = "0077";
        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        ProtectHome = "read-only";
        ReadWritePaths = [ stateDirectory ];
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
        ];
      };
    };

    homelab.routes.catan = {
      enable = true;
      host = "catan";
      visibility = "internal";
      upstream = "http://127.0.0.1:${toString cfg.port}";
      description = "Private Catan board pace generator and personal round logger";
    };

    assertions = [
      {
        assertion = homelab.acme.enable;
        message = "homelab.catan.enable requires homelab.acme.enable for trusted internal HTTPS.";
      }
      {
        assertion = lib.hasPrefix "/srv/state/" stateDirectory;
        message = "Catan runtime state must live under /srv/state.";
      }
    ];
  };
}
