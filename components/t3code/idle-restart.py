"""Idle-safe T3 Code server restarter for NixOS (systemd) and macOS (launchd)."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request


ACTIVE_RUN_STATUSES = ("queued", "preparing", "starting", "running", "waiting")
ACTIVE_WORKFLOW_STATUSES = ("queued", "starting", "running")


def parse_iso_timestamp(value):
    if not value or not isinstance(value, str):
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def probe_running_version(port, timeout=5.0):
    url = f"http://127.0.0.1:{port}/.well-known/t3/environment"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                return None
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    version = payload.get("serverVersion")
    return version if isinstance(version, str) and version else None


def systemd_main_exe(unit):
    try:
        active = subprocess.check_output(
            ["systemctl", "is-active", unit],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
        if active != "active":
            return None
        pid_text = subprocess.check_output(
            ["systemctl", "show", "-p", "MainPID", "--value", unit],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
        pid = int(pid_text)
        if pid <= 0:
            return None
        return os.path.realpath(f"/proc/{pid}/exe")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _table_exists(connection, table_name):
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(connection, table_name):
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table_name})")}


def inspect_idle_state(state_dir, idle_seconds=300, now=None):
    """Return (is_idle: bool, reason: str) by inspecting T3 Code's SQLite state read-only."""
    current_time = now if now is not None else datetime.now(timezone.utc)
    db_path = Path(state_dir) / "userdata" / "statev2.sqlite"
    if not db_path.exists():
        return True, "no state database present"

    uri = f"file:{db_path}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as error:
        return False, f"unable to open state database safely: {error}"

    try:
        if _table_exists(connection, "orchestration_v2_projection_runs"):
            placeholders = ", ".join("?" for _ in ACTIVE_RUN_STATUSES)
            active_runs = connection.execute(
                f"SELECT COUNT(*) FROM orchestration_v2_projection_runs WHERE status IN ({placeholders})",
                ACTIVE_RUN_STATUSES,
            ).fetchone()[0]
            if active_runs > 0:
                return False, f"{active_runs} active agent run(s)"

            cols = _table_columns(connection, "orchestration_v2_projection_runs")
            ts_parts = []
            if "completed_at" in cols:
                ts_parts.append(
                    "SELECT MAX(completed_at) AS ts FROM orchestration_v2_projection_runs WHERE completed_at IS NOT NULL"
                )
            if "requested_at" in cols:
                ts_parts.append(
                    "SELECT MAX(requested_at) AS ts FROM orchestration_v2_projection_runs WHERE requested_at IS NOT NULL"
                )
            if ts_parts and idle_seconds > 0:
                latest_raw = connection.execute(
                    f"SELECT MAX(ts) FROM ({' UNION ALL '.join(ts_parts)})"
                ).fetchone()[0]
                latest_ts = parse_iso_timestamp(latest_raw)
                if latest_ts is not None:
                    elapsed = (current_time - latest_ts).total_seconds()
                    if elapsed < idle_seconds:
                        remaining = int(max(1, idle_seconds - elapsed))
                        return False, f"recent agent activity ({int(max(0, elapsed))}s ago; waiting {remaining}s)"

        if _table_exists(connection, "orchestration_v2_projection_runtime_requests"):
            pending_requests = connection.execute(
                "SELECT COUNT(*) FROM orchestration_v2_projection_runtime_requests WHERE status = 'pending'"
            ).fetchone()[0]
            if pending_requests > 0:
                return False, f"{pending_requests} pending approval/input request(s)"

        if _table_exists(connection, "workflow_runs"):
            placeholders = ", ".join("?" for _ in ACTIVE_WORKFLOW_STATUSES)
            active_workflows = connection.execute(
                f"SELECT COUNT(*) FROM workflow_runs WHERE status IN ({placeholders})",
                ACTIVE_WORKFLOW_STATUSES,
            ).fetchone()[0]
            if active_workflows > 0:
                return False, f"{active_workflows} active workflow run(s)"

        if _table_exists(connection, "workflow_steps"):
            active_steps = connection.execute(
                "SELECT COUNT(*) FROM workflow_steps WHERE status = 'running'"
            ).fetchone()[0]
            if active_steps > 0:
                return False, f"{active_steps} running workflow step(s)"

        return True, "no active runs, prompts, workflows, or recent activity"
    except sqlite3.Error as error:
        return False, f"unable to inspect state database safely: {error}"
    finally:
        connection.close()


