"""Unit tests for T3 Code peer-environment link keepalive."""

from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent


def load_module():
    path = Path(os.environ.get("T3CODE_PEER_KEEPALIVE", str(ROOT / "peer-keepalive.py")))
    spec = importlib.util.spec_from_file_location("t3code_peer_keepalive", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def setup_peer_state(root, *, expires_at, env_id="env-mac-1", secret_name="peer-link-abc", fenced=1):
    userdata = Path(root) / "userdata"
    secrets = userdata / "secrets"
    secrets.mkdir(parents=True, exist_ok=True)
    (secrets / f"{secret_name}.bin").write_bytes(b"test-bearer-token")
    db_path = userdata / "statev2.sqlite"
    con = sqlite3.connect(str(db_path))
    con.execute(
        """
        CREATE TABLE peer_environment_links (
            environment_id TEXT PRIMARY KEY,
            secret_name TEXT NOT NULL,
            label TEXT NOT NULL,
            urls_json TEXT NOT NULL,
            access TEXT NOT NULL,
            linked_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            last_reached_at TEXT,
            last_error TEXT,
            fenced INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    con.execute(
        """
        INSERT INTO peer_environment_links
        VALUES (?, ?, 'MacBook', ?, 'full-access', '2026-12-01T00:00:00.000Z', ?, NULL, NULL, ?)
        """,
        (env_id, secret_name, json.dumps(["https://macbook.tail2f4d27.ts.net"]), expires_at, fenced),
    )
    con.commit()
    con.close()
    return db_path


class PeerKeepaliveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_module()

    def test_skips_fresh_link_above_threshold(self):
        now = datetime(2026, 12, 25, 20, 0, 0, tzinfo=timezone.utc)
        expires = (now + timedelta(days=28)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        with tempfile.TemporaryDirectory() as tmp:
            setup_peer_state(tmp, expires_at=expires)
            with mock.patch.object(self.mod, "probe_environment_id") as probe_mock:
                rc = self.mod.run_keepalive(tmp, renew_within_days=25, now=now)
                self.assertEqual(rc, 0)
                probe_mock.assert_not_called()

    def test_renews_link_within_threshold_and_updates_db(self):
        now = datetime(2026, 12, 25, 20, 0, 0, tzinfo=timezone.utc)
        old_exp = (now + timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        new_exp = (now + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        with tempfile.TemporaryDirectory() as tmp:
            db_path = setup_peer_state(tmp, expires_at=old_exp)
            with (
                mock.patch.object(self.mod, "probe_environment_id", return_value="env-mac-1"),
                mock.patch.object(self.mod, "ping_peer_mcp", return_value=(200, new_exp)) as ping_mock,
            ):
                rc = self.mod.run_keepalive(tmp, renew_within_days=25, now=now)
                self.assertEqual(rc, 0)
                ping_mock.assert_called_once_with(
                    "https://macbook.tail2f4d27.ts.net", "test-bearer-token"
                )
            con = sqlite3.connect(str(db_path))
            row = con.execute(
                "SELECT expires_at, last_reached_at, last_error FROM peer_environment_links WHERE environment_id='env-mac-1'"
            ).fetchone()
            con.close()
            self.assertEqual(row[0], new_exp)
            self.assertEqual(row[1], "2026-12-25T20:00:00.000Z")
            self.assertIsNone(row[2])

    def test_refuses_mismatched_environment_id(self):
        now = datetime(2026, 12, 25, 20, 0, 0, tzinfo=timezone.utc)
        old_exp = (now + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        with tempfile.TemporaryDirectory() as tmp:
            setup_peer_state(tmp, expires_at=old_exp)
            with (
                mock.patch.object(self.mod, "probe_environment_id", return_value="wrong-env-id"),
                mock.patch.object(self.mod, "ping_peer_mcp") as ping_mock,
            ):
                rc = self.mod.run_keepalive(tmp, renew_within_days=25, now=now)
                self.assertEqual(rc, 0)
                ping_mock.assert_not_called()

    def test_unreachable_peer_exits_zero_and_401_exits_nonzero(self):
        now = datetime(2026, 12, 25, 20, 0, 0, tzinfo=timezone.utc)
        old_exp = (now + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        with tempfile.TemporaryDirectory() as tmp:
            setup_peer_state(tmp, expires_at=old_exp)
            with mock.patch.object(self.mod, "probe_environment_id", side_effect=OSError("sleeping")):
                self.assertEqual(self.mod.run_keepalive(tmp, renew_within_days=25, now=now), 0)
            with (
                mock.patch.object(self.mod, "probe_environment_id", return_value="env-mac-1"),
                mock.patch.object(self.mod, "ping_peer_mcp", return_value=(401, None)),
            ):
                self.assertEqual(self.mod.run_keepalive(tmp, renew_within_days=25, now=now), 1)

    def test_normalize_peer_origin_rejects_plain_http_remote(self):
        self.assertIsNone(self.mod.normalize_peer_origin("http://example.com"))
        self.assertEqual(
            self.mod.normalize_peer_origin("https://macbook.tail2f4d27.ts.net/foo"),
            "https://macbook.tail2f4d27.ts.net",
        )
        self.assertEqual(
            self.mod.normalize_peer_origin("http://127.0.0.1:3773"),
            "http://127.0.0.1:3773",
        )


if __name__ == "__main__":
    unittest.main()
