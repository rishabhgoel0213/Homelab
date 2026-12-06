# Homelab agent guidance

## Brick gate for system changes

- Before starting a request to change server or Mac system configuration, first
  read `http://100.73.159.103:1022/state` over Tailscale (for example,
  `curl --noproxy '*' --fail --silent --max-time 3 http://100.73.159.103:1022/state`).
  This applies before editing desired system configuration and before changing
  deployed Nix state, services, privileges, routes, or managed agent settings.
- Proceed only with a valid response containing `schema: 1`, `state: "unbricked"`,
  `latchedBricked: false`, and a finite numeric `ageSeconds` between 0 and 3.
  Recheck immediately before deployment or any privileged system mutation;
  an earlier observation is not continuing authorization.
- If Brick is enabled, tell the user: "Brick is enabled, so I cannot proceed
  with system changes or update the deployed server/Mac state. Unbrick your
  phone and I can check again." Stop the system-changing work.
- If the endpoint is unreachable, stale, malformed, or reports unknown state,
  explain that the Brick state cannot be verified and system changes are paused.
  Do not treat a failed check as unbricked. Do not bypass the guard, use an
  existing root session to evade it, or ask for the paper recovery secret.
- This rule applies even before the administrative broker is enrolled. It does
  not restrict ordinary project-file reading/writing, unprivileged execution,
  or read-only diagnostics. Do not claim those activities are blocked.

## Edit, commit, publish, deploy

- Start infrastructure and agent sessions in `/home/rishabh/Projects/Homelab`,
  the development clone of `https://github.com/rishabhgoel0213/Homelab.git`.
  `/srv/ops` is the deployment checkout. Do not edit configuration there or
  create Git worktrees. `/srv/ops/agents` is retired. The operator recipe file
  is `Justfile` (capital `J`).
- Before editing, inspect Git status, preserve unrelated work, and update a
  clean `main` with `git fetch origin` and `git merge --ff-only origin/main`.
- Make code, configuration, policy, and runbook changes in Homelab. Run the
  narrow relevant checks, `just check`, and `just build` (or `nix build --no-link`
  to keep build outputs out of Git); stage new files before Nix builds.
- Commit the requested changes. When the user requests implementation of a
  server configuration change, commit and deploy it immediately unless they
  explicitly request a proposal, review, or preparation without deployment.
- Run `just deploy` from Homelab. It validates the clean commit, pushes it to
  origin/main, fast-forwards `/srv/ops` to that exact commit, and runs
  `just switch` there. Never force-push, reset dirty checkouts, or deploy
  uncommitted changes. Fix failed checks or divergence without losing work.
- **Sandboxed / `NoNewPrivs: 1` agent shells (e.g., Antigravity in T3 Code):**
  If `grep -q 'NoNewPrivs:\s*1' /proc/self/status`, `tools/admin`
  (`brick-admin`/`sudo`), `just deploy`, and `just secrets-edit` cannot elevate.
  Do not spend turns debugging `sudo`: validate unprivileged with `just check`,
  `just darwin-eval` (when touching Darwin), and `just build` (unprivileged
  `nixos-rebuild build --no-link`), commit cleanly on `main`, and hand off
  `cd /home/rishabh/Projects/Homelab && just deploy` to the user.
- Codex, Claude, Antigravity, and T3 automatic package updates use the same
  development clone, commit/push/deploy sequence, and deployment lock. They defer
  while either checkout is dirty. A failed push or deployment leaves its commit
  for retry.
- Server deployment, Darwin evaluation/builds, and Mac activation are distinct.
  Activate the Mac only when requested using `MACBOOK_DEPLOY_CONFIRM=deploy just darwin-deploy`
  and the existing Darwin runbooks. For ordinary Mac inspection or diagnostics,
  prefer T3 Code's linked MacBook environment (`t3_environment_links` +
  `delegate_task` with `target.environmentId`) over direct SSH.
