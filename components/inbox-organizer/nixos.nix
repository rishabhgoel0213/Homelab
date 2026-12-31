{
  config,
  inputs,
  lib,
  pkgs,
  ...
}:

let
  inherit (lib) mkEnableOption mkIf mkOption types;
  cfg = config.homelab.inboxOrganizer;
  homelab = config.homelab;
  stateDir = "${homelab.paths.stateRoot}/inbox-organizer";
  gogStateDir = "${homelab.paths.stateRoot}/google-workspace";
  unstablePkgs = inputs.nixpkgs-unstable.legacyPackages.${pkgs.stdenv.hostPlatform.system};
  package = import ./package.nix { inherit pkgs unstablePkgs; };

  enabledExtraAccounts = lib.filterAttrs (_: acc: acc.enable) cfg.extraAccounts;

  mkAccountUnits =
    name: acc:
    let
      accStateDir = "${stateDir}/${name}";
      commonEnv = {
        INBOX_ORGANIZER_STATE_DIR = accStateDir;
        INBOX_ORGANIZER_MODELS_DIR = "${stateDir}/models";
        INBOX_ORGANIZER_ACCOUNT = acc.account;
        INBOX_ORGANIZER_MODE = acc.mode;
        INBOX_ORGANIZER_POLICY = acc.policy;
        INBOX_ORGANIZER_MAX_MESSAGES = toString acc.maxMessages;
        INBOX_ORGANIZER_POLL_INTERVAL = toString acc.pollInterval;
        INBOX_ORGANIZER_THREADS = toString acc.threads;
        OMP_NUM_THREADS = toString acc.threads;
        HF_HOME = "${stateDir}/models";
        GOG_STATE_DIR = gogStateDir;
      };
      commonServiceConfig = {
        User = "rishabh";
        Group = "users";
        WorkingDirectory = accStateDir;
        UMask = "0077";
        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        ProtectHome = "read-only";
        ReadWritePaths = [
          accStateDir
          "${stateDir}/models"
          gogStateDir
        ];
      };
    in
    {
      services = {
        "inbox-organizer-${name}" = {
          description = "Local Jev-Style Gmail Inbox Organizer [${name}] (${acc.mode} mode)";
          wants = [ "network-online.target" ];
          after = [ "network-online.target" ];
          path = [
            pkgs.coreutils
            "/run/current-system/sw"
          ];
          environment = commonEnv;
          serviceConfig = commonServiceConfig // {
            Type = "oneshot";
            ExecStart = "${package.cli}/bin/inbox-organizer --policy ${acc.policy} run --mode ${acc.mode}";
            TimeoutStartSec = "15min";
          };
        };

        "inbox-organizer-watch-${name}" = {
          description = "Local Jev-Style Gmail Inbox Organizer delta watcher [${name}] (${acc.mode} mode)";
          wantedBy = [ "multi-user.target" ];
          wants = [ "network-online.target" ];
          after = [ "network-online.target" ];
          path = [
            pkgs.coreutils
            "/run/current-system/sw"
          ];
          environment = commonEnv;
          serviceConfig = commonServiceConfig // {
            Type = "simple";
            ExecStart = "${package.cli}/bin/inbox-organizer --policy ${acc.policy} watch --mode ${acc.mode} --interval ${toString acc.pollInterval}";
            Restart = "on-failure";
            RestartSec = "10s";
          };
        };
      };

      timers = {
        "inbox-organizer-${name}" = {
          description = "Periodic reconciliation fallback for local Gmail Inbox Organizer [${name}]";
          wantedBy = [ "timers.target" ];
          timerConfig = {
            OnCalendar = acc.interval;
            Persistent = true;
            RandomizedDelaySec = "3m";
            Unit = "inbox-organizer-${name}.service";
          };
        };
      };
    };

  extraServices = lib.foldl' (
    acc: name: acc // (mkAccountUnits name enabledExtraAccounts.${name}).services
  ) { } (builtins.attrNames enabledExtraAccounts);

  extraTimers = lib.foldl' (
    acc: name: acc // (mkAccountUnits name enabledExtraAccounts.${name}).timers
  ) { } (builtins.attrNames enabledExtraAccounts);