def needs_restart(running_version, expected_version, running_exe=None, expected_exe=None):
    if running_version is None:
        return False, "T3 Code server is not responding on loopback; skipping restart."
    if expected_version and running_version != expected_version:
        return True, f"running {running_version}, deployed {expected_version}"
    if expected_exe and running_exe:
        if os.path.realpath(running_exe) != os.path.realpath(expected_exe):
            return True, f"running executable {running_exe} differs from deployed {expected_exe}"
    return False, f"already running {running_version}"


def wait_for_version(port, expected_version, timeout_seconds=20.0):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        version = probe_running_version(port, timeout=2.0)
        if version is not None and (not expected_version or version == expected_version):
            return version
        time.sleep(1.0)
    return probe_running_version(port, timeout=2.0)


def perform_restart(platform, unit=None, label=None):
    if platform == "systemd":
        if not unit:
            raise RuntimeError("--unit is required for systemd restarts")
        subprocess.run(["systemctl", "restart", unit], check=True, timeout=60)
    elif platform == "launchd":
        if not label:
            raise RuntimeError("--label is required for launchd restarts")
        target = f"gui/{os.getuid()}/{label}"
        subprocess.run(["/bin/launchctl", "kickstart", "-k", target], check=True, timeout=30)
    else:
        raise RuntimeError(f"Unsupported platform: {platform}")


def run_idle_restart(
    *,
    platform,
    state_dir,
    port,
    expected_version,
    expected_exe=None,
    unit=None,
    label=None,
    idle_seconds=300,
    dry_run=False,
):
    running_version = probe_running_version(port)
    running_exe = systemd_main_exe(unit) if (platform == "systemd" and unit) else None
    restart_required, version_reason = needs_restart(
        running_version,
        expected_version,
        running_exe=running_exe,
        expected_exe=expected_exe,
    )
    if not restart_required:
        print(f"t3code-idle-restart: {version_reason}")
        return 0

    idle, idle_reason = inspect_idle_state(state_dir, idle_seconds=idle_seconds)
    if not idle:
        print(f"t3code-idle-restart: restart needed ({version_reason}), deferred: {idle_reason}.")
        return 0

    if dry_run:
        print(f"t3code-idle-restart: dry-run would restart ({version_reason}; {idle_reason}).")
        return 0

    print(f"t3code-idle-restart: restarting ({version_reason}; {idle_reason}).")
    perform_restart(platform, unit=unit, label=label)
    new_version = wait_for_version(port, expected_version)
    if expected_version and new_version != expected_version:
        print(
            f"t3code-idle-restart: restarted, but loopback reported {new_version!r} instead of {expected_version!r}.",
            file=sys.stderr,
        )
        return 1
    print(f"t3code-idle-restart: restarted cleanly onto {new_version}.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Restart T3 Code when outdated and idle.")
    parser.add_argument("--platform", choices=["systemd", "launchd"], required=True)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--port", type=int, default=3773)
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--expected-exe", default=None)
    parser.add_argument("--unit", default=None)
    parser.add_argument("--label", default=None)
    parser.add_argument("--idle-seconds", type=int, default=300)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return run_idle_restart(
        platform=args.platform,
        state_dir=args.state_dir,
        port=args.port,
        expected_version=args.expected_version,
        expected_exe=args.expected_exe,
        unit=args.unit,
        label=args.label,
        idle_seconds=args.idle_seconds,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"t3code-idle-restart: {error}", file=sys.stderr)
        sys.exit(1)
