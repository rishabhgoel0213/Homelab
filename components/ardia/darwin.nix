{
  config,
  lib,
  pkgs,
  macbookPackages,
  ...
}:

let
  cfg = config.homelab.ardia;

  spaceType = lib.types.submodule {
    options = {
      key = lib.mkOption {
        type = lib.types.str;
        description = "Stable identifier used to track this Space across renames.";
      };
      name = lib.mkOption {
        type = lib.types.str;
        description = "Display name of the Ardia Space (profile).";
      };
      color = lib.mkOption {
        type = lib.types.nullOr (
          lib.types.enum [
            "plum"
            "blue"
            "purple"
            "pink"
            "red"
            "orange"
            "yellow"
            "green"
            "neutral"
          ]
        );
        default = null;
        description = "Ardia preset colour for the Space.";
      };
      icon = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Optional emoji icon for the Space.";
      };
      default = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Whether this Space is Ardia's default profile.";
      };
      criteria = lib.mkOption {
        type = lib.types.str;
        default = "";
        description = "Jev auto-space routing criteria for this Space.";
      };
    };
  };

  python = pkgs.python3.withPackages (ps: [
    ps.httpx
    ps.h2
  ]);

  hookClient =
    pkgs.runCommand "ardia-hook-client"
      {
        nativeBuildInputs = [ pkgs.stdenv.cc ];
      }
      ''
        mkdir -p "$out/bin"
        "$CC" -O2 -Wall -Wextra -Werror -o "$out/bin/ardia-hook-client" ${./router/hook_client.c}
      '';

  spaceRouterCli = pkgs.writeShellScriptBin "ardia-space-router" ''
    export ARDIA_ROUTER_CONFIG=/etc/ardia/homelab-config.json
    exec ${python}/bin/python3 ${./router/daemon.py} "$@"
  '';

  hooksRunnerWrapper = pkgs.writeShellScript "ardia-hooks-runner" ''
    set -eu
    export PATH="$HOME/.local/bin:/run/current-system/sw/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    ardia_bin="$HOME/.local/bin/ardia"
    if [ ! -x "$ardia_bin" ]; then
      # Command Line plugin not installed yet; wait before launchd retries.
      sleep 15
      exit 0
    fi
    # Ensure managed hooks.json exists before ardia hooks run reads it.
    /run/current-system/sw/bin/ardia-space-router install-hooks >/dev/null 2>&1 || true
    exec "$ardia_bin" hooks run
  '';

  configPayload = {
    spaces = map (s: {
      inherit (s)
        key
        name
        color
        icon
        default
        criteria
        ;
    }) cfg.spaces;
    router = {
      enable = cfg.router.enable;
      endpoint = cfg.router.endpoint;
      syncDeadlineMs = cfg.router.syncDeadlineMs;
      asyncTimeoutSeconds = cfg.router.asyncTimeoutSeconds;
      hostCacheTtlSeconds = cfg.router.hostCacheTtlSeconds;
      pageCacheTtlSeconds = cfg.router.pageCacheTtlSeconds;
      bypassTtlSeconds = cfg.router.bypassTtlSeconds;
      hookClientBin = "/run/current-system/sw/bin/ardia-hook-client";
    };
  };
in
{
  options.homelab.ardia = {
    spaces = lib.mkOption {
      type = lib.types.listOf spaceType;
      default = [
        {
          key = "default";
          name = "Default";
          color = "blue";
          default = true;
          criteria =
            "General everyday browsing, web searches, reference docs, news, "
            + "homelab/infrastructure (*.internal.therealrishabh.com, GitHub, "
            + "NixOS, Linux, programming documentation), AI tools, or anything "
            + "that does not strongly belong in School or Personal.";
        }
        {
          key = "school";
          name = "School";
          color = "purple";
          default = false;
          criteria =
            "University coursework, UMD / University of Maryland, ELMS, Canvas, "
            + "Testudo, Piazza, Gradescope, Overleaf, CMSC/PHYS/MATH classes, "
            + "lectures, textbooks, assignments, academic papers, arXiv, LHCb "
            + "and physics research portals, and student administration.";
        }
        {
          key = "personal";
          name = "Personal";
          color = "green";
          default = false;
          criteria =
            "Personal email, personal social media, entertainment, streaming, "
            + "leisure YouTube videos, shopping, travel, banking, personal "
            + "finances, bills, healthcare, messaging, and private personal life.";
        }
      ];
      description = "Declarative Ardia Spaces (isolated profiles/cookie jars) and Jev routing criteria.";
    };

    router = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable pre-load Jev auto-space routing via Ardia decide hooks.";
      };
      endpoint = lib.mkOption {
        type = lib.types.str;
        default = "https://zen-router.internal.therealrishabh.com";
        description = "Base URL of the Homelab Jev space router service.";
      };
      syncDeadlineMs = lib.mkOption {
        type = lib.types.ints.between 50 220;
        default = 185;
        description = "Max milliseconds to wait synchronously before cancelling/dropping and deferring the open.";
      };
      asyncTimeoutSeconds = lib.mkOption {
        type = lib.types.number;
        default = 2.5;
        description = "Max seconds to await a cold Jev classification after pre-load cancel/drop.";
      };
      hostCacheTtlSeconds = lib.mkOption {
        type = lib.types.ints.positive;
        default = 21600;
        description = "Local Mac cache TTL for single-topic host classifications.";
      };
      pageCacheTtlSeconds = lib.mkOption {
        type = lib.types.ints.positive;
        default = 900;
        description = "Local Mac cache TTL for multi-topic page classifications.";
      };
      bypassTtlSeconds = lib.mkOption {
        type = lib.types.number;
        default = 6.0;
        description = "Loop-prevention bypass window for router-initiated opens.";
      };
    };
  };

  config = {
    environment.systemPackages = [
      macbookPackages.ardia
      hookClient
      spaceRouterCli
    ];

    environment.etc."ardia/homelab-config.json".text = builtins.toJSON configPayload;

    # Sparkle reads NSUserDefaults for the app's CFBundleIdentifier
    # (com.ardia.browser). Disable automatic self-updates outside Ardia.app so
    # the Nix-managed bundle stays immutable and its vendor signature remains
    # intact.
    system.defaults.CustomSystemPreferences."/Library/Preferences/com.ardia.browser" = {
      SUEnableAutomaticChecks = false;
      SUAutomaticallyUpdate = false;
    };

    launchd.user.agents.ardia-space-router = {
      serviceConfig = {
        Label = "com.therealrishabh.ardia.space-router";
        ProgramArguments = [
          "${spaceRouterCli}/bin/ardia-space-router"
          "serve"
        ];
        RunAtLoad = true;
        KeepAlive = true;
        ThrottleInterval = 5;
        LimitLoadToSessionType = "Aqua";
        ProcessType = "Interactive";
        StandardOutPath = "/tmp/ardia-space-router.log";
        StandardErrorPath = "/tmp/ardia-space-router.err";
      };
    };

    launchd.user.agents.ardia-hooks = lib.mkIf cfg.router.enable {
      serviceConfig = {
        Label = "com.therealrishabh.ardia.hooks";
        ProgramArguments = [ "${hooksRunnerWrapper}" ];
        RunAtLoad = true;
        KeepAlive = true;
        ThrottleInterval = 10;
        LimitLoadToSessionType = "Aqua";
        ProcessType = "Interactive";
        StandardOutPath = "/tmp/ardia-hooks.log";
        StandardErrorPath = "/tmp/ardia-hooks.err";
      };
    };
  };
}
