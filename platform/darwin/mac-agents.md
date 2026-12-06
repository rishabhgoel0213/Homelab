# Homelab MacBook Agent Guidance

This MacBook is declaratively managed by `nix-darwin` from
`nixos-pc:/home/rishabh/Projects/Homelab` (`hosts/macbook/default.nix`). Edit
this file in `platform/darwin/mac-agents.md` in Homelab.

## Brick gate for system changes

- Before starting a request to change Mac or server system configuration, first
  read `http://100.73.159.103:1022/state` over Tailscale (for example,
  `curl --noproxy '*' --fail --silent --max-time 3 http://100.73.159.103:1022/state`).
  This applies before editing desired system configuration and before changing
  deployed Nix state, services, LaunchAgents, privileges, or managed settings.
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
- This rule does not restrict ordinary project-file reading/writing,
  unprivileged execution, or read-only diagnostics.

## MacBook Context

- System packages, LaunchAgents, `/Applications/Nix Apps`, and
  `/Applications/Nix Background Apps` are managed by `nix-darwin`. Do not edit
  managed LaunchAgents or system files ad hoc; make durable changes in Homelab
  on `nixos-pc` and deploy with `MACBOOK_DEPLOY_CONFIRM=deploy just darwin-deploy`.
- Durable local projects live under `/Users/rishabhgoel/Projects` (select
  projects sync with `nixos-pc` via Syncthing and `projectctl`).
- Available local CLIs include `projectctl`, `cmsc216` (Zaratan sync/pull/run/test),
  `gog` (Google Workspace — never send email or delete/modify files or Calendar
  events without explicit confirmation), `apple-dev`, `t3` / `t3code-restart`,
  and Ardia (`~/.local/bin/ardia`; declarative Spaces: `Default`, `School`,
  `Personal`).
- Server-only services and CLIs (`canvas-bridge`, `memory`, `t3-history`,
  `skills`, Homelab `just deploy`) live on `nixos-pc` (accessible via T3 Code
  linked environments).
- Never print, commit, or copy secret values into output or policy files.
