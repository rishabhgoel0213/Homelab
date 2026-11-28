# Server Codex Guidance

This Codex home is managed by Homelab. Edit this file in
`/home/rishabh/Projects/Homelab/components/codex/AGENTS.md`; the runtime copy lives at
`/srv/state/codex/AGENTS.md`.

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

## Server Context

- Agent sessions should run in durable projects under `/home/rishabh/Projects`
  (use `/home/rishabh/Projects/Homelab` for infrastructure).
- Read `/etc/agents/AGENTS.md` before server,
  NixOS, Cloudflare,
  Tailscale, Codex, backup, route, or service work.
- Route work to `/home/rishabh/Projects/Homelab`, other `/home/rishabh/Projects`, or
  `/home/rishabh/Documents`. Use `projectctl create <name>` when a new project
  is needed.
- Edit and commit infrastructure in Homelab, then run `just deploy` to push,
  fast-forward `/srv/ops`, and activate the server. Do not edit `/srv/ops` directly.
- Treat `/srv/state` as runtime state. Do not edit service state directly unless
  a runbook calls for it or the user explicitly asks.
- The user's weekly to-do board is at https://tasks.internal.therealrishabh.com
  (weeks run Sunday-Saturday). Use the `tasks` CLI (`tasks list`,
  `tasks add "fri: call dentist"`, `tasks done <id>`, `tasks call add_tasks
  --arguments -`). Check the week first and do not change the user's tasks
  unless asked.
- For read-only UMD Canvas course data mirrored at
  https://canvas.internal.therealrishabh.com, use the `canvas-bridge` CLI
  (`canvas-bridge courses`, `canvas-bridge upcoming`, `canvas-bridge outline
  <course-id>`, `canvas-bridge docs`, `canvas-bridge doc`, `canvas-bridge
  search <query>`, `canvas-bridge sync`).
- Use the shared CLIs on `PATH` instead of Codex-specific plugins: `gh`
  (GitHub), `cfctl`/`wrangler` (Cloudflare), `gog` (Gmail/Calendar/Drive/Docs/
  Sheets — never send email or delete/modify files or events without explicit
  confirmation), `apple-dev` (on-demand Mac Xcode/iOS Simulator cache), and
  `ardia` (Tailnet proxy to MacBook's Ardia browser CLI and `ardia browse`
  automation; run `ardia --homelab-status` to verify connectivity).
- Curated cross-agent user memory is managed at
  https://memory.internal.therealrishabh.com and auto-injected below under
  `## User Memory`. Use the `memory` CLI (`memory list`, `memory add -c
  <identity|preferences|ongoing|workflow> "..."`, `memory update <id> "..."`,
  `memory forget <id>`) only when the user explicitly asks to remember/forget
  something or shares a clearly durable personal preference/context. Prefer
  `memory update` over duplicates; never store secrets, temporary tasks (use
  `tasks`), one-off debugging details, or repo internals.
- To recall past T3 Code conversations across all projects (including archived
  threads) from any agent or terminal, use the read-only `t3-history` CLI
  (`t3-history search "<query>"`, `t3-history list`, `t3-history read
  <thread-id>`, `t3-history projects`). Inside T3 Code, use `t3_thread_read`
  when you need T3's clickable thread `link` format.
- Global cross-harness agent skills (Codex, Claude Code, Antigravity) are
  managed with the `skills` CLI (`skills list`, `skills add <source>`,
  `skills update`, `skills remove <name>`, `skills promote <name>`,
  `skills sync`, `skills doctor`). Declarative skills live in
  `components/skills/declarative.nix`; mutable tried skills live in
  `/srv/state/skills/installed`.

## Codex Configuration

- Edit the desired Codex config in `/home/rishabh/Projects/Homelab/components/codex/config/server.toml`.
- The managed runtime Codex home is `/srv/state/codex`.
- Do not make durable config changes only in `/srv/state/codex`; update
  Homelab's `components/codex` and deploy the committed change instead.

## Secrets

- Runtime secrets are outside Git in
  `/home/rishabh/.config/homelab/secrets.yaml`, encrypted with SOPS.
- Prefer the existing scripts such as `just secrets-edit`,
  `just cloudflare-store-token`, `just tailscale-store-oauth`, and
  `just codex-store-auth`.
- Never print, commit, or copy secret values into agent policy or task output.
