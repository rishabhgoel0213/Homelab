# Antigravity

Google's Antigravity CLI (`agy`) is installed alongside Codex and Claude Code.
T3 Code's Antigravity provider runs the same pinned CLI via `agy acp`.
Activation merges MCP definitions and global rules and preserves credentials,
preferences and sessions. It does not sign you in.

## State

`agy` always uses `$HOME/.gemini`. On the server, activation links
`/home/rishabh/.gemini` to `/srv/state/antigravity`, so its state lives under
`/srv/state` like Claude's. Activation never replaces an existing `~/.gemini`;
it warns if the link is missing. Settings are in
`~/.gemini/antigravity-cli/settings.json`.

T3 keeps its own per-instance Antigravity profiles (`GEMINI_HOME`) under
`/srv/state/t3code`, so T3 and terminal sign-ins are separate.

## Initial login

Terminal:

```sh
ssh -t rishabh@nixos-pc
cd /home/rishabh/Projects/Homelab
agy
```

Follow the Google sign-in prompt in that terminal. In T3, open Settings →
Providers → Antigravity and choose **Sign in with Google**. Activation enables
the provider once and points it at the T3 wrapper's Nix store path, so T3
re-probes after every runtime update. If you disable it in T3 later,
activation leaves it disabled. No T3 restart is required.

After migrating from the standalone ACP server, use **Sign in with Google**
once in T3. The CLI uses its own OAuth storage in the instance profile.
Leave the old ACP credential and the separate terminal login in place.

On the Mac, run `agy` and sign in separately. Credentials are not copied between
hosts.

## Updates and Mac delivery

`antigravity-auto-update.timer` runs daily at 06:30, after T3's 06:00 update.
It uses the shared Homelab lock and the clean-checkout/commit/push/deploy flow.

- The CLI follows Google's latest manifests for `linux_amd64` and
  `darwin_arm64`. Both must report the same version, and their sha512 values
  are pinned in `release.nix`.
- The T3 wrapper build checks `agy --version` and `agy acp --help` against the
  Linux CLI. Keep the executable named `agy` because T3 checks the basename
  before starting the provider.

Validation failure restores unchanged candidate pins. A fresh Brick check is
required before release edits; privileged deployment remains broker guarded.

The server publishes a signed Mac Nix output with `just antigravity-publish-mac`.
The Mac's `antigravity-update` launch agent checks every 30 minutes and at login.
It verifies the server signature, Google's Developer ID signature and the CLI
version before atomically selecting a profile; previous generations remain
available. Running sessions are not restarted. After the initial Darwin
activation, binary updates do not require another full activation.

`agy` has no documented switch to disable its background self-updater. Its
binary is in the read-only Nix store, so it cannot replace itself; Nix pins are
the only update path.

## Runtime notes

- On the server, `agy` and T3's Antigravity ACP runtime use a loopback HTTPS
  proxy. Connections to Gemini Code Assist model endpoints use the physical
  uplink (`wlo1`). The proxy uses the normal host route for other HTTPS
  destinations and leaves TLS end-to-end.
- The T3-only wrapper forwards CLI arguments, including T3's isolated profile
  directories. It appends the live global instructions and user memory to ACP
  session-open requests while preserving T3's own system prompt.
- T3 needs Node.js on its service PATH for Antigravity; the T3 module provides it.

## MCP and rules

Homelab tools (`canvas-bridge`, `gog`, `memory`, `skills`, `ardia`) are exposed as plain CLIs rather than
MCP servers. Activation prunes retired Homelab-managed entries from
`~/.gemini/config/mcp_config.json` while keeping any user-configured servers
intact. The shared server agent policy (`platform/nixos/global-agents.md`) is installed
as `~/.gemini/config/AGENTS.md`. On the MacBook, `darwin.nix` installs the
lightweight Mac policy (`platform/darwin/mac-agents.md`) into
`~/.gemini/config/AGENTS.md` (matching Codex and Claude).

Checks: `just check`, Linux system build, `just darwin-eval`, native CLI probes.
End-to-end model requests require Google sign-in.
