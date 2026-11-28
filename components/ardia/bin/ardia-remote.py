#!/usr/bin/env python3
"""Tailnet SSH proxy exposing MacBook's Ardia CLI controls on nixos-pc.

Invokes the MacBook's Apple-signed ``~/.local/bin/ardia`` over a multiplexed
Tailscale SSH connection so server agents get full Ardia CLI + CDP browser
controls with zero macOS control-socket doorbell prompts.

Local file arguments for ``ardia browse screenshot``, ``ardia browse pdf``,
``ardia browse snapshot --with-screenshot``, and ``ardia browse upload`` are
synced transparently between nixos-pc and the MacBook.
"""

from __future__ import annotations

import json
import os
import secrets
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Sequence

DEFAULT_REMOTE_HOST = "rishabhgoel@macbook.tail2f4d27.ts.net"
DEFAULT_REMOTE_BIN = "$HOME/.local/bin/ardia"
DEFAULT_HOOK_CLIENT_BIN = "/run/current-system/sw/bin/ardia-hook-client"
DEFAULT_CONTROL_PERSIST = "120s"
DEFAULT_CONNECT_TIMEOUT = "5"

# Shared ardia CLI options that take a separate value argument before or after
# the subcommand (e.g. ``--data-dir /path``, ``--timeout 10``).
VALUE_FLAGS = frozenset(
    {
        "--data-dir",
        "--profile",
        "--window",
        "--tab",
        "--session",
        "--namespace",
        "--port",
        "--timeout",
        "--format",
        "--viewport",
        "--color",
        "--output",
        "-o",
    }
)

SCREENSHOT_VALUE_FLAGS = frozenset({"--selector", "--tab", "--window", "--format", "--quality"})
PDF_VALUE_FLAGS = frozenset({"--tab", "--window", "--paper", "--margin"})
BROWSE_URL_SUBCOMMANDS = frozenset({"open", "goto", "navigate", "visit", "read"})
BROWSE_URL_VALUE_FLAGS = frozenset({"--links", "-s", "--selector", "--wait", "--timeout"})


def get_remote_host() -> str:
    return os.environ.get("ARDIA_REMOTE_HOST", DEFAULT_REMOTE_HOST).strip() or DEFAULT_REMOTE_HOST


def get_remote_bin() -> str:
    return os.environ.get("ARDIA_REMOTE_BIN", DEFAULT_REMOTE_BIN).strip() or DEFAULT_REMOTE_BIN


def get_ssh_cache_dir() -> Path:
    base = os.environ.get("ARDIA_SSH_CACHE_DIR")
    if base:
        return Path(base)
    xdg = os.environ.get("XDG_CACHE_HOME")
    root = Path(xdg) if xdg else Path.home() / ".cache"
    return root / "ardia-ssh"


