#!/usr/bin/env python3
"""Responsive Tailnet-only CLI for isolated virtual-display Android app control.

Talks exclusively to sensor-server-extended on the user's phone over Tailscale
using Bearer token authentication. Keeps a lightweight local Unix-socket session
daemon alive per open app session for sub-100ms screenshots, UI trees, and input,
and tears the phone's virtual display down immediately on close or idle timeout.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import closing
import errno
import ipaddress
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import urlencode

import websocket

DEFAULT_PHONE_HOST = os.environ.get("PHONE_APP_HOST", "100.84.182.122")
DEFAULT_PHONE_PORT = int(os.environ.get("PHONE_APP_PORT", "8080"))
DEFAULT_TOKEN_FILE = os.environ.get("PHONE_APP_TOKEN_FILE", "/run/secrets/remote-phone-token")
DEFAULT_IDLE_TIMEOUT = 180.0

APP_ALIASES: dict[str, str] = {
    "youtube-music": "com.google.android.apps.youtube.music",
    "yt-music": "com.google.android.apps.youtube.music",
    "ytm": "com.google.android.apps.youtube.music",
}

ALLOWED_KEYS: tuple[str, ...] = (
    "back",
    "enter",
    "del",
    "backspace",
    "forward_del",
    "space",
    "tab",
    "escape",
    "up",
    "down",
    "left",
    "right",
    "center",
    "play_pause",
    "play",
    "pause",
    "next",
    "previous",
    "stop",
    "search",
)


def is_tailnet_ip(address: str, allow_loopback_test: bool = False) -> bool:
    ip = ipaddress.ip_address(address)
    if ip in ipaddress.ip_network("100.64.0.0/10") or ip in ipaddress.ip_network("fd7a:115c:a1e0::/48"):
        return True
    if allow_loopback_test and ip.is_loopback:
        return True
    return False


def resolve_tailnet_authority(host: str, port: int, allow_loopback_test: bool = False) -> str:
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses or not all(is_tailnet_ip(a[4][0], allow_loopback_test) for a in addresses):
        raise RuntimeError(
            f"Refused to connect to {host}: phone must resolve exclusively to Tailscale addresses"
        )
    ip = addresses[0][4][0]
    return f"[{ip}]" if ":" in ip else ip


def load_token(token_file: str) -> str:
    env_token = os.environ.get("PHONE_APP_TOKEN", "").strip()
    if env_token:
        token = env_token
    else:
        path = Path(token_file)
        if not path.is_file():
            raise RuntimeError(f"Phone token file not found: {path}")
        token = path.read_text(encoding="utf-8").strip()
    if len(token) < 16 or "\n" in token or "\r" in token:
        raise RuntimeError("Invalid phone token format (must be >= 16 single-line chars)")
    return token


def resolve_package_name(app: str) -> str:
    cleaned = app.strip()
    return APP_ALIASES.get(cleaned.lower(), cleaned)


def default_runtime_dir() -> Path:
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp")
    directory = base / f"phone-app-{os.getuid()}"
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    return directory


def default_socket_path() -> Path:
    env_sock = os.environ.get("PHONE_APP_SOCKET")
    if env_sock:
        path = Path(env_sock)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    return default_runtime_dir() / "session.sock"


def ws_connect(
    host: str,
    port: int,
    path: str,
    token: str,
    timeout: float = 10.0,
    allow_loopback_test: bool = False,
) -> websocket.WebSocket:
    authority = resolve_tailnet_authority(host, port, allow_loopback_test=allow_loopback_test)
    url = f"ws://{authority}:{port}{path}"
    try:
        return websocket.create_connection(
            url,
            header={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            http_no_proxy=["*"],
            enable_multithread=True,
        )
    except Exception as exc:
        # Never leak Authorization headers from underlying library exceptions.
        raise RuntimeError(f"WebSocket connection to {host}:{port}{path} failed ({type(exc).__name__})") from None


def query_single_json(
    host: str,
    port: int,
    path: str,
    token: str,
    timeout: float = 8.0,
    allow_loopback_test: bool = False,
) -> dict[str, Any]:
    with closing(
        ws_connect(host, port, path, token, timeout=timeout, allow_loopback_test=allow_loopback_test)
    ) as ws:
        raw = ws.recv()
        if not isinstance(raw, str) or not raw:
            raise RuntimeError(f"Unexpected empty or binary response from {path}")
        return json.loads(raw)


def daemon_request(sock_path: Path, payload: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    if not sock_path.exists():
        raise RuntimeError("No active virtual-app session. Run: phone-app open <app>")
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(str(sock_path))
        client.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            data = client.recv(65536)
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
        raw = b"".join(chunks).split(b"\n", 1)[0]
        if not raw:
            raise RuntimeError("Session daemon closed without replying")
        return json.loads(raw.decode("utf-8"))
    except OSError as exc:
        if exc.errno in (errno.ECONNREFUSED, errno.ENOENT):
            try:
                sock_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise RuntimeError("No active virtual-app session (stale socket cleaned). Run: phone-app open <app>") from None
        raise RuntimeError(f"Local session IPC error: {exc}") from None
    finally:
        client.close()


class SessionDaemon:
    """Holds one authenticated WebSocket session and serves fast local IPC requests."""

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        package: str,
        width: int,
        height: int,
        dpi: int,
        fps: int,
        quality: int,
        stream_frames: bool,
        idle_timeout: float,
        sock_path: Path,
        allow_loopback_test: bool,
    ) -> None:
        self.host = host
        self.port = port
        self.token = token
        self.package = package
        self.width = width
        self.height = height
        self.dpi = dpi
        self.fps = fps
        self.quality = quality
        self.stream_frames = stream_frames
        self.idle_timeout = max(10.0, idle_timeout)
        self.sock_path = sock_path
        self.allow_loopback_test = allow_loopback_test

        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.ws: websocket.WebSocket | None = None
        self.ready_event: dict[str, Any] | None = None
        self.ended_event: dict[str, Any] | None = None
        self.last_error: dict[str, Any] | None = None
        self.last_status: dict[str, Any] | None = None
        self.last_accepted: dict[str, Any] | None = None
        self.accepted_seq = 0
        self.last_ui_tree: dict[str, Any] | None = None
        self.ui_tree_seq = 0
        self.pending_frame_meta: dict[str, Any] | None = None
        self.latest_frame_bytes: bytes | None = None
        self.latest_frame_meta: dict[str, Any] | None = None
        self.latest_frame_seq = 0
        self.policy_blocked: dict[str, Any] | None = None
        self.last_activity = time.monotonic()
        self.stopping = False
        self.server_sock: socket.socket | None = None

    def _connect_and_start_reader(self) -> dict[str, Any]:
        query = urlencode(
            {
                "package": self.package,
                "width": self.width,
                "height": self.height,
                "dpi": self.dpi,
                "fps": self.fps,
                "quality": self.quality,
                "stream": "1" if self.stream_frames else "0",
            }
        )
        path = f"/virtual-app/session?{query}"
        self.ws = ws_connect(
            self.host,
            self.port,
            path,
            self.token,
            timeout=10.0,
            allow_loopback_test=self.allow_loopback_test,
        )
        self.ws.settimeout(1.0)
        reader = threading.Thread(target=self._reader_loop, daemon=True)
        reader.start()

        deadline = time.monotonic() + 12.0
        with self.cond:
            while self.ready_event is None and self.ended_event is None and self.last_error is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._shutdown_ws()
                    raise RuntimeError("Timed out waiting for virtual-display session ready event")
                self.cond.wait(timeout=min(remaining, 0.5))

            if self.ready_event is None:
                err = self.last_error or self.ended_event or {"message": "Session rejected"}
                code = err.get("code", "session_failed")
                msg = err.get("message") or err.get("reason") or "Session failed to start"
                self._shutdown_ws()
                raise RuntimeError(f"{code}: {msg}")

            # Wait briefly for an initial rendered frame if streaming is on.
            if self.stream_frames and self.latest_frame_bytes is None:
                frame_deadline = time.monotonic() + 2.0
                while self.latest_frame_bytes is None and self.ended_event is None:
                    rem = frame_deadline - time.monotonic()
                    if rem <= 0:
                        break
                    self.cond.wait(timeout=rem)

            return dict(self.ready_event)

    def _reader_loop(self) -> None:
        ws = self.ws
        if ws is None:
            return
        try:
            while not self.stopping:
                try:
                    opcode, data = ws.recv_data()
                except websocket.WebSocketTimeoutException:
                    continue
                if opcode == websocket.ABNF.OPCODE_CLOSE:
                    break
                if opcode == websocket.ABNF.OPCODE_BINARY:
                    with self.cond:
                        meta = self.pending_frame_meta or {
                            "event": "frame",
                            "encoding": "jpeg",
                            "width": self.width,
                            "height": self.height,
                            "bytes": len(data),
                            "timestampMs": int(time.time() * 1000),
                        }
                        self.pending_frame_meta = None
                        self.latest_frame_bytes = bytes(data)
                        self.latest_frame_meta = meta
                        self.latest_frame_seq += 1
                        self.policy_blocked = None
                        self.cond.notify_all()
                elif opcode == websocket.ABNF.OPCODE_TEXT:
                    try:
                        event = json.loads(data.decode("utf-8"))
                    except Exception:
                        continue
                    etype = event.get("event")
                    with self.cond:
                        if etype == "ready":
                            self.ready_event = event
                        elif etype == "frame":
                            self.pending_frame_meta = event
                        elif etype == "ui_tree":
                            self.last_ui_tree = event
                            self.ui_tree_seq += 1
                        elif etype == "status":
                            self.last_status = event
                        elif etype == "accepted":
                            self.last_accepted = event
                            self.accepted_seq += 1
                        elif etype == "policy_blocked":
                            self.policy_blocked = event
                            self.latest_frame_bytes = None
                        elif etype == "error":
                            self.last_error = event
                        elif etype == "ended":
                            self.ended_event = event
                        self.cond.notify_all()
        except Exception:
            pass
        finally:
            with self.cond:
                if self.ended_event is None:
                    self.ended_event = {"event": "ended", "code": "disconnected", "reason": "Phone connection closed"}
                self.stopping = True
                self.cond.notify_all()

    def _shutdown_ws(self) -> None:
        ws = self.ws
        self.ws = None
        if ws is not None:
            try:
                ws.send(json.dumps({"action": "close"}))
            except Exception:
                pass
            try:
                ws.close()
            except Exception:
                pass

    def _send_ws(self, payload: dict[str, Any]) -> None:
        ws = self.ws
        if ws is None or self.stopping:
            raise RuntimeError("Virtual-app session is no longer active")
        ws.send(json.dumps(payload))

    def _handle_ipc(self, req: dict[str, Any]) -> dict[str, Any]:
        with self.cond:
            self.last_activity = time.monotonic()
            if self.stopping or self.ended_event is not None:
                return {"ok": False, "error": self.ended_event or {"code": "ended", "reason": "Session ended"}}

        cmd = req.get("cmd")
        if cmd == "info":
            with self.cond:
                return {
                    "ok": True,
                    "session": self.ready_event,
                    "frameCount": self.latest_frame_seq,
                    "policyBlocked": self.policy_blocked,
                    "socket": str(self.sock_path),
                }

        if cmd == "close":
            self.stopping = True
            self._shutdown_ws()
            return {"ok": True, "closed": True}

        if cmd == "screenshot":
            fresh = bool(req.get("fresh", False))
            timeout = float(req.get("timeout", 5.0))
            with self.cond:
                start_seq = self.latest_frame_seq
                cached_ok = (
                    not fresh
                    and self.latest_frame_bytes is not None
                    and self.policy_blocked is None
                    and (
                        time.time() * 1000 - float((self.latest_frame_meta or {}).get("timestampMs", 0))
                        < 1000.0
                    )
                )
                if cached_ok:
                    return {
                        "ok": True,
                        "meta": self.latest_frame_meta,
                        "jpegBase64": base64.b64encode(self.latest_frame_bytes).decode("ascii"),
                    }
                self.last_error = None
            self._send_ws({"action": "frame"})
            deadline = time.monotonic() + timeout
            with self.cond:
                while (
                    self.latest_frame_seq == start_seq
                    and self.last_error is None
                    and self.ended_event is None
                ):
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        if self.latest_frame_bytes is not None and self.policy_blocked is None:
                            return {
                                "ok": True,
                                "meta": self.latest_frame_meta,
                                "stale": True,
                                "jpegBase64": base64.b64encode(self.latest_frame_bytes).decode("ascii"),
                            }
                        return {"ok": False, "error": {"code": "frame_timeout", "message": "Timed out waiting for frame"}}
                    self.cond.wait(timeout=min(rem, 0.25))
                if self.last_error is not None:
                    return {"ok": False, "error": self.last_error}
                if self.ended_event is not None:
                    return {"ok": False, "error": self.ended_event}
                assert self.latest_frame_bytes is not None
                return {
                    "ok": True,
                    "meta": self.latest_frame_meta,
                    "jpegBase64": base64.b64encode(self.latest_frame_bytes).decode("ascii"),
                }

        if cmd == "tree":
            timeout = float(req.get("timeout", 5.0))
            with self.cond:
                start_seq = self.ui_tree_seq
                self.last_error = None
            self._send_ws({"action": "ui_tree"})
            deadline = time.monotonic() + timeout
            with self.cond:
                while self.ui_tree_seq == start_seq and self.last_error is None and self.ended_event is None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return {"ok": False, "error": {"code": "tree_timeout", "message": "Timed out waiting for UI tree"}}
                    self.cond.wait(timeout=min(rem, 0.25))
                if self.last_error is not None:
                    return {"ok": False, "error": self.last_error}
                if self.ended_event is not None:
                    return {"ok": False, "error": self.ended_event}
                return {"ok": True, "tree": self.last_ui_tree}

        if cmd == "action":
            action_payload = req.get("payload")
            if not isinstance(action_payload, dict):
                return {"ok": False, "error": {"code": "invalid_request", "message": "Missing action payload"}}
            timeout = float(req.get("timeout", 8.0))
            with self.cond:
                start_seq = self.accepted_seq
                self.last_error = None
            self._send_ws(action_payload)
            deadline = time.monotonic() + timeout
            with self.cond:
                while self.accepted_seq == start_seq and self.last_error is None and self.ended_event is None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return {"ok": False, "error": {"code": "action_timeout", "message": "Timed out waiting for action ack"}}
                    self.cond.wait(timeout=min(rem, 0.25))
                if self.last_error is not None:
                    return {"ok": False, "error": self.last_error}
                if self.ended_event is not None:
                    return {"ok": False, "error": self.ended_event}
                return {"ok": True, "result": self.last_accepted}

        return {"ok": False, "error": {"code": "unknown_cmd", "message": f"Unknown IPC command: {cmd}"}}

    def run(self, ready_fd: int | None = None) -> int:
        try:
            ready = self._connect_and_start_reader()
        except Exception as exc:
            if ready_fd is not None:
                os.write(ready_fd, (json.dumps({"ok": False, "error": str(exc)}) + "\n").encode("utf-8"))
                os.close(ready_fd)
            return 1

        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        self.sock_path.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.sock_path))
        os.chmod(self.sock_path, 0o600)
        srv.listen(8)
        srv.settimeout(0.5)
        self.server_sock = srv

        def _handle_sigterm(*_: Any) -> None:
            self.stopping = True

        signal.signal(signal.SIGTERM, _handle_sigterm)
        signal.signal(signal.SIGINT, _handle_sigterm)

        if ready_fd is not None:
            os.write(
                ready_fd,
                (
                    json.dumps(
                        {
                            "ok": True,
                            "session": ready,
                            "socket": str(self.sock_path),
                            "pid": os.getpid(),
                        }
                    )
                    + "\n"
                ).encode("utf-8"),
            )
            os.close(ready_fd)

        try:
            while not self.stopping:
                if time.monotonic() - self.last_activity > self.idle_timeout:
                    break
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    conn.settimeout(10.0)
                    raw = b""
                    while b"\n" not in raw:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        raw += chunk
                    if not raw:
                        continue
                    try:
                        req = json.loads(raw.split(b"\n", 1)[0].decode("utf-8"))
                        resp = self._handle_ipc(req)
                    except Exception as exc:
                        resp = {"ok": False, "error": {"code": "ipc_error", "message": str(exc)}}
                    try:
                        conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
                    except OSError:
                        pass
        finally:
            self.stopping = True
            self._shutdown_ws()
            try:
                srv.close()
            except OSError:
                pass
            self.sock_path.unlink(missing_ok=True)
        return 0


def format_compact_tree(tree: dict[str, Any]) -> str:
    if not tree.get("available"):
        return f"UI tree unavailable: {tree.get('reason', 'unknown')}"
    lines: list[str] = [
        f"Display {tree.get('displayId')} | {tree.get('package')} | windows={tree.get('windowCount', 0)} nodes={tree.get('nodeCount', 0)}"
    ]
    if tree.get("blockedForeignWindow"):
        lines.append("WARNING: foreign window on display was filtered by containment policy")
    index = 0

    def visit(node: dict[str, Any]) -> None:
        nonlocal index
        text = (node.get("text") or "").strip()
        desc = (node.get("contentDescription") or "").strip()
        clickable = bool(node.get("clickable"))
        editable = bool(node.get("editable"))
        scrollable = bool(node.get("scrollable"))
        selected = bool(node.get("selected"))
        bounds = node.get("bounds") or {}
        left = int(bounds.get("left", 0))
        top = int(bounds.get("top", 0))
        right = int(bounds.get("right", 0))
        bottom = int(bounds.get("bottom", 0))
        has_box = right > left and bottom > top
        interesting = bool(text or desc or clickable or editable or scrollable)
        if interesting and has_box:
            index += 1
            cx = (left + right) // 2
            cy = (top + bottom) // 2
            flags = [
                name
                for name, active in (
                    ("clickable", clickable),
                    ("editable", editable),
                    ("scrollable", scrollable),
                    ("selected", selected),
                )
                if active
            ]
            flag_str = ",".join(flags) if flags else "text"
            parts = [f"[{index}] ({flag_str})"]
            if text:
                parts.append(json.dumps(text[:80]))
            if desc and desc != text:
                parts.append(f"desc={json.dumps(desc[:80])}")
            parts.append(f"center=({cx},{cy}) bounds=[{left},{top},{right},{bottom}]")
            lines.append(" ".join(parts))
        for child in node.get("children") or []:
            if isinstance(child, dict):
                visit(child)

    for root in tree.get("windows") or []:
        if isinstance(root, dict):
            visit(root)

    if index == 0:
        lines.append("(no interactive or labeled nodes found)")
    return "\n".join(lines)


def cmd_status(args: argparse.Namespace) -> int:
    allow_loop = os.environ.get("PHONE_APP_ALLOW_LOOPBACK_TEST") == "1"
    token = load_token(args.token_file)
    caps = query_single_json(args.host, args.port, "/capabilities", token, allow_loopback_test=allow_loop)
    virtual_cap = (caps.get("capabilities") or {}).get("virtual_app")
    apps_info: dict[str, Any] | None = None
    apps_error: str | None = None
    if virtual_cap is not None:
        try:
            apps_info = query_single_json(
                args.host, args.port, "/virtual-app/apps", token, allow_loopback_test=allow_loop
            )
        except Exception as exc:
            apps_error = str(exc)

    sock_path = Path(args.socket)
    local_session: dict[str, Any] | None = None
    if sock_path.exists():
        try:
            local_session = daemon_request(sock_path, {"cmd": "info"}, timeout=3.0)
        except Exception:
            local_session = None

    result = {
        "host": args.host,
        "port": args.port,
        "virtualAppSupported": virtual_cap is not None,
        "virtualAppCapability": virtual_cap,
        "brickCapability": (caps.get("capabilities") or {}).get("brick"),
        "appsStatus": apps_info,
        "appsError": apps_error,
        "localSession": local_session,
    }
    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    if virtual_cap is None:
        print(f"Phone reachable at {args.host}:{args.port}, but installed APK does not yet support virtual_app.")
        print("Install the signed Sensor Server Extended update APK to enable isolated virtual-display app control.")
        return 0

    print(f"Phone: {args.host}:{args.port} | virtual_app enabled={virtual_cap.get('enabled')}")
    if apps_info:
        shizuku = apps_info.get("shizuku") or {}
        print(
            f"Shizuku: running={shizuku.get('running')} authorized={shizuku.get('permissionGranted')} ({shizuku.get('detail')})"
        )
        print(
            f"Gates: locked={apps_info.get('deviceLocked')} brick={apps_info.get('brickState')} "
            f"pauseWhileBricked={apps_info.get('blockAllWhileBricked')} accessibility={apps_info.get('accessibilityEnabled')}"
        )
        allowed = apps_info.get("allowlistedApps") or []
        names = ", ".join(f"{a.get('label')} ({a.get('package')})" for a in allowed) or "none"
        print(f"Allowlisted apps ({len(allowed)}): {names}")
    if local_session and local_session.get("ok"):
        sess = local_session.get("session") or {}
        print(f"Local session: ACTIVE {sess.get('package')} displayId={sess.get('displayId')} frames={local_session.get('frameCount')}")
    else:
        print("Local session: none")
    return 0


def cmd_apps(args: argparse.Namespace) -> int:
    allow_loop = os.environ.get("PHONE_APP_ALLOW_LOOPBACK_TEST") == "1"
    token = load_token(args.token_file)
    info = query_single_json(args.host, args.port, "/virtual-app/apps", token, allow_loopback_test=allow_loop)
    if args.json:
        print(json.dumps(info, indent=2))
        return 0
    for app in info.get("allowlistedApps") or []:
        installed = "installed" if app.get("installed") else "not installed"
        print(f"{app.get('package')}\t{app.get('label')}\t({installed})")
    if not info.get("allowlistedApps"):
        print("No allowlisted apps. Add apps in Sensor Server Extended > Settings > Isolated virtual-display app control.")
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    sock_path = Path(args.socket)
    if sock_path.exists():
        try:
            daemon_request(sock_path, {"cmd": "close"}, timeout=3.0)
            time.sleep(0.2)
        except Exception:
            sock_path.unlink(missing_ok=True)

    package = resolve_package_name(args.app)
    r_fd, w_fd = os.pipe()
    os.set_inheritable(w_fd, True)

    daemon_cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--token-file",
        args.token_file,
        "--socket",
        str(sock_path),
        "_daemon",
        "--package",
        package,
        "--width",
        str(args.width),
        "--height",
        str(args.height),
        "--dpi",
        str(args.dpi),
        "--fps",
        str(args.fps),
        "--quality",
        str(args.quality),
        "--idle-timeout",
        str(args.idle_timeout),
        "--ready-fd",
        str(w_fd),
    ]
    if args.no_stream:
        daemon_cmd.append("--no-stream")

    proc = subprocess.Popen(
        daemon_cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        pass_fds=(w_fd,),
        start_new_session=True,
    )
    os.close(w_fd)
    try:
        chunks: list[bytes] = []
        with os.fdopen(r_fd, "rb") as reader:
            chunks.append(reader.read())
        raw = b"".join(chunks).strip()
        if not raw:
            raise RuntimeError(f"Session daemon exited prematurely (pid={proc.pid})")
        resp = json.loads(raw.decode("utf-8"))
        if not resp.get("ok"):
            raise RuntimeError(str(resp.get("error", "Unable to open virtual-app session")))
        if args.json:
            print(json.dumps(resp, indent=2))
        else:
            sess = resp.get("session") or {}
            print(
                f"Opened {sess.get('label') or sess.get('package')} ({sess.get('package')}) "
                f"on virtual display {sess.get('displayId')} ({sess.get('width')}x{sess.get('height')}@{sess.get('dpi') or sess.get('densityDpi')}dpi)"
            )
            print(f"Audio: local on phone (no streaming) | Socket: {resp.get('socket')}")
        return 0
    except Exception:
        if proc.poll() is None:
            proc.terminate()
        raise


def cmd_screenshot(args: argparse.Namespace) -> int:
    sock_path = Path(args.socket)
    resp = daemon_request(
        sock_path,
        {"cmd": "screenshot", "fresh": args.fresh, "timeout": args.timeout},
        timeout=args.timeout + 3.0,
    )
    if not resp.get("ok"):
        raise RuntimeError(json.dumps(resp.get("error")))
    jpeg = base64.b64decode(resp["jpegBase64"])
    output = Path(args.output) if args.output else (default_runtime_dir() / "latest.jpg")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(jpeg)
    meta = resp.get("meta") or {}
    if args.json:
        print(
            json.dumps(
                {
                    "path": str(output),
                    "bytes": len(jpeg),
                    "width": meta.get("width"),
                    "height": meta.get("height"),
                    "seq": meta.get("seq"),
                    "timestampMs": meta.get("timestampMs"),
                    "stale": bool(resp.get("stale", False)),
                },
                indent=2,
            )
        )
    else:
        print(f"{output} ({meta.get('width')}x{meta.get('height')}, {len(jpeg)} bytes)")
    return 0


def cmd_tree(args: argparse.Namespace) -> int:
    resp = daemon_request(Path(args.socket), {"cmd": "tree", "timeout": args.timeout}, timeout=args.timeout + 3.0)
    if not resp.get("ok"):
        raise RuntimeError(json.dumps(resp.get("error")))
    tree = resp.get("tree") or {}
    if args.json:
        print(json.dumps(tree, indent=2))
    else:
        print(format_compact_tree(tree))
    return 0


def _run_action(args: argparse.Namespace, payload: dict[str, Any], wait_ms: int = 0) -> int:
    resp = daemon_request(Path(args.socket), {"cmd": "action", "payload": payload}, timeout=12.0)
    if not resp.get("ok"):
        raise RuntimeError(json.dumps(resp.get("error")))
    if wait_ms > 0:
        time.sleep(wait_ms / 1000.0)
    if args.json:
        print(json.dumps(resp.get("result"), indent=2))
    else:
        res = resp.get("result") or {}
        print(f"ok action={res.get('action')} dispatched={res.get('dispatched', True)}")
    return 0


def cmd_tap(args: argparse.Namespace) -> int:
    return _run_action(
        args,
        {"action": "tap", "x": args.x, "y": args.y, "durationMs": args.duration_ms},
        wait_ms=args.wait_ms,
    )


def cmd_swipe(args: argparse.Namespace) -> int:
    return _run_action(
        args,
        {
            "action": "swipe",
            "fromX": args.x1,
            "fromY": args.y1,
            "toX": args.x2,
            "toY": args.y2,
            "durationMs": args.duration_ms,
        },
        wait_ms=args.wait_ms,
    )


def cmd_text(args: argparse.Namespace) -> int:
    return _run_action(
        args,
        {"action": "text", "text": args.text, "submit": args.submit},
        wait_ms=args.wait_ms,
    )


def cmd_key(args: argparse.Namespace) -> int:
    return _run_action(args, {"action": "key", "name": args.name}, wait_ms=args.wait_ms)


def cmd_refocus(args: argparse.Namespace) -> int:
    return _run_action(args, {"action": "refocus"}, wait_ms=args.wait_ms)


def cmd_close(args: argparse.Namespace) -> int:
    sock_path = Path(args.socket)
    if not sock_path.exists():
        if args.json:
            print(json.dumps({"ok": True, "closed": False, "message": "No active session"}))
        else:
            print("No active virtual-app session.")
        return 0
    resp = daemon_request(sock_path, {"cmd": "close"}, timeout=5.0)
    if args.json:
        print(json.dumps(resp, indent=2))
    else:
        print("Closed virtual-app session and tore down virtual display.")
    return 0


def cmd_daemon(args: argparse.Namespace) -> int:
    allow_loop = os.environ.get("PHONE_APP_ALLOW_LOOPBACK_TEST") == "1"
    token = load_token(args.token_file)
    daemon = SessionDaemon(
        host=args.host,
        port=args.port,
        token=token,
        package=args.package,
        width=args.width,
        height=args.height,
        dpi=args.dpi,
        fps=args.fps,
        quality=args.quality,
        stream_frames=not args.no_stream,
        idle_timeout=args.idle_timeout,
        sock_path=Path(args.socket),
        allow_loopback_test=allow_loop,
    )
    return daemon.run(ready_fd=args.ready_fd)


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="phone-app",
        description="Control a user-allowlisted Android app on an isolated virtual display over Tailscale.",
    )
    root.add_argument("--host", default=DEFAULT_PHONE_HOST, help="Phone Tailscale IP/host")
    root.add_argument("--port", type=int, default=DEFAULT_PHONE_PORT, help="Sensor Server WebSocket port")
    root.add_argument("--token-file", default=DEFAULT_TOKEN_FILE, help="Path to phone Bearer token file")
    root.add_argument("--socket", default=str(default_socket_path()), help="Local session Unix socket")
    root.add_argument("--json", action="store_true", help="Emit JSON output")

    sub = root.add_subparsers(dest="command", required=True)

    p = sub.add_parser("status", help="Show phone virtual-app readiness, gates, and active session")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("apps", help="List user-allowlisted apps reported by the phone")
    p.set_defaults(func=cmd_apps)

    p = sub.add_parser("open", help="Open a user-allowlisted app on its own virtual display")
    p.add_argument("app", help="App alias (youtube-music/ytm) or full Android package name")
    p.add_argument("--width", type=int, default=720)
    p.add_argument("--height", type=int, default=1280)
    p.add_argument("--dpi", type=int, default=280)
    p.add_argument("--fps", type=int, default=4)
    p.add_argument("--quality", type=int, default=75)
    p.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT)
    p.add_argument("--no-stream", action="store_true", help="Capture frames on demand only")
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("screenshot", help="Save a JPEG screenshot of the isolated virtual display")
    p.add_argument("output", nargs="?", help="Output JPEG path (default: runtime dir latest.jpg)")
    p.add_argument("--fresh", action="store_true", help="Request a fresh frame instead of recent cache")
    p.add_argument("--timeout", type=float, default=5.0)
    p.set_defaults(func=cmd_screenshot)

    p = sub.add_parser("tree", help="Inspect the display-scoped accessibility UI tree")
    p.add_argument("--timeout", type=float, default=5.0)
    p.set_defaults(func=cmd_tree)

    p = sub.add_parser("tap", help="Tap coordinates on the virtual display")
    p.add_argument("x", type=float)
    p.add_argument("y", type=float)
    p.add_argument("--duration-ms", type=int, default=50)
    p.add_argument("--wait-ms", type=int, default=250)
    p.set_defaults(func=cmd_tap)

    p = sub.add_parser("swipe", help="Swipe between two points on the virtual display")
    p.add_argument("x1", type=float)
    p.add_argument("y1", type=float)
    p.add_argument("x2", type=float)
    p.add_argument("y2", type=float)
    p.add_argument("--duration-ms", type=int, default=300)
    p.add_argument("--wait-ms", type=int, default=300)
    p.set_defaults(func=cmd_swipe)

    p = sub.add_parser("text", help="Enter text into the focused field on the virtual display")
    p.add_argument("text")
    p.add_argument("--submit", action="store_true", help="Send Enter after text entry")
    p.add_argument("--wait-ms", type=int, default=250)
    p.set_defaults(func=cmd_text)

    p = sub.add_parser("key", help="Send an allowlisted key event to the virtual display")
    p.add_argument("name", choices=ALLOWED_KEYS)
    p.add_argument("--wait-ms", type=int, default=200)
    p.set_defaults(func=cmd_key)

    p = sub.add_parser("refocus", help="Re-launch the session's allowlisted app on the virtual display")
    p.add_argument("--wait-ms", type=int, default=400)
    p.set_defaults(func=cmd_refocus)

    p = sub.add_parser("close", help="Close the active session and tear down the virtual display")
    p.set_defaults(func=cmd_close)

    p = sub.add_parser("_daemon", help=argparse.SUPPRESS)
    p.add_argument("--package", required=True)
    p.add_argument("--width", type=int, default=720)
    p.add_argument("--height", type=int, default=1280)
    p.add_argument("--dpi", type=int, default=280)
    p.add_argument("--fps", type=int, default=4)
    p.add_argument("--quality", type=int, default=75)
    p.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT)
    p.add_argument("--no-stream", action="store_true")
    p.add_argument("--ready-fd", type=int, default=None)
    p.set_defaults(func=cmd_daemon)

    return root


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"phone-app: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
