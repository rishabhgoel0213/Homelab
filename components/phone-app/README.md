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
