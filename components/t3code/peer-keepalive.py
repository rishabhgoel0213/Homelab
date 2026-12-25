"""Periodic keepalive for T3 Code linked peer environments.

T3 Code extends peer-link sessions on a 30-day sliding window whenever an
authenticated /mcp or peer-thread request succeeds, returning the renewed
expiry in the `t3-link-expires-at` response header. When a linked machine is
not actively used for 30 days, the link lapses because status checks only hit
unauthenticated metadata endpoints.

This script checks active linked peers and, whenever a link is within
`--renew-within-days` of expiring, sends a single lightweight MCP `initialize`
call (and cleans up the session with `DELETE /mcp`) so both the peer's
`auth_sessions` row and the local `peer_environment_links.expires_at` stay
fresh.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request


MCP_PROTOCOL_VERSION = "2025-06-18"
LINK_EXPIRES_HEADER = "t3-link-expires-at"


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


def format_iso_utc(value):
    utc_value = value.astimezone(timezone.utc)
    return utc_value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc_value.microsecond // 1000:03d}Z"


def is_safe_secret_name(name):
    return bool(name) and "/" not in name and "\\" not in name and "\0" not in name and ".." not in name


def normalize_peer_origin(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        return None
    if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def probe_environment_id(origin, timeout=10.0):
    request = urllib.request.Request(
        f"{origin}/.well-known/t3/environment",
        headers={"Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            return None
        payload = json.loads(response.read().decode("utf-8"))
    env_id = payload.get("environmentId")
    return env_id if isinstance(env_id, str) else None


def ping_peer_mcp(origin, token, timeout=15.0):
    """Send an authenticated MCP initialize request and return (status, new_expiry_str)."""
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "t3code-peer-keepalive", "version": "1"},
            },
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{origin}/mcp",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            expires_header = response.headers.get(LINK_EXPIRES_HEADER)
            session_id = response.headers.get("mcp-session-id")
            response.read()
    except urllib.error.HTTPError as error:
        return error.code, None

    if session_id:
        cleanup = urllib.request.Request(
            f"{origin}/mcp",
            method="DELETE",
            headers={
                "Authorization": f"Bearer {token}",
                "Mcp-Session-Id": session_id,
                "Mcp-Protocol-Version": MCP_PROTOCOL_VERSION,
            },
        )
        try:
            with urllib.request.urlopen(cleanup, timeout=5.0):
                pass
        except (OSError, urllib.error.URLError):
            pass

    return status, expires_header


def read_peer_links(db_path):
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    try:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'peer_environment_links'"
        ).fetchone()
        if exists is None:
            return []
        cols = {row[1] for row in connection.execute("PRAGMA table_info(peer_environment_links)")}
        fenced_expr = "fenced" if "fenced" in cols else "1 AS fenced"
        rows = connection.execute(
            f"""
            SELECT environment_id, secret_name, label, urls_json, linked_at, expires_at, {fenced_expr}
            FROM peer_environment_links
            ORDER BY label, environment_id
            """
        ).fetchall()
    finally:
        connection.close()

    links = []
    for env_id, secret_name, label, urls_json, linked_at, expires_at, fenced in rows:
        try:
            urls = json.loads(urls_json)
            if not isinstance(urls, list):
                urls = []
        except ValueError:
            urls = []
        links.append(
            {
                "environment_id": env_id,
                "secret_name": secret_name,
                "label": label,
                "urls": [u for u in urls if isinstance(u, str)],
                "linked_at": linked_at,
                "expires_at": expires_at if fenced == 1 else linked_at,
                "fenced": fenced == 1,
            }
        )
    return links


def record_peer_renewal(db_path, environment_id, reached_at_iso, new_expires_iso=None):
    connection = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        connection.execute("PRAGMA busy_timeout = 5000")
        with connection:
            if new_expires_iso is not None:
                connection.execute(
                    """
                    UPDATE peer_environment_links
                    SET expires_at = CASE WHEN expires_at < ? THEN ? ELSE expires_at END,
                        last_reached_at = ?,
                        last_error = NULL
                    WHERE environment_id = ?
                    """,
                    (new_expires_iso, new_expires_iso, reached_at_iso, environment_id),
                )
            else:
                connection.execute(
                    """
                    UPDATE peer_environment_links
                    SET last_reached_at = ?, last_error = NULL
                    WHERE environment_id = ?
                    """,
                    (reached_at_iso, environment_id),
                )
    finally:
        connection.close()


def run_keepalive(state_dir, renew_within_days=25.0, force=False, dry_run=False, now=None):
    current_time = now if now is not None else datetime.now(timezone.utc)
    userdata = Path(state_dir) / "userdata"
    db_path = userdata / "statev2.sqlite"
    secrets_dir = userdata / "secrets"

    if not db_path.exists():
        print("t3code-peer-keepalive: state database not found; nothing to renew.")
        return 0

    links = read_peer_links(db_path)
    if not links:
        print("t3code-peer-keepalive: no linked peer environments.")
        return 0

    threshold = timedelta(days=renew_within_days)
    had_auth_rejection = False

    for link in links:
        label = link["label"]
        env_id = link["environment_id"]
        if not link["fenced"]:
            print(f"t3code-peer-keepalive: skipping unfenced legacy link {label}.")
            continue

        expires_at = parse_iso_timestamp(link["expires_at"])
        if expires_at is None:
            print(f"t3code-peer-keepalive: skipping {label} (unreadable expiry).", file=sys.stderr)
            continue

        remaining = expires_at - current_time
        if remaining <= timedelta(0):
            print(
                f"t3code-peer-keepalive: {label} already expired at {link['expires_at']}; manual re-link required.",
                file=sys.stderr,
            )
            had_auth_rejection = True
            continue

        if not force and remaining > threshold:
            days_left = remaining.total_seconds() / 86400.0
            print(
                f"t3code-peer-keepalive: {label} fresh ({days_left:.1f}d remaining; threshold {renew_within_days:g}d)."
            )
            continue

        secret_name = link["secret_name"]
        if not is_safe_secret_name(secret_name):
            print(f"t3code-peer-keepalive: refusing unsafe secret name for {label}.", file=sys.stderr)
            continue

        secret_path = secrets_dir / f"{secret_name}.bin"
        if not secret_path.exists():
            print(f"t3code-peer-keepalive: missing credential file for {label}.", file=sys.stderr)
            continue

        if dry_run:
            days_left = remaining.total_seconds() / 86400.0
            print(f"t3code-peer-keepalive: dry-run would renew {label} ({days_left:.1f}d remaining).")
            continue

        token = secret_path.read_bytes().decode("utf-8").strip()
        if not token:
            print(f"t3code-peer-keepalive: empty credential for {label}.", file=sys.stderr)
            continue

        renewed = False
        rejected = False
        for raw_url in link["urls"]:
            origin = normalize_peer_origin(raw_url)
            if origin is None:
                continue
            try:
                answered_id = probe_environment_id(origin)
            except (OSError, ValueError, urllib.error.URLError):
                continue
            if answered_id != env_id:
                print(
                    f"t3code-peer-keepalive: {origin} answered with unexpected environmentId; skipping.",
                    file=sys.stderr,
                )
                continue

            try:
                status, new_expiry_header = ping_peer_mcp(origin, token)
            except (OSError, urllib.error.URLError):
                continue

            if status == 200:
                reached_iso = format_iso_utc(current_time)
                parsed_new = parse_iso_timestamp(new_expiry_header) if new_expiry_header else None
                new_iso = format_iso_utc(parsed_new) if (parsed_new and parsed_new > expires_at) else None
                record_peer_renewal(db_path, env_id, reached_iso, new_expires_iso=new_iso)
                if new_iso:
                    print(f"t3code-peer-keepalive: renewed {label} until {new_iso}.")
                else:
                    print(f"t3code-peer-keepalive: reached {label} (expiry remains {link['expires_at']}).")
                renewed = True
                break

            if status in (401, 403):
                print(
                    f"t3code-peer-keepalive: {label} rejected credential (HTTP {status}); re-link required.",
                    file=sys.stderr,
                )
                rejected = True
                had_auth_rejection = True
                break

        if not renewed and not rejected:
            print(f"t3code-peer-keepalive: {label} unreachable right now; will retry on next timer tick.")

    return 1 if had_auth_rejection else 0


def main():
    parser = argparse.ArgumentParser(description="Keep T3 Code peer-environment links renewed.")
    parser.add_argument("--state-dir", default="/srv/state/t3code")
    parser.add_argument("--renew-within-days", type=float, default=25.0)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return run_keepalive(
        state_dir=args.state_dir,
        renew_within_days=args.renew_within_days,
        force=args.force,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, sqlite3.Error) as error:
        print(f"t3code-peer-keepalive: {error}", file=sys.stderr)
        sys.exit(1)
