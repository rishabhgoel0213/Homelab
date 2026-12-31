# Inbox Organizer

Local, deterministic Gmail inbox organizer powered by `Jev-Style-2B-Decision-v4-GGUF` (`Q8_0`, running on CPU via `llama.cpp`'s `jev-score-v2`) and the authenticated `gog` CLI.

## Architecture

- **No remote email inference**: all classification runs locally on `nixos-pc` CPU (zero GPU VRAM usage, no conflict with `qwen-image-2.1`).
- **Typed probability decisions + deterministic rules**: the local decision model scores `category` (`important`, `receipt`, `low_priority`, `keep_inbox`) and `protected` (`noul`) in a single pass over sanitized, bounded email metadata/text.
- **Hard protection guardrails**: `STARRED`, self-sent/`SENT`, protected domains (`umd.edu`, `cern.ch`, `login.gov`, medical/Labcorp/PatientPop, `accounts.google.com`), security/2FA/verification notices, medical/health mail, legal/housing/terms/plan-change notices, active travel, billing/action warnings, and direct messages/invitations are never archived.
- **Non-destructive**: no delete, trash, send, or draft code paths exist.
- **State & reversible audit log**:
  - Processed-message SQLite DB: `/srv/state/inbox-organizer/state.db`
  - Append-only reversible audit log: `/srv/state/inbox-organizer/audit.jsonl`
  - Latest run summary: `/srv/state/inbox-organizer/last-run.json`
- **Schedule**: `inbox-organizer.timer` runs every 3 hours (`00/3:00:00`, `Persistent=true`).

## CLI & Operations

```bash
inbox-organizer status
inbox-organizer audit --limit 20
inbox-organizer run --mode shadow --max 50
inbox-organizer revert <run_id|message_id> [--dry-run]
```

## Shadow Mode & Safe Cutover

The service deploys in `mode = "shadow"` by default so it can run alongside the existing T3 Code Inbox Organizer without dual writers. Once shadow-mode audit logs are verified:

1. Pause/disable the existing T3 Code Inbox Organizer scheduled task.
2. Set `homelab.inboxOrganizer.mode = "live";` in `hosts/nixos-pc/default.nix`.
3. Commit and run `just deploy` from `/home/rishabh/Projects/Homelab`.
