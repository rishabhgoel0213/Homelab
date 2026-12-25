{
  config,
  lib,
  pkgs,
  ...
}:

let
  inherit (config) homelab;
  cfg = config.homelab.t3code;
  stateDir = homelab.paths.t3codeState;
  package = pkgs.callPackage ./package.nix { };
  projectImport = pkgs.writeShellApplication {
    name = "t3-project-import";
    runtimeInputs = [ package pkgs.jq ];
    text = ''
      usage() {
        echo "Usage: t3-project-import <project-name|id|path>"
      }

      if [[ $# -eq 1 && ( $1 == --help || $1 == -h ) ]]; then
        usage
        exit 0
      fi
      if [[ $# -ne 1 ]]; then
        usage >&2
        exit 2
      fi

      project="$(projectctl show --json -- "$1")"
      title="$(jq -er '.title' <<< "$project")"
      workspace="$(jq -er '.root' <<< "$project")"
      exec t3 project add --base-dir ${lib.escapeShellArg stateDir} --title="$title" "$workspace"
    '';
  };
  browserCookieReceive = pkgs.writeShellScriptBin "t3-browser-cookie-receive" ''
    exec ${pkgs.python3}/bin/python3 ${./browser-cookie-receive.py} \
      --state-dir ${lib.escapeShellArg stateDir} \
      --playwright-path ${lib.escapeShellArg "${package}/libexec/t3code/node_modules/playwright-core"} \
      --node ${lib.escapeShellArg "${pkgs.nodejs}/bin/node"} \
      --injector ${lib.escapeShellArg "${./browser-cookie-inject.mjs}"} \
      "$@"
  '';
  mobileIndex = pkgs.writeText "t3code-nightly-download.html" ''
    <!doctype html>
    <html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>T3 Code nightly for Android</title>
    <body><h1>T3 Code nightly for Android</h1>
    <p>Official Android build attached to server nightly ${package.version}.</p>
    <p><a href="/nightly.apk">Download Android APK</a></p>
    <p>Build: ${package.mobileApkName}</p>
    <p>Enable Tailscale, download, then confirm installation on your phone.
    Android may ask you to allow installations from your browser.</p>
    <p>Connect to <a href="https://t3code.${homelab.internalDomain}">T3 Code</a>
    using a fresh pairing code.</p>
    <p>This link follows the server's daily nightly updates. Installing a new APK
    requires confirmation. Compatible in-app updates are provided by upstream.</p>
    </body></html>
  '';
  mobileManifest = pkgs.writeText "t3code-nightly-release.json" (
    builtins.toJSON {
      serverVersion = package.version;
      apkName = package.mobileApkName;
      apkHash = package.mobileApkHash;
      apkUrl = "/nightly.apk";
    }
  );
  mobileDownloads = pkgs.runCommand "t3code-nightly-mobile-${package.version}" { } ''
    mkdir -p "$out"
    ln -s ${mobileIndex} "$out/index.html"
    ln -s ${mobileManifest} "$out/release.json"
    ln -s ${package.mobileApk} "$out/nightly.apk"
    ln -s nightly.apk "$out/bootstrap.apk"
  '';
  idleRestarter = pkgs.writeShellScriptBin "t3code-idle-restart" ''
    exec ${pkgs.python3}/bin/python3 ${./idle-restart.py} \
      --platform systemd \
      --unit t3code.service \
      --state-dir ${lib.escapeShellArg stateDir} \
      --port ${toString cfg.port} \
      --expected-version ${lib.escapeShellArg package.version} \
      --expected-exe ${lib.escapeShellArg "${package}/libexec/t3code/t3"} \
      --idle-seconds ${toString cfg.autoRestart.idleSeconds} \
      "$@"
  '';
  peerKeepalive = pkgs.writeShellScriptBin "t3code-peer-keepalive" ''
    exec ${pkgs.python3}/bin/python3 ${./peer-keepalive.py} \
      --state-dir ${lib.escapeShellArg stateDir} \
      --renew-within-days ${toString cfg.peerKeepalive.renewWithinDays} \
      "$@"
  '';
in
{
  imports = [ ./wallpaper.nix ];
  options.homelab.t3code = {
    enable = lib.mkEnableOption "T3 Code private coding-agent web UI";
    port = lib.mkOption {
      type = lib.types.port;
      default = 3773;
      description = "Loopback port used by the T3 Code server.";
    };
    autoRestart = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Automatically restart t3code.service when a newer package is deployed and no runs or prompts are active.";
      };
      idleSeconds = lib.mkOption {
        type = lib.types.ints.positive;
        default = 300;
        description = "Minimum seconds since the last agent run activity before an idle restart occurs.";
      };
      interval = lib.mkOption {
        type = lib.types.str;
        default = "15m";
        description = "Systemd timer interval for checking whether an outdated t3code.service is idle.";
      };
    };
    peerKeepalive = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Periodically renew active peer-environment links via authenticated /mcp initialize pings so 30-day sliding tokens do not lapse while idle.";
      };
      renewWithinDays = lib.mkOption {
        type = lib.types.ints.positive;
        default = 25;
        description = "Renew a linked peer when fewer than this many days remain before expiry.";
      };
      interval = lib.mkOption {
        type = lib.types.str;
        default = "4h";
        description = "Systemd timer interval for checking linked peer expiry.";
      };
    };
  };
  config = lib.mkIf cfg.enable {
    environment.systemPackages = [
      package
      projectImport
      browserCookieReceive
      idleRestarter
      peerKeepalive
    ];
    # Upstream downloads version-matched Chrome headless shell binaries.
    programs.nix-ld.enable = true;
    programs.nix-ld.libraries = with pkgs; [
      nss nspr glib atk at-spi2-atk at-spi2-core dbus
      libX11 libxcb libXcomposite libXdamage libXext libXfixes
      libXrandr libxkbcommon mesa libgbm alsa-lib expat cups pango cairo
      libdrm libGL zlib fontconfig freetype
    ];
    systemd.tmpfiles.rules = [
      "d ${stateDir} 0700 rishabh users - -"
      "d /srv/state/t3code-mac-release 0755 root root - -"
    ];
    systemd.services.t3code = {
      description = "Official T3 Code nightly server";
      # Keep active sessions alive across deployments, as with Codex.
      restartIfChanged = false;
      wantedBy = [ "multi-user.target" ];
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];
      path = with pkgs; [
        bash
        ffmpeg
        poppler-utils
        nodejs
        procps
        unzip
        curl
        coreutils
        fd
        findutils
        gh
        git
        gnugrep
        gnused
        jq
        just
        nix
        openssh
        ripgrep
      ];
      environment = {
        CODEX_HOME = homelab.paths.codexHome;
        CLAUDE_CONFIG_DIR = "/srv/state/claude";
        DISABLE_AUTOUPDATER = "1";
        HOME = homelab.paths.userHome;
        SHELL = "${pkgs.bash}/bin/bash";
        T3CODE_HOME = stateDir;
      };
      serviceConfig = {
        Type = "simple";
        User = "rishabh";
        Group = "users";
        WorkingDirectory = stateDir;
        ExecStart = "${package}/bin/t3 serve --host 127.0.0.1 --port ${toString cfg.port} --base-dir ${stateDir} --no-browser";
        Restart = "on-failure";
        RestartSec = "5s";
        UMask = "0077";
      };
    };
    systemd.services.t3code-auto-update = {
      description = "Update T3 Code to the latest official nightly";
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];
      path = with pkgs; [
        bash
        coreutils
        curl
        gawk
        gnugrep
        git
        gh
        jq
        just
        nix
        nixos-rebuild
        perl
        sudo
        systemd
        util-linux
      ];
      environment = {
        HOMELAB_DEV_ROOT = homelab.paths.devRoot;
        HOMELAB_DEPLOY_ROOT = homelab.paths.opsRoot;
        HOST = config.networking.hostName;
      };
      serviceConfig = {
        Type = "oneshot";
        WorkingDirectory = homelab.paths.devRoot;
        ExecStart = "${homelab.paths.opsRoot}/components/t3code/bin/auto-update";
      };
    };
    systemd.timers.t3code-auto-update = {
      description = "Daily official T3 Code nightly update";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*-*-* 06:00:00";
        Persistent = true;
        RandomizedDelaySec = "10m";
        Unit = "t3code-auto-update.service";
      };
    };
    systemd.services.t3code-idle-restart = lib.mkIf cfg.autoRestart.enable {
      description = "Restart T3 Code server when outdated and idle";
      after = [ "t3code.service" ];
      path = [ pkgs.systemd ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${idleRestarter}/bin/t3code-idle-restart";
      };
    };
    systemd.timers.t3code-idle-restart = lib.mkIf cfg.autoRestart.enable {
      description = "Periodic idle-safe T3 Code server restart check";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "10m";
        OnUnitActiveSec = cfg.autoRestart.interval;
        Unit = "t3code-idle-restart.service";
      };
    };
    systemd.services.t3code-peer-keepalive = lib.mkIf cfg.peerKeepalive.enable {
      description = "Keep linked T3 Code peer environments renewed";
      wants = [ "network-online.target" ];
      after = [
        "network-online.target"
        "t3code.service"
      ];
      serviceConfig = {
        Type = "oneshot";
        User = "rishabh";
        Group = "users";
        WorkingDirectory = stateDir;
        ExecStart = "${peerKeepalive}/bin/t3code-peer-keepalive";
      };
    };
    systemd.timers.t3code-peer-keepalive = lib.mkIf cfg.peerKeepalive.enable {
      description = "Periodic keepalive for linked T3 Code peer environments";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "10m";
        OnUnitActiveSec = cfg.peerKeepalive.interval;
        Persistent = true;
        RandomizedDelaySec = "5m";
        Unit = "t3code-peer-keepalive.service";
      };
    };
    homelab.routes.t3code = {
      enable = true;
      host = "t3code";
      visibility = "internal";
      upstream = "http://127.0.0.1:${toString cfg.port}";
      description = "Private official T3 Code nightly UI";
    };
    homelab.routes.t3code-updates = {
      enable = true;
      host = "updates";
      visibility = "internal";
      description = "Official Android APK and signed Mac binary cache from the deployed T3 Code nightly";
      caddyConfig = ''
        @outsideTailnet not remote_ip 100.64.0.0/10 fd7a:115c:a1e0::/48
        respond @outsideTailnet "Tailnet access required." 403
        handle_path /mac/* {
          root * /srv/state/t3code-mac-release
          @macManifest path /current.json
          header @macManifest Cache-Control "no-store"
          @macPublic path /current.json /cache/*
          handle @macPublic {
            file_server
          }
          respond 404
        }
        handle {
          root * ${mobileDownloads}
          header Cache-Control "no-store"
          @apk path /nightly.apk /bootstrap.apk
          header @apk {
            Content-Type application/vnd.android.package-archive
            Content-Disposition "attachment; filename=t3code-nightly.apk"
          }
          file_server
        }
      '';
    };
    assertions = [
      {
        assertion = homelab.acme.enable;
        message = "homelab.t3code.enable requires homelab.acme.enable for trusted internal HTTPS.";
      }
    ];
  };
}