in
{
  options.homelab.inboxOrganizer = {
    enable = mkEnableOption "local Jev-Style Gmail Inbox Organizer timer and CLI";

    mode = mkOption {
      type = types.enum [
        "shadow"
        "live"
      ];
      default = "shadow";
      description = "Execution mode: shadow logs planned actions without mutating Gmail; live applies label/archive changes.";
    };

    account = mkOption {
      type = types.str;
      default = "rishabhgoel0213@gmail.com";
      description = "Authenticated Gmail account expected from gog.";
    };

    interval = mkOption {
      type = types.str;
      default = "00/6:00:00";
      description = "systemd OnCalendar schedule for periodic reconciliation fallback runs (default: every 6 hours).";
    };

    pollInterval = mkOption {
      type = types.ints.positive;
      default = 30;
      description = "Seconds between Gmail history delta polls in inbox-organizer-watch.service.";
    };

    maxMessages = mkOption {
      type = types.ints.positive;
      default = 50;
      description = "Maximum recent inbox messages inspected per scheduled run.";
    };

    threads = mkOption {
      type = types.ints.positive;
      default = 10;
      description = "CPU thread count passed to jev-score-v2.";
    };

    extraAccounts = mkOption {
      type = types.attrsOf (
        types.submodule {
          options = {
            enable = mkEnableOption "additional Gmail account for local Inbox Organizer";
            account = mkOption {
              type = types.str;
              description = "Authenticated Gmail account email in gog.";
            };
            mode = mkOption {
              type = types.enum [
                "shadow"
                "live"
              ];
              default = "shadow";
              description = "Execution mode for this account.";
            };
            policy = mkOption {
              type = types.enum [
                "personal"
                "academic"
              ];
              default = "academic";
              description = "Protection and threshold policy profile for this account.";
            };
            interval = mkOption {
              type = types.str;
              default = "00/6:00:00";
              description = "systemd OnCalendar schedule for reconciliation fallback.";
            };
            pollInterval = mkOption {
              type = types.ints.positive;
              default = 30;
              description = "Seconds between Gmail history delta polls.";
            };
            maxMessages = mkOption {
              type = types.ints.positive;
              default = 50;
              description = "Maximum recent inbox messages inspected per reconciliation run.";
            };
            threads = mkOption {
              type = types.ints.positive;
              default = 10;
              description = "CPU thread count passed to jev-score-v2.";
            };
          };
        }
      );
      default = { };
      description = "Additional independent Gmail accounts sharing the local Jev-Style model cache.";
    };
  };

  config = mkIf cfg.enable {
    environment.systemPackages = [ package.cli ];

    systemd.tmpfiles.rules = [
      "d ${stateDir} 0700 rishabh users - -"
      "d ${stateDir}/models 0700 rishabh users - -"
    ] ++ map (name: "d ${stateDir}/${name} 0700 rishabh users - -") (builtins.attrNames enabledExtraAccounts);

    systemd.services = extraServices // {
      inbox-organizer-download = {
      description = "Download and verify pinned Jev-Style 2B v4 GGUF model for Inbox Organizer";
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];
      environment = {
        INBOX_ORGANIZER_STATE_DIR = stateDir;
        HF_HOME = "${stateDir}/models";
      };
      serviceConfig = {
        Type = "oneshot";
        User = "rishabh";
        Group = "users";
        WorkingDirectory = stateDir;
        ExecStart = "${package.cli}/bin/inbox-organizer download-model";
        UMask = "0077";
        TimeoutStartSec = "30min";
        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        ProtectHome = "read-only";
        ReadWritePaths = [ stateDir ];
      };
      };

      inbox-organizer = {
      description = "Local Jev-Style Gmail Inbox Organizer (${cfg.mode} mode)";
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];
      path = [
        pkgs.coreutils
        "/run/current-system/sw"
      ];
      environment = {
        INBOX_ORGANIZER_STATE_DIR = stateDir;
        INBOX_ORGANIZER_ACCOUNT = cfg.account;
        INBOX_ORGANIZER_MODE = cfg.mode;
        INBOX_ORGANIZER_MAX_MESSAGES = toString cfg.maxMessages;
        INBOX_ORGANIZER_THREADS = toString cfg.threads;
        OMP_NUM_THREADS = toString cfg.threads;
        HF_HOME = "${stateDir}/models";
        GOG_STATE_DIR = gogStateDir;
      };
      serviceConfig = {
        Type = "oneshot";
        User = "rishabh";
        Group = "users";
        WorkingDirectory = stateDir;
        ExecStart = "${package.cli}/bin/inbox-organizer run --mode ${cfg.mode}";
        UMask = "0077";
        TimeoutStartSec = "15min";
        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        ProtectHome = "read-only";
        ReadWritePaths = [
          stateDir
          gogStateDir
        ];
      };
      };

      inbox-organizer-watch = {
      description = "Local Jev-Style Gmail Inbox Organizer delta watcher (${cfg.mode} mode)";
      wantedBy = [ "multi-user.target" ];
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];
      path = [
        pkgs.coreutils
        "/run/current-system/sw"
      ];
      environment = {
        INBOX_ORGANIZER_STATE_DIR = stateDir;
        INBOX_ORGANIZER_ACCOUNT = cfg.account;
        INBOX_ORGANIZER_MODE = cfg.mode;
        INBOX_ORGANIZER_MAX_MESSAGES = toString cfg.maxMessages;
        INBOX_ORGANIZER_POLL_INTERVAL = toString cfg.pollInterval;
        INBOX_ORGANIZER_THREADS = toString cfg.threads;
        OMP_NUM_THREADS = toString cfg.threads;
        HF_HOME = "${stateDir}/models";
        GOG_STATE_DIR = gogStateDir;
      };
      serviceConfig = {
        Type = "simple";
        User = "rishabh";
        Group = "users";
        WorkingDirectory = stateDir;
        ExecStart = "${package.cli}/bin/inbox-organizer watch --mode ${cfg.mode} --interval ${toString cfg.pollInterval}";
        Restart = "on-failure";
        RestartSec = "10s";
        UMask = "0077";
        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        ProtectHome = "read-only";
        ReadWritePaths = [
          stateDir
          gogStateDir
        ];
      };
      };
    };

    systemd.timers = extraTimers // {
      inbox-organizer = {
        description = "Periodic reconciliation fallback for local Gmail Inbox Organizer";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnCalendar = cfg.interval;
          Persistent = true;
          RandomizedDelaySec = "3m";
          Unit = "inbox-organizer.service";
        };
      };
    };

    assertions = [
      {
        assertion = lib.hasPrefix "/srv/state/" stateDir;
        message = "Inbox Organizer state must live under /srv/state.";
      }
    ];
  };
}
