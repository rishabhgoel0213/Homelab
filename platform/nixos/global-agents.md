# Homelab Global Agent Guidance

This file is the shared global instruction policy for Codex, Claude Code, and
Antigravity on `nixos-pc`. Edit it in
`/home/rishabh/Projects/Homelab/platform/nixos/global-agents.md`; NixOS
activation installs it into `/srv/state/codex/AGENTS.md`,
`/srv/state/claude/CLAUDE.md`, and `/srv/state/antigravity/config/AGENTS.md`
(with curated `## User Memory` appended automatically).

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

## MacBook & Remote Environments

- To inspect, diagnose, or run tasks on the user's MacBook, check
  `t3_environment_links` first and use T3 Code's linked environment
  (`delegate_task` with `target.environmentId`, or pass `environmentId` to T3
  tools). Note that the user may refer to this feature as "T3 devices", whereas
  T3's `device_*` tools (`device_list`/`device_open`) are for iOS Simulators
  and Android Emulators only.
- Do **not** SSH directly to `macbook.tail2f4d27.ts.net` for Mac diagnostics or
  local tasks unless: (1) the linked Mac T3 environment is unreachable or fenced
  (state that explicitly before falling back), or (2) a documented deployment or
  wrapper tool requires SSH (`MACBOOK_DEPLOY_CONFIRM=deploy just darwin-deploy`,
  `projectctl sync deploy macbook`, `apple-dev`, or `ardia`).
- When delegating tasks to the MacBook environment, include any relevant
  Brick-gate or safety constraints in the child `task` prompt.

## Browser Routing

- **Public static pages / docs:** use web fetch or web search (no browser).
- **T3 `preview_*` tools:** use for a shared live browser tab inside T3
  (especially from mobile/web), local dev previews, or interactive handoffs
  where the user watches or takes control.
- **`ardia` CLI (`ardia --homelab-status`):** use for inspecting or automating
  the user's live MacBook browser, Space-isolated logins (`Default`, `School`,
  `Personal`), or sites that reject `chrome-headless-shell`. Key subcommands:
  `ardia tabs --json`, `ardia windows`, `ardia call profiles.list` (not
  `ardia profiles`), and `ardia browse open|snapshot -i|fill|click|screenshot|close`.
  Use `ardia browse snapshot find <query>` for focused results and
  `ardia browse wait --text <text>` for condition-based waits.

## Server Context & Shared CLIs

- Agent sessions should run in durable projects under `/home/rishabh/Projects`
  (use `/home/rishabh/Projects/Homelab` for infrastructure) or
  `/home/rishabh/Documents`. Use `projectctl create <name>` for a new durable
  project. Use `projectctl exec --clean-stdout <name> -- <command>` for
  parseable output and `projectctl capabilities --json` for discovery.
- Read `/etc/agents/AGENTS.md` before server, NixOS, Darwin, Cloudflare,
  Tailscale, backup, route, or service work. Edit and commit infrastructure in
  `/home/rishabh/Projects/Homelab`, then run `just deploy` (never edit
  `/srv/ops` directly; treat `/srv/state` as runtime state).
