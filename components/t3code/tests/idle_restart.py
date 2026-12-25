"""Unit tests for idle-safe T3 Code server restarter."""

from datetime import datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent


def load_module():
    path = Path(os.environ.get("T3CODE_IDLE_RESTART", str(ROOT / "idle-restart.py")))
    spec = importlib.util.spec_from_file_location("t3code_idle_restart", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def create_state_db(root):
    db_path = Path(root) / "userdata" / "statev2.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.executescript(
        """
        CREATE TABLE orchestration_v2_projection_runs (
            run_id TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL,
            status TEXT NOT NULL,
            requested_at TEXT NOT NULL,
            completed_at TEXT
        );
        CREATE TABLE orchestration_v2_projection_runtime_requests (
            runtime_request_id TEXT PRIMARY KEY,
            status TEXT NOT NULL
        );
        CREATE TABLE workflow_runs (
            run_id TEXT PRIMARY KEY,
            status TEXT NOT NULL
        );
        CREATE TABLE workflow_steps (
            step_id TEXT PRIMARY KEY,
            status TEXT NOT NULL
        );
        """
    )
    con.commit()
    con.close()
    return db_path


class IdleRestartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_module()

    def test_needs_restart_checks_version_and_exe(self):
        self.assertEqual(self.mod.needs_restart(None, "0.1.18")[0], False)
        self.assertEqual(self.mod.needs_restart("0.1.18", "0.1.18")[0], False)
        self.assertEqual(self.mod.needs_restart("0.1.17", "0.1.18")[0], True)
        self.assertEqual(
            self.mod.needs_restart(
                "0.1.18",
                "0.1.18",
                running_exe="/nix/store/aaa/t3",
                expected_exe="/nix/store/bbb/t3",
            )[0],
            True,
        )
        self.assertEqual(
            self.mod.needs_restart(
                "0.1.18",
                "0.1.18",
                running_exe="/nix/store/aaa/t3",
                expected_exe="/nix/store/aaa/t3",
            )[0],
            False,
        )

    def test_idle_when_no_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            idle, _ = self.mod.inspect_idle_state(tmp)
            self.assertTrue(idle)

    def test_busy_on_active_run_pending_request_workflow_or_cooldown(self):
        now = datetime(2026, 12, 25, 20, 0, 0, tzinfo=timezone.utc)
        old_ts = (now - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        recent_ts = (now - timedelta(seconds=45)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

        with tempfile.TemporaryDirectory() as tmp:
            db = create_state_db(tmp)
            con = sqlite3.connect(str(db))
            # Old completed run -> idle
            con.execute(
                "INSERT INTO orchestration_v2_projection_runs VALUES ('r1', 't1', 'completed', ?, ?)",
                (old_ts, old_ts),
            )
            con.commit()
            idle, _ = self.mod.inspect_idle_state(tmp, idle_seconds=300, now=now)
            self.assertTrue(idle)

            # Recent completed run within cooldown -> busy
            con.execute(
                "INSERT INTO orchestration_v2_projection_runs VALUES ('r2', 't1', 'completed', ?, ?)",
                (recent_ts, recent_ts),
            )
            con.commit()
            idle, reason = self.mod.inspect_idle_state(tmp, idle_seconds=300, now=now)
            self.assertFalse(idle)
            self.assertIn("recent agent activity", reason)

            # Move r2 to old, add active running run -> busy
            con.execute("UPDATE orchestration_v2_projection_runs SET requested_at=?, completed_at=? WHERE run_id='r2'", (old_ts, old_ts))
            con.execute(
                "INSERT INTO orchestration_v2_projection_runs VALUES ('r3', 't2', 'running', ?, NULL)",
                (old_ts,),
            )
            con.commit()
            idle, reason = self.mod.inspect_idle_state(tmp, idle_seconds=300, now=now)
            self.assertFalse(idle)
            self.assertIn("active agent run", reason)

            # Finish r3, add pending approval request -> busy
            con.execute("UPDATE orchestration_v2_projection_runs SET status='completed', completed_at=? WHERE run_id='r3'", (old_ts,))
            con.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES ('req1', 'pending')")
            con.commit()
            idle, reason = self.mod.inspect_idle_state(tmp, idle_seconds=300, now=now)
            self.assertFalse(idle)
            self.assertIn("pending approval", reason)

            # Resolve request, add active workflow -> busy
            con.execute("UPDATE orchestration_v2_projection_runtime_requests SET status='resolved'")
            con.execute("INSERT INTO workflow_runs VALUES ('w1', 'running')")
            con.commit()
            idle, reason = self.mod.inspect_idle_state(tmp, idle_seconds=300, now=now)
            self.assertFalse(idle)
            self.assertIn("active workflow", reason)

            # Complete workflow -> idle again
            con.execute("UPDATE workflow_runs SET status='completed'")
            con.commit()
            con.close()
            idle, _ = self.mod.inspect_idle_state(tmp, idle_seconds=300, now=now)
            self.assertTrue(idle)

    def test_run_idle_restart_defers_when_busy_and_restarts_when_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(self.mod, "probe_running_version", return_value="0.1.17"),
                mock.patch.object(self.mod, "inspect_idle_state", return_value=(False, "1 active agent run(s)")),
                mock.patch.object(self.mod, "perform_restart") as restart_mock,
            ):
                rc = self.mod.run_idle_restart(
                    platform="systemd",
                    unit="t3code.service",
                    state_dir=tmp,
                    port=3773,
                    expected_version="0.1.18",
                )
                self.assertEqual(rc, 0)
                restart_mock.assert_not_called()

            with (
                mock.patch.object(self.mod, "probe_running_version", return_value="0.1.17"),
                mock.patch.object(self.mod, "inspect_idle_state", return_value=(True, "idle")),
                mock.patch.object(self.mod, "perform_restart") as restart_mock,
                mock.patch.object(self.mod, "wait_for_version", return_value="0.1.18"),
            ):
                rc = self.mod.run_idle_restart(
                    platform="launchd",
                    label="com.therealrishabh.t3code",
                    state_dir=tmp,
                    port=3773,
                    expected_version="0.1.18",
                )
                self.assertEqual(rc, 0)
                restart_mock.assert_called_once_with(
                    "launchd", unit=None, label="com.therealrishabh.t3code"
                )


if __name__ == "__main__":
    unittest.main()