- Do not restart Codex or another live service unless requested or unavoidable
  for the requested operation; report the actual activation and verification.

## Locations and project tools

- `/etc/agents/AGENTS.md` is the deployed copy of this policy; read the nearest
  project-local `AGENTS.md` too. Cross-project CLIs (`canvas-bridge`, `gog`,
  `memory`, `t3-history`, `skills`, `ardia`, `gh`, `cfctl`/`wrangler`,
  `apple-dev`), MacBook routing, and browser routing rules live in
  `platform/nixos/global-agents.md`, which is injected globally across Codex,
  Claude Code, and Antigravity.
- Durable software, forks, research, original inputs, notes, notebooks, figures,
  and generated artifacts belong in their existing project under
  `/home/rishabh/Projects`. Durable non-code output belongs in the appropriate
  existing directory under `/home/rishabh/Documents`.
- Never create task output, clones, downloads, build trees, or temporary files
  directly in `/home/rishabh`. Resolve an existing canonical project first;
  use `/tmp` for temporary work. Do not make parallel task workspaces.
- Inspect `projectctl list` and `projectctl show <name>` before project writes.
  Use `projectctl create <name>` for a new durable project. Every top-level
  Projects directory is discoverable without metadata; `projectctl init` or
  `create` adds `project.toml`, a standard layout, and a project-owned Nix
  environment without overwriting existing `flake.nix`, `AGENTS.md`, or
  `.gitignore`.
- Launch with `projectctl session <name> codex` (or `claude` / `antigravity`);
  run commands with `projectctl exec <name> -- <command>` or use
  `projectctl shell <name>`. Projects with a flake use their development shell
  by default. Use `--direct` only when the host environment is intended.
- `projectctl jupyter <name>` prints a direct JupyterLab link and, for a
  Nix-backed Python project, registers a kernel in that project's environment.
  `--no-kernel` prints the link without changing Jupyter runtime state.
- `/srv/state` is runtime service data, not configuration source. Do not edit
  live service state unless a runbook calls for it or the user explicitly asks.
  Do not create second global agent homes.
- `/srv/workspace` is retired. `/home/rishabh/Documents/Codex` is a legacy
  artifact collection, not the native Codex session store; add no projects there.

## Server, agent configuration, and secrets

- Host: `nixos-pc`, NixOS `x86_64-linux`; primary user `rishabh`, timezone
  `America/New_York`. Caddy owns HTTP routing, Cloudflare Tunnel owns public
  ingress, and Tailscale/CoreDNS provide private `*.internal.therealrishabh.com`.
- Enter the infrastructure shell with `nix develop` in Homelab. For one-off
  tools use `with-nix shell --inputs-from /home/rishabh/Projects/Homelab
  nixpkgs#<package> --command <command>`. Component runbooks remain authoritative
  for service details, bootstrap, recovery, and narrow validation.
- Personal website / Quarto blog CLI: `blogctl` (`list`, `new`, `import-notebook`,
  `preview`, `build`, or `just blog-build`).
- Desired agent harness configuration lives in Homelab and deploys through Git
  and Nix (never make durable edits directly under `/srv/state`):
  - Global prompts: `platform/nixos/global-agents.md` (server) and
    `platform/darwin/mac-agents.md` (MacBook).
  - Harness modules: `components/codex` (`config/server.toml`, `/srv/state/codex`),
    `components/claude` (`/srv/state/claude`), `components/antigravity`
    (`/srv/state/antigravity`), and `components/t3code` (`/srv/state/t3code`).
- Secrets stay outside Git in SOPS-encrypted
  `/home/rishabh/.config/homelab/secrets.yaml`. Never print, commit, or copy
  secret values into policy, command arguments, logs, or task output. Prefer
  `just secrets-edit`, `just cloudflare-store-token`, `just tailscale-store-oauth`,
  and `just codex-store-auth` over ad hoc secret handling.