- Shared cross-harness CLIs available on `PATH`:
  - **UMD Canvas (`canvas-bridge`):** read-only local mirror at
    https://canvas.internal.therealrishabh.com. Use exact arguments:
    `canvas-bridge courses [--all]`, `canvas-bridge upcoming [--days <n>]`,
    `canvas-bridge outline <course_id>`,
    `canvas-bridge docs --course-id <id> [--kind <kind>]`,
    `canvas-bridge doc <course_id> <kind> <object_id>`,
    `canvas-bridge search <query> [--course-id <id>]`,
    `canvas-bridge sync [--course-id <id>]`. For local reads use a course code
    or ID. Use `canvas-bridge grades PHYS313 --fields title,score,points_possible`,
    `canvas-bridge search --course-id PHYS371 --any "exam 2" midterm` or
    `canvas-bridge doc <course> file <id1> <id2>`. Check `canvas-bridge status`
    for sync gaps before concluding a file is absent.
  - **Local documents:** `doc search <file-or-directory> --any "exam 2" midterm`
    searches PDF pages and Markdown/text recursively with cached PDF extraction.
    Check stderr for unreadable files. No OCR.
  - Prefer native bulk queries over scripting repeated lookups. Canvas docs,
    grades and search, local document search and T3 list/search/read support
    `--all`, `--fields a,b` and `--jsonl`. Check subcommand help for details.
  - **Google Workspace (`gog`):** use `--json --select <fields>` for compact
    output, Gmail search `--all` for every page, Drive `search --raw-query`
    for native filters. The CLI covers `gmail`, `calendar`, `drive`, `docs`,
    `sheets`, `slides`, `contacts`, and `tasks` (does **not** cover Google
    Photos; pass `--json` for scripting). Check Drive proactively when searching
    personal documents. Never send email, trash/delete Drive files, or modify
    Calendar events without explicit user confirmation.
  - **GitHub / Cloudflare / Mac tools:** `gh` (authenticated as
    `rishabhgoel0213`), `cfctl`/`wrangler`, `apple-dev` (on-demand Mac
    Xcode/iOS Simulator cache), `ardia` (Tailnet MacBook browser CLI), and
    `phone-app` (Tailnet virtual-display controller for user-allowlisted Android
    apps on `pixel-10`, e.g., `phone-app status|apps|open youtube-music|screenshot|tree|tap|swipe|text|key|close`; audio stays local on the phone).
  - **Curated memory (`memory`):** managed at
    https://memory.internal.therealrishabh.com and auto-injected below under
    `## User Memory`. Use `memory list`, `memory add -c <identity|preferences|ongoing|workflow> "..."`,
    `memory update <id> "..."`, `memory forget <id>` only when the user asks or
    shares durable personal context. Keep entries atomic and `<= 300` chars;
    prefer `memory update` over duplicates; never store secrets, temporary
    to-dos, one-off debugging details, or repo internals.
  - **Past T3 chats (`t3-history`):** read-only recall across all projects
    including archived threads (`t3-history search "<query>"`, `t3-history list`,
    `t3-history read <id> --max-chars <n>`, `t3-history projects`). Use
    `t3-history search --role user --any lease "University View"` for variants,
    `t3-history read <id1> <id2> --last 5` for several recent excerpts. Prefer
    `t3-history` or `t3_thread_read` over querying
    `/srv/state/t3code/userdata/statev2.sqlite` directly unless inspecting
    internal tool/run telemetry. Inside T3 Code, use `t3_thread_read` when you
    need verbatim clickable thread `link`s.
  - **Global skills (`skills`):** cross-harness skill manager (`skills list`,
    `skills show <name>`, `skills add <source>`, `skills update`,
    `skills remove <name>`, `skills promote <name>`, `skills sync`,
    `skills doctor`). Declarative skills live in
    `components/skills/declarative.nix`; mutable installs live in
    `/srv/state/skills/installed`.
- **T3 Code operational notes:**
  - When creating scheduled tasks (`schedule_task`) on non-Git or
    Syncthing-synced projects (such as `fall-2026`), verify `workspaceStrategy`
    is `root` (not `worktree`) and smoke-test with `run_scheduled_task_now`.
  - When a login, API key, or pairing secret must be entered interactively by
    the user in T3 Code, use `request_secret` (`delivery: "file"`) rather than
    asking in chat or building ad-hoc web forms.

## Secrets

- Runtime secrets stay outside Git in SOPS-encrypted
  `/home/rishabh/.config/homelab/secrets.yaml`.
- Prefer the existing scripts such as `just secrets-edit`,
  `just cloudflare-store-token`, `just tailscale-store-oauth`, and
  `just codex-store-auth`.
- Never print, commit, or copy secret values into agent policy or task output.
