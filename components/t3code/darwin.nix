{
  config,
  lib,
  macbookArtifacts,
  pkgs,
  ...
}:

let
  cfg = config.homelab.t3code;
  user = "rishabhgoel";
  userHome = "/Users/${user}";
  stateDir = "${userHome}/Library/Application Support/Homelab/t3code";
  launchdLabel = "com.therealrishabh.t3code";
  clientConfig = pkgs.writeText "t3code-mac-client.json" (
    builtins.toJSON {
      inherit stateDir launchdLabel;
      dataDir = cfg.dataDir;
      port = cfg.port;
      tailscaleServe = cfg.tailscaleServe;
      tailscaleServePort = cfg.tailscaleServePort;
      bootstrap = macbookArtifacts.t3code;
      releaseUrl = "https://updates.internal.therealrishabh.com/mac/current.json";
      cacheUrl = "https://updates.internal.therealrishabh.com/mac/cache";
      curl = "${pkgs.curl}/bin/curl";
      ssh = "${pkgs.openssh}/bin/ssh";
      sshHost = "rishabh@nixos-pc";
      releaseFile = "/srv/state/t3code-mac-release/current.json";
      nix = "${config.nix.package}/bin/nix";
      nixEnv = "${config.nix.package}/bin/nix-env";
      publicKey = lib.removeSuffix "\n" (builtins.readFile ../darwin-deploy/cache-public-key.txt);
      autoRestart = cfg.autoRestart.enable;
      idleSeconds = cfg.autoRestart.idleSeconds;
      idleRestart = "${./idle-restart.py}";
    }
  );
  command =
    name: action:
    pkgs.writeShellScriptBin name ''
      exec ${pkgs.python3}/bin/python3 ${./mac-client.py} --config ${clientConfig} ${action} "$@"
    '';
  t3Launcher = command "t3" "run";
  t3codeLauncher = command "t3code" "run";
  serverLauncher = command "t3code-server" "serve";
  updater = command "t3code-update" "update";
  restarter = command "t3code-restart" "restart";
  browserSyncStateDir = "${userHome}/Library/Application Support/Homelab/t3-browser-sync";
  browserSyncConfig = pkgs.writeText "t3code-browser-sync.json" (
    builtins.toJSON {
      stateDir = browserSyncStateDir;
      zenRoot = "${userHome}/Library/Application Support/zen";
      ssh = "${pkgs.openssh}/bin/ssh";
      sshHost = "rishabh@nixos-pc";
      remoteCommand = "t3-browser-cookie-receive";
      idleSeconds = cfg.browserSync.idleSeconds;
    }
  );
  browserSync = pkgs.writeShellScriptBin "t3-browser-sync" ''
    exec ${pkgs.python3}/bin/python3 ${./zen-cookie-sync.py} --config ${browserSyncConfig} "$@"
  '';
  serverBinPath = lib.makeBinPath [
    pkgs.bash
    pkgs.coreutils
    pkgs.curl
    pkgs.fd
    pkgs.ffmpeg
    pkgs.findutils
    pkgs.gh
    pkgs.git
    pkgs.gnugrep
    pkgs.gnused
    pkgs.jq
    pkgs.just
    pkgs.nodejs_24
    pkgs.openssh
    pkgs.poppler-utils
    pkgs.ripgrep
    config.nix.package
  ];