def build_ssh_base_cmd(
    *,
    host: str | None = None,
    cache_dir: Path | None = None,
    allocate_tty: bool = False,
) -> list[str]:
    target = host or get_remote_host()
    cdir = cache_dir or get_ssh_cache_dir()
    cdir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(cdir, 0o700)
    except OSError:
        pass

    control_path = str(cdir / "%C")
    persist = os.environ.get("ARDIA_SSH_CONTROL_PERSIST", DEFAULT_CONTROL_PERSIST)
    timeout = os.environ.get("ARDIA_SSH_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT)

    cmd = [
        "ssh",
        "-T" if not allocate_tty else "-t",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={timeout}",
        "-o",
        "ControlMaster=auto",
        "-o",
        f"ControlPersist={persist}",
        "-o",
        f"ControlPath={control_path}",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=2",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "LogLevel=ERROR",
        target,
    ]
    return cmd


def extract_browse_bypass_urls(argv: Sequence[str]) -> list[str]:
    """Return URLs opened by ``ardia browse`` commands so the Mac router won't detach session tabs."""
    found = _find_browse_subcommand(argv)
    if found is None:
        return []
    _, subcmd, sub_idx = found
    start_idx = sub_idx + 1
    if subcmd == "tab":
        # Handle ``ardia browse tab new <url>``
        if start_idx >= len(argv) or argv[start_idx] != "new":
            return []
        start_idx += 1
    elif subcmd not in BROWSE_URL_SUBCOMMANDS:
        return []

    urls: list[str] = []
    i = start_idx
    after_double_dash = False
    while i < len(argv):
        tok = argv[i]
        if not after_double_dash:
            if tok == "--":
                after_double_dash = True
                i += 1
                continue
            if tok.startswith("-"):
                if (tok in VALUE_FLAGS or tok in BROWSE_URL_VALUE_FLAGS) and "=" not in tok:
                    i += 2
                else:
                    i += 1
                continue
        val = tok.strip()
        if val.startswith(("http://", "https://")):
            urls.append(val)
        elif val and "://" not in val and "." in val and not val.startswith("/"):
            urls.append(f"https://{val}")
            urls.append(f"http://{val}")
        i += 1
    return urls


def build_remote_ardia_shell(
    args: Sequence[str],
    *,
    remote_bin: str | None = None,
    bypass_urls: Sequence[str] | None = None,
) -> str:
    binary = remote_bin or get_remote_bin()
    # Keep $HOME expansion intact for the default "$HOME/.local/bin/ardia" while
    # quoting custom literal paths safely.
    if binary.startswith("$HOME/"):
        bin_expr = '"$HOME"/' + shlex.quote(binary[len("$HOME/") :])
    elif binary.startswith("~/"):
        bin_expr = '"$HOME"/' + shlex.quote(binary[2:])
    else:
        bin_expr = shlex.quote(binary)

    quoted_args = " ".join(shlex.quote(a) for a in args)
    # Include Nix/Homebrew/local paths so any child programs resolve cleanly.
    prefix = 'export PATH="$HOME/.local/bin:/run/current-system/sw/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"; '

    urls = list(bypass_urls) if bypass_urls is not None else extract_browse_bypass_urls(args)
    if urls:
        payload = json.dumps({"control": "bypass", "urls": urls, "ttlSeconds": 10.0}, separators=(",", ":"))
        hook_bin = shlex.quote(os.environ.get("ARDIA_REMOTE_HOOK_CLIENT_BIN", DEFAULT_HOOK_CLIENT_BIN))
        prefix += f"printf '%s\\n' {shlex.quote(payload)} | {hook_bin} >/dev/null 2>&1 || true; "

    if quoted_args:
        return f"{prefix}exec {bin_expr} {quoted_args}"
    return f"{prefix}exec {bin_expr}"


def _find_browse_subcommand(argv: Sequence[str]) -> tuple[int, str, int] | None:
    """Return ``(browse_idx, subcommand, sub_idx)`` if argv invokes ``ardia browse <subcmd>``."""
    i = 0
    browse_idx: int | None = None
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            break
        if tok.startswith("-"):
            if tok in VALUE_FLAGS and "=" not in tok:
                i += 2
            else:
                i += 1
            continue
        if browse_idx is None:
            if tok != "browse":
                return None
            browse_idx = i
            i += 1
            continue
        return (browse_idx, tok, i)
    return None


def _is_local_output_path(value: str) -> bool:
    return bool(value) and value != "-" and not value.startswith("-")


def plan_file_transfers(
    argv: Sequence[str],
    *,
    token: str | None = None,
) -> tuple[list[str], list[tuple[str, Path]], list[tuple[Path, str]], list[str]]:
    """Inspect argv and rewrite local paths for file-producing/uploading browse subcommands.

    Returns ``(rewritten_argv, downloads, uploads, cleanup_paths)`` where:
    - ``downloads`` is a list of ``(remote_path, local_path)`` to fetch after command succeeds.
    - ``uploads`` is a list of ``(local_path, remote_path)`` to push before command runs.
    - ``cleanup_paths`` is a list of remote temp paths/dirs to delete in ``finally``.
    """
    rewritten = list(argv)
    downloads: list[tuple[str, Path]] = []
    uploads: list[tuple[Path, str]] = []
    cleanup_paths: list[str] = []

    found = _find_browse_subcommand(rewritten)
    if found is None:
        return rewritten, downloads, uploads, cleanup_paths

    _, subcmd, sub_idx = found
    rand = token or secrets.token_hex(8)

    if subcmd in ("screenshot", "pdf"):
        ext = ".png" if subcmd == "screenshot" else ".pdf"
        val_flags = SCREENSHOT_VALUE_FLAGS if subcmd == "screenshot" else PDF_VALUE_FLAGS
        i = sub_idx + 1
        while i < len(rewritten):
            tok = rewritten[i]
            if tok == "--":
                if i + 1 < len(rewritten) and _is_local_output_path(rewritten[i + 1]):
                    local_path = Path(rewritten[i + 1])
                    suffix = local_path.suffix or ext
                    remote_path = f"/tmp/ardia-remote-{rand}{suffix}"
                    rewritten[i + 1] = remote_path
                    downloads.append((remote_path, local_path))
                    cleanup_paths.append(remote_path)
                break
            if tok in ("--output", "-o") and i + 1 < len(rewritten):
                if _is_local_output_path(rewritten[i + 1]):
                    local_path = Path(rewritten[i + 1])
                    suffix = local_path.suffix or ext
                    remote_path = f"/tmp/ardia-remote-{rand}{suffix}"
                    rewritten[i + 1] = remote_path
                    downloads.append((remote_path, local_path))
                    cleanup_paths.append(remote_path)
                i += 2
                continue
            if tok.startswith("--output="):
                val = tok.split("=", 1)[1]
                if _is_local_output_path(val):
                    local_path = Path(val)
                    suffix = local_path.suffix or ext
                    remote_path = f"/tmp/ardia-remote-{rand}{suffix}"
                    rewritten[i] = f"--output={remote_path}"
                    downloads.append((remote_path, local_path))
                    cleanup_paths.append(remote_path)
                i += 1
                continue
            if tok.startswith("-"):
                if (tok in val_flags or tok in VALUE_FLAGS) and "=" not in tok:
                    i += 2
                else:
                    i += 1
                continue
            if _is_local_output_path(tok):
                local_path = Path(tok)
                suffix = local_path.suffix or ext
                remote_path = f"/tmp/ardia-remote-{rand}{suffix}"
                rewritten[i] = remote_path
                downloads.append((remote_path, local_path))
                cleanup_paths.append(remote_path)
            break

    elif subcmd == "snapshot":
        i = sub_idx + 1
        while i < len(rewritten):
            tok = rewritten[i]
            if tok == "--with-screenshot" and i + 1 < len(rewritten):
                if _is_local_output_path(rewritten[i + 1]):
                    local_path = Path(rewritten[i + 1])
                    suffix = local_path.suffix or ".png"
                    remote_path = f"/tmp/ardia-remote-{rand}{suffix}"
                    rewritten[i + 1] = remote_path
                    downloads.append((remote_path, local_path))
                    cleanup_paths.append(remote_path)
                i += 2
                continue
            if tok.startswith("--with-screenshot="):
                val = tok.split("=", 1)[1]
                if _is_local_output_path(val):
                    local_path = Path(val)
                    suffix = local_path.suffix or ".png"
                    remote_path = f"/tmp/ardia-remote-{rand}{suffix}"
                    rewritten[i] = f"--with-screenshot={remote_path}"
                    downloads.append((remote_path, local_path))
                    cleanup_paths.append(remote_path)
                i += 1
                continue
            i += 1

    elif subcmd == "upload":
        # ardia browse upload <ref> <file1> [file2 ...]
        remote_dir = f"/tmp/ardia-upload-{rand}"
        positional_indices: list[int] = []
        i = sub_idx + 1
        while i < len(rewritten):
            tok = rewritten[i]
            if tok == "--":
                positional_indices.extend(range(i + 1, len(rewritten)))
                break
            if tok.startswith("-"):
                if tok in VALUE_FLAGS and "=" not in tok:
                    i += 2
                else:
                    i += 1
                continue
            positional_indices.append(i)
            i += 1
        # Skip the first positional (element ref), stage remaining local files.
        file_indices = positional_indices[1:]
        for idx, pos in enumerate(file_indices):
            local_path = Path(rewritten[pos])
            if local_path.is_file():
                safe_name = local_path.name.replace("/", "_") or f"file-{idx}"
                remote_path = f"{remote_dir}/{idx}-{safe_name}"
                rewritten[pos] = remote_path
                uploads.append((local_path, remote_path))
        if uploads:
            cleanup_paths.append(remote_dir)

    return rewritten, downloads, uploads, cleanup_paths


def _upload_file(ssh_base: list[str], local_path: Path, remote_path: str) -> None:
    remote_dir = shlex.quote(str(Path(remote_path).parent))
    remote_q = shlex.quote(remote_path)
    cmd = ssh_base + [f"mkdir -p -m 700 {remote_dir} && cat > {remote_q}"]
    with local_path.open("rb") as fh:
        proc = subprocess.run(cmd, stdin=fh, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Failed to stage {local_path} to MacBook: {err}")


def _download_file(ssh_base: list[str], remote_path: str, local_path: Path) -> bool:
    remote_q = shlex.quote(remote_path)
    cmd = ssh_base + [f"test -f {remote_q} && cat {remote_q}"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        return False
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_bytes(proc.stdout)
    return True


def _cleanup_remote(ssh_base: list[str], paths: Sequence[str]) -> None:
    if not paths:
        return
    quoted = " ".join(shlex.quote(p) for p in paths)
    subprocess.run(
        ssh_base + [f"rm -rf -- {quoted}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def run_homelab_status() -> int:
    host = get_remote_host()
    ssh_base = build_ssh_base_cmd(host=host)
    print(f"Target MacBook: {host}")

    probe = subprocess.run(
        ssh_base + ["echo ok"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if probe.returncode != 0 or probe.stdout.strip() != "ok":
        print(f"Tailnet SSH:    FAILED ({probe.stderr.strip() or 'unreachable'})")
        return 2
    print("Tailnet SSH:    OK")

    cli_check = subprocess.run(
        ssh_base + ['test -x "$HOME/.local/bin/ardia" && echo installed || echo missing'],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    cli_state = cli_check.stdout.strip()
    if cli_state != "installed":
        print("Ardia CLI:      NOT INSTALLED (~/.local/bin/ardia missing)")
        print("                Open Ardia -> Settings -> Plugins -> Command Line -> Install")
        return 1
    print("Ardia CLI:      OK (~/.local/bin/ardia)")

    hello = subprocess.run(
        ssh_base + [build_remote_ardia_shell(["call", "hello"])],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if hello.returncode == 0:
        print(f"Control Socket: OK ({hello.stdout.strip()})")
    else:
        print(f"Control Socket: NOT READY ({hello.stderr.strip() or hello.stdout.strip()})")

    router = subprocess.run(
        ssh_base + ["/run/current-system/sw/bin/ardia-space-router status"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if router.returncode == 0:
        print(f"Space Router:   {router.stdout.strip()}")
    else:
        print(f"Space Router:   NOT RUNNING ({router.stderr.strip() or router.stdout.strip()})")

    return 0 if hello.returncode == 0 else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if args == ["--homelab-status"] or args == ["homelab", "status"]:
        return run_homelab_status()

    host = get_remote_host()
    ssh_base = build_ssh_base_cmd(host=host)
    rewritten, downloads, uploads, cleanup_paths = plan_file_transfers(args)

    try:
        for local_path, remote_path in uploads:
            _upload_file(ssh_base, local_path, remote_path)

        remote_cmd = build_remote_ardia_shell(rewritten)
        proc = subprocess.run(ssh_base + [remote_cmd])

        if proc.returncode == 0:
            for remote_path, local_path in downloads:
                if not _download_file(ssh_base, remote_path, local_path):
                    print(
                        f"ardia (homelab proxy): expected output file was not created at {remote_path}",
                        file=sys.stderr,
                    )
        elif proc.returncode == 127:
            print(
                "ardia (homelab proxy): ~/.local/bin/ardia is not installed on the MacBook.\n"
                "Enable it once in Ardia -> Settings -> Plugins -> Command Line -> Install.",
                file=sys.stderr,
            )
        elif proc.returncode == 255:
            print(
                f"ardia (homelab proxy): failed to reach MacBook over Tailnet SSH ({host}).",
                file=sys.stderr,
            )

        return proc.returncode
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"ardia (homelab proxy): {exc}", file=sys.stderr)
        return 2
    finally:
        if cleanup_paths:
            _cleanup_remote(ssh_base, cleanup_paths)


if __name__ == "__main__":
    raise SystemExit(main())
