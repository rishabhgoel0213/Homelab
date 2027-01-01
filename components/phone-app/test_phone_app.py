#!/usr/bin/env python3
"""Unit and mock-server end-to-end tests for the phone-app CLI."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlparse

CLI_PATH = Path(__file__).resolve().parent / "bin" / "phone-app.py"
_spec = importlib.util.spec_from_file_location("phone_app", CLI_PATH)
assert _spec is not None and _spec.loader is not None
phone_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(phone_app)


WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
FAKE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _ws_send_frame(conn: socket.socket, opcode: int, payload: bytes) -> None:
    header = bytearray([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    conn.sendall(bytes(header) + payload)


def _ws_recv_frame(conn: socket.socket) -> tuple[int, bytes] | None:
    head = conn.recv(2)
    if len(head) < 2:
        return None
    opcode = head[0] & 0x0F
    masked = bool(head[1] & 0x80)
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", conn.recv(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", conn.recv(8))[0]
    mask = conn.recv(4) if masked else b""
    data = bytearray()
    while len(data) < length:
        chunk = conn.recv(length - len(data))
        if not chunk:
            return None
        data.extend(chunk)
    if masked:
        for i in range(length):
            data[i] ^= mask[i % 4]
    return opcode, bytes(data)


class MockPhoneServer:
    """Minimal RFC6455 WebSocket server speaking the sensor-server-extended virtual_app protocol."""

    def __init__(self, token: str, allowlist: set[str], locked: bool = False, brick_state: str = "unbricked") -> None:
        self.token = token
        self.allowlist = allowlist
        self.locked = locked
        self.brick_state = brick_state
        self.actions: list[dict] = []
        self.closed_sessions = 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(8)
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        self.sock.settimeout(0.2)
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(5.0)
            req = b""
            while b"\r\n\r\n" not in req:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                req += chunk
            lines = req.decode("utf-8", errors="replace").split("\r\n")
            target = lines[0].split(" ")[1]
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            key = headers.get("sec-websocket-key", "")
            accept = base64.b64encode(hashlib.sha1((key + WS_MAGIC).encode()).digest()).decode()
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode()
            )
            if headers.get("authorization") != f"Bearer {self.token}":
                _ws_send_frame(conn, 0x8, struct.pack("!H", 4010) + b"Unauthorized")
                return

            parsed = urlparse(target)
            if parsed.path == "/capabilities":
                payload = {
                    "apiVersion": 1,
                    "capabilities": {
                        "brick": {"enabled": True, "path": "/brick/state"},
                        "virtual_app": {
                            "enabled": True,
                            "path": "/virtual-app/session",
                            "appsPath": "/virtual-app/apps",
                            "encoding": "jpeg",
                            "audioPolicy": "local_only_no_streaming",
                        },
                    },
                }
                _ws_send_frame(conn, 0x1, json.dumps(payload).encode())
                _ws_send_frame(conn, 0x8, struct.pack("!H", 1000))
                return

            if parsed.path == "/virtual-app/apps":
                payload = {
                    "event": "apps",
                    "capability": "virtual_app",
                    "enabled": True,
                    "blockAllWhileBricked": True,
                    "deviceLocked": self.locked,
                    "brickState": self.brick_state,
                    "accessibilityEnabled": True,
                    "shizuku": {"installed": True, "running": True, "permissionGranted": True, "detail": "ok"},
                    "allowlistedApps": [
                        {"package": pkg, "label": "YouTube Music", "installed": True}
                        for pkg in sorted(self.allowlist)
                    ],
                }
                _ws_send_frame(conn, 0x1, json.dumps(payload).encode())
                _ws_send_frame(conn, 0x8, struct.pack("!H", 1000))
                return

            if parsed.path == "/virtual-app/session":
                qs = parse_qs(parsed.query)
                pkg = (qs.get("package") or [""])[0]
                if pkg not in self.allowlist:
                    _ws_send_frame(
                        conn,
                        0x1,
                        json.dumps({"event": "error", "code": "package_not_allowlisted", "message": "Denied"}).encode(),
                    )
                    _ws_send_frame(conn, 0x8, struct.pack("!H", 4009))
                    return
                if self.locked:
                    _ws_send_frame(
                        conn,
                        0x1,
                        json.dumps({"event": "error", "code": "device_locked", "message": "Phone is locked"}).encode(),
                    )
                    _ws_send_frame(conn, 0x8, struct.pack("!H", 4009))
                    return
                if self.brick_state == "bricked":
                    _ws_send_frame(
                        conn,
                        0x1,
                        json.dumps({"event": "error", "code": "brick_active", "message": "Brick is enabled"}).encode(),
                    )
                    _ws_send_frame(conn, 0x8, struct.pack("!H", 4009))
                    return

                width = int((qs.get("width") or ["720"])[0])
                height = int((qs.get("height") or ["1280"])[0])
                dpi = int((qs.get("dpi") or ["280"])[0])
                _ws_send_frame(
                    conn,
                    0x1,
                    json.dumps(
                        {
                            "event": "ready",
                            "capability": "virtual_app",
                            "package": pkg,
                            "label": "YouTube Music",
                            "displayId": 7,
                            "width": width,
                            "height": height,
                            "densityDpi": dpi,
                            "encoding": "jpeg",
                            "audioPolicy": "local_only_no_streaming",
                        }
                    ).encode(),
                )
                seq = 1
                _ws_send_frame(
                    conn,
                    0x1,
                    json.dumps(
                        {
                            "event": "frame",
                            "seq": seq,
                            "encoding": "jpeg",
                            "width": width,
                            "height": height,
                            "bytes": len(FAKE_JPEG),
                            "timestampMs": 1_700_000_000_000,
                        }
                    ).encode(),
                )
                _ws_send_frame(conn, 0x2, FAKE_JPEG)

                while True:
                    frame = _ws_recv_frame(conn)
                    if frame is None or frame[0] == 0x8:
                        self.closed_sessions += 1
                        return
                    if frame[0] != 0x1:
                        continue
                    msg = json.loads(frame[1].decode())
                    action = msg.get("action")
                    self.actions.append(msg)
                    if action == "frame":
                        seq += 1
                        _ws_send_frame(
                            conn,
                            0x1,
                            json.dumps(
                                {
                                    "event": "frame",
                                    "seq": seq,
                                    "encoding": "jpeg",
                                    "width": width,
                                    "height": height,
                                    "bytes": len(FAKE_JPEG),
                                    "timestampMs": 1_700_000_000_000 + seq,
                                }
                            ).encode(),
                        )
                        _ws_send_frame(conn, 0x2, FAKE_JPEG)
                    elif action == "ui_tree":
                        _ws_send_frame(
                            conn,
                            0x1,
                            json.dumps(
                                {
                                    "event": "ui_tree",
                                    "available": True,
                                    "displayId": 7,
                                    "package": pkg,
                                    "windowCount": 1,
                                    "nodeCount": 2,
                                    "windows": [
                                        {
                                            "text": None,
                                            "contentDescription": "Search",
                                            "clickable": True,
                                            "editable": False,
                                            "scrollable": False,
                                            "bounds": {"left": 600, "top": 76, "right": 696, "bottom": 172},
                                            "children": [],
                                        }
                                    ],
                                }
                            ).encode(),
                        )
                    elif action == "close":
                        self.closed_sessions += 1
                        _ws_send_frame(conn, 0x1, json.dumps({"event": "ended", "code": "closed_by_client"}).encode())
                        _ws_send_frame(conn, 0x8, struct.pack("!H", 1000))
                        return
                    else:
                        _ws_send_frame(
                            conn,
                            0x1,
                            json.dumps({"event": "accepted", "action": action, "dispatched": True}).encode(),
                        )

    def stop(self) -> None:
        self.running = False
        self.sock.close()


class PhoneAppCliTests(unittest.TestCase):
    def test_tailnet_check_rejects_public_and_lan_ips(self) -> None:
        self.assertTrue(phone_app.is_tailnet_ip("100.84.182.122"))
        self.assertTrue(phone_app.is_tailnet_ip("fd7a:115c:a1e0::1"))
        self.assertFalse(phone_app.is_tailnet_ip("192.168.1.50"))
        self.assertFalse(phone_app.is_tailnet_ip("8.8.8.8"))
        self.assertFalse(phone_app.is_tailnet_ip("127.0.0.1", allow_loopback_test=False))
        self.assertTrue(phone_app.is_tailnet_ip("127.0.0.1", allow_loopback_test=True))

    def test_aliases_and_compact_tree(self) -> None:
        self.assertEqual(phone_app.resolve_package_name("youtube-music"), "com.google.android.apps.youtube.music")
        self.assertEqual(phone_app.resolve_package_name("ytm"), "com.google.android.apps.youtube.music")
        rendered = phone_app.format_compact_tree(
            {
                "available": True,
                "displayId": 7,
                "package": "com.google.android.apps.youtube.music",
                "windowCount": 1,
                "nodeCount": 1,
                "windows": [
                    {
                        "text": "Play",
                        "contentDescription": "Play song",
                        "clickable": True,
                        "bounds": {"left": 100, "top": 200, "right": 300, "bottom": 400},
                        "children": [],
                    }
                ],
            }
        )
        self.assertIn("center=(200,300)", rendered)
        self.assertIn('"Play"', rendered)

    def test_end_to_end_session_lifecycle_and_gates(self) -> None:
        token = "test-phone-token-0123456789abcdef"
        server = MockPhoneServer(token=token, allowlist={"com.google.android.apps.youtube.music"})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                token_file = tmp_path / "token"
                token_file.write_text(token, encoding="utf-8")
                sock_path = tmp_path / "session.sock"
                shot_path = tmp_path / "ytm.jpg"
                env = os.environ.copy()
                env["PHONE_APP_ALLOW_LOOPBACK_TEST"] = "1"

                def run_cli(*extra: str) -> subprocess.CompletedProcess[str]:
                    return subprocess.run(
                        [
                            sys.executable,
                            str(CLI_PATH),
                            "--host",
                            "127.0.0.1",
                            "--port",
                            str(server.port),
                            "--token-file",
                            str(token_file),
                            "--socket",
                            str(sock_path),
                            *extra,
                        ],
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )

                st = run_cli("--json", "status")
                self.assertEqual(st.returncode, 0, st.stderr)
                st_data = json.loads(st.stdout)
                self.assertTrue(st_data["virtualAppSupported"])

                # Non-allowlisted package is rejected cleanly.
                denied = run_cli("open", "com.android.settings")
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn("package_not_allowlisted", denied.stderr)

                # Open YouTube Music via friendly alias.
                opened = run_cli("--json", "open", "youtube-music")
                self.assertEqual(opened.returncode, 0, opened.stderr)
                opened_data = json.loads(opened.stdout)
                self.assertEqual(opened_data["session"]["displayId"], 7)

                # Screenshot, UI tree, tap, swipe, text, key, close.
                shot = run_cli("--json", "screenshot", str(shot_path), "--fresh")
                self.assertEqual(shot.returncode, 0, shot.stderr)
                self.assertEqual(shot_path.read_bytes(), FAKE_JPEG)

                tree = run_cli("tree")
                self.assertEqual(tree.returncode, 0, tree.stderr)
                self.assertIn("center=(648,124)", tree.stdout)

                self.assertEqual(run_cli("tap", "648", "124", "--wait-ms", "0").returncode, 0)
                self.assertEqual(run_cli("text", "Daft Punk", "--submit", "--wait-ms", "0").returncode, 0)
                self.assertEqual(run_cli("swipe", "360", "900", "360", "300", "--wait-ms", "0").returncode, 0)
                self.assertEqual(run_cli("key", "play_pause", "--wait-ms", "0").returncode, 0)

                closed = run_cli("--json", "close")
                self.assertEqual(closed.returncode, 0, closed.stderr)
                self.assertGreaterEqual(server.closed_sessions, 1)

                # Verify Brick and lock gates surface cleanly.
                server.brick_state = "bricked"
                bricked = run_cli("open", "youtube-music")
                self.assertNotEqual(bricked.returncode, 0)
                self.assertIn("brick_active", bricked.stderr)

                server.brick_state = "unbricked"
                server.locked = True
                locked = run_cli("open", "youtube-music")
                self.assertNotEqual(locked.returncode, 0)
                self.assertIn("device_locked", locked.stderr)
        finally:
            server.stop()


if __name__ == "__main__":
    unittest.main()
