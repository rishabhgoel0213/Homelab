# Phone Virtual-Display App Control (`phone-app`)

Tailnet-only CLI for T3 Code agents to launch and control a user-allowlisted Android
app on its own isolated virtual display via `sensor-server-extended` on `pixel-10`.

## Security & Design

- **Tailnet-only + Bearer auth:** `phone-app` verifies that the target resolves
  exclusively to Tailscale addresses (`100.64.0.0/10` or `fd7a:115c:a1e0::/48`),
  bypasses proxies (`http_no_proxy=["*"]`), and authenticates with
  `/run/secrets/remote-phone-token`.
- **No ADB/shell access for agents:** `nixos-pc` has zero ADB access to the phone.
  On the phone, `sensor-server-extended` binds a narrow, typed Shizuku `UserService`
  exposing only virtual-display lifecycle, allowlisted app launch, display-scoped
  input injection, and top-component inspection.
- **Independent on-device enforcement:** The allowlist, permanent security denylist
  (Brick, Settings, Shizuku, SystemUI, installers, GrapheneOS system apps, Sensor
  Server), lock-screen gate, Brick gate, and foreground-package containment are all
  enforced inside `sensor-server-extended` on the phone.
- **Audio stays local:** No audio capture or streaming occurs; apps like YouTube
  Music play directly through the phone's local audio output.
- **No interference with normal phone use:** The app renders on its own virtual
  display (`VIRTUAL_DISPLAY_FLAG_OWN_CONTENT_ONLY | VIRTUAL_DISPLAY_FLAG_DESTROY_CONTENT_ON_REMOVAL | VIRTUAL_DISPLAY_FLAG_OWN_FOCUS`),
  leaving the phone's main screen untouched and tearing down on close, idle timeout,
  lock, Brick activation, revocation, or the notification **Stop session** button.

## Commands

```bash
phone-app status
phone-app apps
phone-app open youtube-music
phone-app screenshot /tmp/ytm.jpg
phone-app tree
phone-app tap 648 124
phone-app text "Daft Punk" --submit
phone-app swipe 360 900 360 300
phone-app key play_pause
phone-app close
```

## Tailnet APK Distribution

Signed in-place updates for `sensor-server-extended` are hosted privately over
Tailscale HTTPS at `https://phone-apk.internal.therealrishabh.com/` from
`/srv/state/phone-app/releases/` (403 outside Tailnet).

## Short tasks with phone-agent

Run on nixos-pc as rishabh, with the phone unlocked and unbricked.

```bash
phone-agent ytm 'Navigate to the Charts page through Search'
phone-agent ytm 'Open the Library tab' --check library
components/phone-app/benchmark qwen astra
```

Use ytm, youtube-music or an installed package from `phone-app apps`. Each
task owns and closes a fresh virtual display. It refuses an existing CLI
session. Closing a display does not guarantee playback stops or continues.
No listener or accessibility permission is required. The 60 second budget
covers model decisions, with extra time possible for phone I/O and cleanup.
At most nine actions or waits are allowed. Use only low-risk tasks. Taps
can change app state and the prompt is not a security barrier.

Cerebras receives the full goal, package, actions and positions of words
matching a fixed vocabulary or the goal. Never put secrets in goals. OCR
runs locally on private RAM-backed frames. Unknown labels and icons can be
missed. Astra uses a fresh ephemeral Codex Low invocation per observation
with the same filtered state. Its total input includes Codex context and
cached tokens. Results count dispatched inputs, excluding open, close,
observations and waits. A done result is a model claim. Optional checks
independently match the last screen before teardown. The benchmark covers
navigation only. Check status and verified together for each trial.

For initial deployment, run `components/phone-app/store-key --initialize`
once before building to reserve an encrypted unconfigured value. For setup
or rotation use the T3 private secret card with file delivery, then run
`components/phone-app/store-key "$private_file"` from Homelab. Never pass
the value as an argument. Recheck Brick and run `just deploy` to activate
the SOPS value. The command reads the owner-only runtime secret and fails
before opening the phone when unconfigured.
