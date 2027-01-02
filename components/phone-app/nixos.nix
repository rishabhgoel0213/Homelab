{ config, lib, pkgs, ... }:

let
  cfg = config.homelab;
  python = pkgs.python3.withPackages (p: [ p.websocket-client ]);
  phoneAppCli = pkgs.writeShellApplication {
    name = "phone-app";
    runtimeInputs = [ python ];
    text = ''
      export PHONE_APP_TOKEN_FILE="''${PHONE_APP_TOKEN_FILE:-${config.sops.secrets.remote-phone-token.path}}"
      exec ${python}/bin/python3 ${./bin/phone-app.py} "$@"
    '';
  };
in
{
  sops.secrets.cerebras-phone-agent = {
    owner = "rishabh";
    mode = "0400";
  };

  environment.systemPackages = [
    phoneAppCli
    (pkgs.writeShellApplication {
      name = "phone-agent";
      runtimeInputs = [ phoneAppCli pkgs.tesseract ];
      text = ''
        export OMP_THREAD_LIMIT=1
        exec ${python}/bin/python3 -I ${./bin/agent.py} "$@"
      '';
    })
  ];

  systemd.tmpfiles.rules = [
    "d ${cfg.paths.stateRoot}/phone-app 0755 rishabh users - -"
    "d ${cfg.paths.stateRoot}/phone-app/releases 0755 rishabh users - -"
  ];

  homelab.routes.phone-apk = {
    enable = true;
    host = "phone-apk";
    visibility = "internal";
    description = "Tailnet-only signed Sensor Server Extended APK downloads";
    caddyConfig = ''
      @outsideTailnet not remote_ip 100.64.0.0/10 fd7a:115c:a1e0::/48
      handle @outsideTailnet {
        respond "Tailnet access required." 403
      }
      handle {
        root * ${cfg.paths.stateRoot}/phone-app/releases
        header Cache-Control "no-store"
        header X-Content-Type-Options "nosniff"
        @apk path *.apk
        header @apk {
          Content-Type application/vnd.android.package-archive
        }
        @allowed path / /index.html /sha256.txt /sensor-server-extended-update.apk /sensor-server-extended-v*.apk
        handle @allowed {
          file_server
        }
        respond 404
      }
    '';
  };
}
