# Ardia Browser (MacBook + Tailnet Controls + Pre-Load Jev Space Router)

This component packages Ardia for `macbook`, exposes Ardia's full terminal/CDP
browser controls over Tailscale to agents on `nixos-pc`, manages declarative
Spaces (`Default`, `School`, `Personal`), and wires Ardia's pre-load decide
hooks into Homelab's Jev auto-space router (`https://zen-router.internal.therealrishabh.com`).

## Architecture

1. **Tailnet CLI (`components/ardia/nixos.nix` + `bin/ardia-remote.py`)**
   - Installs `ardia` on `nixos-pc` `PATH`.
   - Proxies all `ardia` subcommands (`tabs`, `groups`, `apply`, `call`,
     `methods`, `windows`, `events`, `browse ...`, `--skill`) over multiplexed
     Tailscale SSH (`ControlMaster=auto`, `ControlPersist=120s`) to the
     MacBook's official Apple-signed `~/.local/bin/ardia` binary — avoiding
     macOS control-socket doorbell prompts.
   - Transparently syncs local file paths for `ardia browse screenshot`,
     `ardia browse pdf`, `ardia browse snapshot --with-screenshot`, and
     `ardia browse upload`.
   - Run `ardia --homelab-status` from `nixos-pc` to inspect SSH, CLI,
     control-socket, and space-router status.

2. **Declarative Spaces (`components/ardia/darwin.nix` + `router/daemon.py`)**
   - Spaces are declared in `homelab.ardia.spaces` (default: `Default`,
     `School`, `Personal`) and written to `/etc/ardia/homelab-config.json`.
   - Each Space is reconciled idempotently as an isolated Ardia profile
     (without `shareDataWith`) so every Space maintains its own separate cookie
     jar and sessions.
   - Extra user-created profiles are preserved at the end of the sidebar and
     never deleted.
   - Run `ardia-space-router sync` on the MacBook to force an immediate sync.

3. **Pre-Load Jev Auto-Space Routing (`router/hook_client.c` + `router/daemon.py`)**
   - `ardia-space-router` runs as a macOS LaunchAgent
     (`com.therealrishabh.ardia.space-router`) serving a local Unix socket at
     `~/.cache/ardia-space-router/router.sock` and keeping a persistent HTTP/2
     connection + local TTL cache to `https://zen-router.internal.therealrishabh.com/route`.
   - `com.therealrishabh.ardia.hooks` runs `~/.local/bin/ardia hooks run`,
     invoking the compiled C client `/run/current-system/sw/bin/ardia-hook-client`
     (~1–2 ms overhead, stable path so Ardia's hook approval hash never drifts
     across `darwin-rebuild`).
   - **Zero wrong-space cookie loads:**
     - Cached hosts (<2 ms) and fast Jev replies (<185 ms) answer directly
       before any HTTP request fires (`{"profile": ..., "open": "tab"}` on
       `link.opening`; `{"cancel": true}` + open in target Space on `tab.opening`).
     - Cold Jev calls still in flight at ~185 ms return `{"drop": true}` or
       `{"cancel": true}` *before* Ardia's 250 ms decide deadline so the site
       never loads in the wrong Space, then open directly in the routed Space
       once Jev responds (with a 6 s loop-prevention bypass entry).

## One-Time Ardia UI Setup (Required by Ardia's Security Model)

Ardia deliberately prevents config files from turning on CLI control or
approving program decide hooks without explicit UI consent. After deploying:

1. **Install the official Command Line plugin:**
   Open Ardia → **Settings → Plugins → Command Line → Install** (enables
   `cliControl` and installs the Apple-signed `~/.local/bin/ardia` binary).
2. **Approve the two managed decide hooks:**
   Open Ardia → **Settings → Advanced → Automation** and approve
   `homelab-jev-tab-router` and `homelab-jev-link-router`.
   Because both point at the stable `/run/current-system/sw/bin/ardia-hook-client`
   path, you only need to approve them once.