in
{
  options.homelab.t3code = {
    enable = lib.mkEnableOption "Official T3 Code nightly backend server on macOS";
    port = lib.mkOption {
      type = lib.types.port;
      default = 3773;
      description = "Loopback port used by the T3 Code server.";
    };
    tailscaleServe = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Expose the T3 Code server over Tailscale Serve HTTPS on the tailnet.";
    };
    tailscaleServePort = lib.mkOption {
      type = lib.types.port;
      default = 443;
      description = "HTTPS port for Tailscale Serve when tailscaleServe is enabled.";
    };
    dataDir = lib.mkOption {
      type = lib.types.str;
      default = "${userHome}/.local/state/t3code";
      description = "T3 Code data directory (T3CODE_HOME).";
    };
    autoRestart = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Automatically restart the Mac T3 Code LaunchAgent onto a newly installed nightly once idle.";
      };
      idleSeconds = lib.mkOption {
        type = lib.types.ints.positive;
        default = 300;
        description = "Minimum seconds since the last agent run activity before an idle restart occurs.";
      };
    };
    browserSync = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Continuously sync legacy Zen Browser session cookies (never passwords) to nixos-pc T3 browser.";
      };
      intervalSeconds = lib.mkOption {
        type = lib.types.ints.positive;
        default = 1800;
        description = "Background LaunchAgent sync interval in seconds.";
      };
      idleSeconds = lib.mkOption {
        type = lib.types.ints.positive;
        default = 600;
        description = "Minimum nixos-pc T3 browser idle seconds before background sync refreshes it.";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [
      t3Launcher
      t3codeLauncher
      serverLauncher
      updater
      restarter
    ] ++ lib.optional cfg.browserSync.enable browserSync;

    launchd.user.agents.t3code.serviceConfig = {
      Label = launchdLabel;
      ProgramArguments = [ "${serverLauncher}/bin/t3code-server" ];
      WorkingDirectory = userHome;
      RunAtLoad = true;
      KeepAlive = true;
      ThrottleInterval = 5;
      ExitTimeOut = 90;
      ProcessType = "Interactive";
      StandardOutPath = "${stateDir}/server.log";
      StandardErrorPath = "${stateDir}/server.err";
      EnvironmentVariables = {
        HOME = userHome;
        SHELL = "/bin/zsh";
        T3CODE_HOME = cfg.dataDir;
        DISABLE_AUTOUPDATER = "1";
        PATH = "/run/current-system/sw/bin:/nix/var/nix/profiles/default/bin:${serverBinPath}:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin";
      };
    };

    launchd.user.agents.t3code-update.serviceConfig = {
      Label = "com.therealrishabh.t3code-update";
      ProgramArguments = [ "${updater}/bin/t3code-update" ];
      RunAtLoad = true;
      StartInterval = 900;
      ProcessType = "Background";
      StandardOutPath = "${stateDir}/update.log";
      StandardErrorPath = "${stateDir}/update.err";
      EnvironmentVariables = {
        HOME = userHome;
        SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
        NIX_SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
        PATH = "${
          lib.makeBinPath [
            pkgs.curl
            pkgs.openssh
            config.nix.package
          ]
        }:/usr/bin:/bin";
      };
    };

    launchd.user.agents.t3code-browser-sync = lib.mkIf cfg.browserSync.enable {
      serviceConfig = {
        Label = "com.therealrishabh.t3code-browser-sync";
        ProgramArguments = [
          "${browserSync}/bin/t3-browser-sync"
          "--background"
        ];
        RunAtLoad = true;
        StartInterval = cfg.browserSync.intervalSeconds;
        ProcessType = "Background";
        StandardOutPath = "${browserSyncStateDir}/sync.log";
        StandardErrorPath = "${browserSyncStateDir}/sync.err";
        EnvironmentVariables = {
          HOME = userHome;
          PATH = "${lib.makeBinPath [ pkgs.openssh ]}:/usr/bin:/bin";
        };
      };
    };

    system.activationScripts.preActivation.text = lib.mkAfter ''
      /usr/bin/codesign --verify --strict ${macbookArtifacts.t3code}/libexec/t3code/t3
      /usr/bin/install -d -m 0700 -o ${user} -g staff ${lib.escapeShellArg stateDir}
      ${lib.optionalString cfg.browserSync.enable "/usr/bin/install -d -m 0700 -o ${user} -g staff ${lib.escapeShellArg browserSyncStateDir}"}
      /usr/bin/install -d -m 0700 -o ${user} -g staff ${lib.escapeShellArg cfg.dataDir}
    '';
  };
}
