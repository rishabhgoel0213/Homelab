#!/usr/bin/env python3
"""Declarative Space Reconciler & Pre-Load Jev Auto-Space Router for Ardia.

Runs as a lightweight local Unix-socket daemon on macOS alongside Ardia's
``ardia hooks run`` runner:

1. **Declarative Spaces:** Reconciles the Nix-declared Spaces (Default, School,
   Personal, ...) against Ardia via the official Apple-signed ``~/.local/bin/ardia``
   CLI (zero macOS control-socket doorbell prompts). Each Space is an isolated
   Ardia profile with its own Chromium cookie jar.
2. **Pre-Load Jev Auto-Space Routing:** Handles ``tab.opening`` and
   ``link.opening`` decide requests forwarded by ``ardia-hook-client``.
   - Warm/cached hosts answer in <2 ms (well within Ardia's 250 ms deadline).
   - Fast Jev replies (<185 ms) answer directly before the page loads.
   - Cold Jev misses still in flight at ~185 ms return ``{"cancel": true}`` or
     ``{"drop": true}`` BEFORE Ardia's 250 ms deadline so ZERO wrong-space
     HTTP requests or cookies fire; the daemon keeps awaiting Jev and then opens
     the URL directly into the target Space (or falls back to the source Space
     on stay/error) with a short-lived bypass entry to prevent loops.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

try:
    import httpx
except ImportError:  # pragma: no cover - fallback when httpx unavailable in minimal env
    httpx = None  # type: ignore[assignment]

LOG = logging.getLogger("ardia-space-router")

DEFAULT_CONFIG_PATH = Path("/etc/ardia/homelab-config.json")
DEFAULT_SOCKET_PATH = Path.home() / ".cache" / "ardia-space-router" / "router.sock"
DEFAULT_STATE_DIR = Path.home() / ".cache" / "ardia-space-router"
DEFAULT_HOOKS_PATH = Path.home() / ".config" / "ardia" / "hooks.json"
DEFAULT_ARDIA_BIN = Path.home() / ".local" / "bin" / "ardia"
DEFAULT_HOOK_CLIENT_BIN = "/run/current-system/sw/bin/ardia-hook-client"
DEFAULT_ROUTER_ENDPOINT = "https://zen-router.internal.therealrishabh.com"

MANAGED_HOOK_NAMES = (
    "homelab-jev-tab-router",
    "homelab-jev-link-router",
)

BLANK_TAB_URLS: frozenset[str] = frozenset(
    {
        "",
        "about:blank",
        "ardia://newtab",
        "ardia://newtab/",
        "chrome://newtab",
        "chrome://newtab/",
    }
)

MULTI_TOPIC_HOSTS: frozenset[str] = frozenset(
    {
        "youtube.com",
        "youtu.be",
        "m.youtube.com",
        "docs.google.com",
        "drive.google.com",
        "sheets.google.com",
        "slides.google.com",
        "github.com",
        "gitlab.com",
        "reddit.com",
        "old.reddit.com",
        "notion.so",
        "chatgpt.com",
        "claude.ai",
        "gemini.google.com",
        "google.com",
        "bing.com",
        "duckduckgo.com",
        "wikipedia.org",
        "en.wikipedia.org",
        "arxiv.org",
        "medium.com",
        "substack.com",
        "x.com",
        "twitter.com",
        "linkedin.com",
        "localhost",
        "127.0.0.1",
    }
)

TRANSIENT_HOST_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(^|\.)duosecurity\.com$", re.IGNORECASE),
    re.compile(r"(^|\.)auth0\.com$", re.IGNORECASE),
    re.compile(r"(^|\.)okta\.com$", re.IGNORECASE),
    re.compile(r"(^|\.)login\.microsoftonline\.com$", re.IGNORECASE),
    re.compile(r"(^|\.)login\.live\.com$", re.IGNORECASE),
    re.compile(r"(^|\.)shib\.idm\.umd\.edu$", re.IGNORECASE),
    re.compile(r"(^|\.)sso\.", re.IGNORECASE),
    re.compile(r"(^|\.)idp\.", re.IGNORECASE),
    re.compile(r"(^|\.)checkout\.stripe\.com$", re.IGNORECASE),
)

TRANSIENT_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/o/oauth2(/|$)", re.IGNORECASE),
    re.compile(r"/oauth2?(/|$)", re.IGNORECASE),
    re.compile(r"/saml2?(/|$)", re.IGNORECASE),
    re.compile(r"/openid(/|$)", re.IGNORECASE),
    re.compile(r"/authorize(/|$)", re.IGNORECASE),
    re.compile(r"/signin/v2/", re.IGNORECASE),
    re.compile(r"/ServiceLogin", re.IGNORECASE),
)


@dataclass(frozen=True)
class SpaceSpec:
    key: str
    name: str
    color: str | None = None
    icon: str | None = None
    default: bool = False
    criteria: str = ""


@dataclass(frozen=True)
class RouterSettings:
    enable: bool = True
    endpoint: str = DEFAULT_ROUTER_ENDPOINT
    sync_deadline_ms: int = 185
    async_timeout_seconds: float = 2.5
    host_cache_ttl_seconds: float = 6 * 3600
    page_cache_ttl_seconds: float = 15 * 60
    bypass_ttl_seconds: float = 6.0
    hook_client_bin: str = DEFAULT_HOOK_CLIENT_BIN


@dataclass(frozen=True)
class HomelabArdiaConfig:
    spaces: tuple[SpaceSpec, ...] = field(default_factory=tuple)
    router: RouterSettings = field(default_factory=RouterSettings)


def load_config(path: Path) -> HomelabArdiaConfig:
    raw = json.loads(path.read_text(encoding="utf-8"))
    spaces: list[SpaceSpec] = []
    for item in raw.get("spaces", []):
        spaces.append(
            SpaceSpec(
                key=str(item["key"]).strip(),
                name=str(item["name"]).strip(),
                color=item.get("color"),
                icon=item.get("icon"),
                default=bool(item.get("default", False)),
                criteria=str(item.get("criteria", "")).strip(),
            )
        )
    r = raw.get("router", {})
    settings = RouterSettings(
        enable=bool(r.get("enable", True)),
        endpoint=str(r.get("endpoint", DEFAULT_ROUTER_ENDPOINT)).rstrip("/"),
        sync_deadline_ms=int(r.get("syncDeadlineMs", 185)),
        async_timeout_seconds=float(r.get("asyncTimeoutSeconds", 2.5)),
        host_cache_ttl_seconds=float(r.get("hostCacheTtlSeconds", 6 * 3600)),
        page_cache_ttl_seconds=float(r.get("pageCacheTtlSeconds", 15 * 60)),
        bypass_ttl_seconds=float(r.get("bypassTtlSeconds", 6.0)),
        hook_client_bin=str(r.get("hookClientBin", DEFAULT_HOOK_CLIENT_BIN)),
    )
    return HomelabArdiaConfig(spaces=tuple(spaces), router=settings)


def normalize_host(host: str) -> str:
    h = host.strip().lower()
    if h.startswith("www."):
        h = h[4:]
    return h


def is_multi_topic_host(host: str) -> bool:
    norm = normalize_host(host)
    if norm in MULTI_TOPIC_HOSTS:
        return True
    if norm.endswith(".internal.therealrishabh.com"):
        return False
    return any(norm.endswith("." + item) for item in MULTI_TOPIC_HOSTS)


def classify_non_routable(url: str) -> str | None:
    if not url or not isinstance(url, str):
        return "empty_url"
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return "non_http_scheme"
    host = normalize_host(parsed.hostname or "")
    if not host:
        return "missing_host"
    if host == "accounts.google.com" and any(
        p.search(parsed.path or "") for p in TRANSIENT_PATH_PATTERNS
    ):
        return "transient_auth"
    if any(p.search(host) for p in TRANSIENT_HOST_PATTERNS):
        return "transient_auth"
    if any(p.search(parsed.path or "") for p in TRANSIENT_PATH_PATTERNS):
        return "transient_auth"
    return None


def canonical_url_for_bypass(url: str) -> str:
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{host}{port}{path}{query}"


def build_cache_key(
    url: str,
    spaces: list[dict[str, str]],
    criteria: dict[str, str],
) -> tuple[str, bool]:
    parsed = urlparse(url)
    host = normalize_host(parsed.hostname or "")
    multi = is_multi_topic_host(host)
    sig_src = "|".join(f"{s['name']}={criteria.get(s['name'], '')}" for s in spaces)
    sig_hash = hashlib.sha256(sig_src.encode("utf-8")).hexdigest()[:12]

    if not multi:
        return f"host:{host}:{sig_hash}", False

    path = (parsed.path or "/").rstrip("/") or "/"
    query_part = ""
    if host in ("youtube.com", "m.youtube.com"):
        vid = parse_qs(parsed.query).get("v", [""])[0]
        if vid:
            query_part = f"?v={vid}"
    elif host in ("google.com", "bing.com", "duckduckgo.com"):
        q = parse_qs(parsed.query).get("q", [""])[0]
        if q:
            query_part = f"?q={q[:120]}"

    page_hash = hashlib.sha256(f"{host}{path}{query_part}".encode("utf-8")).hexdigest()[:16]
    return f"page:{host}:{page_hash}:{sig_hash}", True


class TTLCache:
    """Thread-safe bounded LRU + TTL cache."""

    def __init__(self, max_entries: int = 2048) -> None:
        self._max_entries = max_entries
        self._entries: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                return None
            expires_at, value = item
            if now >= expires_at:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return dict(value)

    def set(self, key: str, value: dict[str, Any], ttl_seconds: float) -> None:
        expires_at = time.monotonic() + ttl_seconds
        with self._lock:
            self._entries[key] = (expires_at, dict(value))
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> int:
        with self._lock:
            count = len(self._entries)
            self._entries.clear()
            return count

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class BypassRegistry:
    """Short-lived table preventing router-initiated opens from re-triggering routing."""

    def __init__(self, ttl_seconds: float = 6.0) -> None:
        self._ttl = ttl_seconds
        self._entries: dict[tuple[str | None, str], float] = {}
        self._lock = threading.Lock()

    def add(self, profile_id: str | None, url: str, *, ttl_seconds: float | None = None) -> None:
        canon = canonical_url_for_bypass(url)
        ttl = self._ttl if ttl_seconds is None else ttl_seconds
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            self._entries[(profile_id, canon)] = now + ttl
            # Also register host+path without query in case a redirect/trim alters query.
            parsed = urlparse(canon)
            no_query = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
            if no_query != canon:
                self._entries[(profile_id, no_query)] = now + ttl

    def check(self, profile_id: str | None, url: str) -> bool:
        canon = canonical_url_for_bypass(url)
        parsed = urlparse(canon)
        no_query = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            for key in (
                (profile_id, canon),
                (None, canon),
                (profile_id, no_query),
                (None, no_query),
            ):
                exp = self._entries.get(key)
                if exp is not None and exp > now:
                    return True
            return False

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, exp in self._entries.items() if exp <= now]
        for k in expired:
            del self._entries[k]


class ArdiaCliError(RuntimeError):
    """Raised when an invocation of the official Ardia CLI fails."""


class ArdiaCliClient:
    """Drives Ardia's control socket exclusively through the Apple-signed ``ardia`` CLI."""

    def __init__(self, ardia_bin: Path | str = DEFAULT_ARDIA_BIN, timeout: float = 8.0) -> None:
        self.ardia_bin = Path(ardia_bin).expanduser()
        self.timeout = timeout

    def is_installed(self) -> bool:
        return self.ardia_bin.is_file() and os.access(self.ardia_bin, os.X_OK)

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        if not self.is_installed():
            raise ArdiaCliError(f"Ardia CLI not installed at {self.ardia_bin}")
        cmd = [str(self.ardia_bin), "call", method, "--json"]
        stdin_text: str | None = None
        if params is not None:
            cmd.extend(["--params", "-"])
            stdin_text = json.dumps(params)
        proc = subprocess.run(
            cmd,
            input=stdin_text,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=self.timeout,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise ArdiaCliError(f"ardia call {method} failed (rc={proc.returncode}): {err}")
        out = proc.stdout.strip()
        if not out:
            return None
        return json.loads(out)

    def apply(self, ops: list[dict[str, Any]]) -> Any:
        return self.call("apply", {"ops": ops})


def install_managed_hooks(
    hooks_path: Path,
    *,
    hook_client_bin: str = DEFAULT_HOOK_CLIENT_BIN,
    enable: bool = True,
) -> bool:
    """Idempotently install/update the managed decide hooks in ``hooks.json``.

    Preserves any user-defined hooks outside ``MANAGED_HOOK_NAMES`` and writes
    atomically only when the file content changes. Returns True if modified.
    """
    existing_hooks: list[dict[str, Any]] = []
    if hooks_path.exists():
        try:
            doc = json.loads(hooks_path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("hooks"), list):
                existing_hooks = [
                    h
                    for h in doc["hooks"]
                    if isinstance(h, dict) and h.get("name") not in MANAGED_HOOK_NAMES
                ]
        except (OSError, json.JSONDecodeError) as exc:
            LOG.warning("Existing %s could not be parsed (%s); preserving backup", hooks_path, exc)
            backup = hooks_path.with_suffix(".json.bak")
            try:
                backup.write_bytes(hooks_path.read_bytes())
            except OSError:
                pass

    managed: list[dict[str, Any]] = []
    if enable:
        managed = [
            {
                "name": "homelab-jev-tab-router",
                "on": "tab.opening",
                "run": [hook_client_bin],
                "fullUrls": True,
            },
            {
                "name": "homelab-jev-link-router",
                "on": "link.opening",
                "run": [hook_client_bin],
                "fullUrls": True,
            },
        ]

    desired = {"hooks": managed + existing_hooks}
    rendered = json.dumps(desired, indent=2) + "\n"

    if hooks_path.exists():
        try:
            if hooks_path.read_text(encoding="utf-8") == rendered:
                return False
        except OSError:
            pass

    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".hooks.", suffix=".tmp", dir=str(hooks_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(rendered)
        os.replace(tmp_name, hooks_path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return True


def _load_space_map(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v}
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _save_space_map(path: Path, mapping: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".space-map.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(mapping, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def reconcile_spaces(
    client: ArdiaCliClient,
    specs: tuple[SpaceSpec, ...] | list[SpaceSpec],
    *,
    space_map_path: Path,
) -> dict[str, Any]:
    """Idempotently reconcile declarative Spaces against Ardia's profiles.

    - Each declared Space becomes an isolated Ardia profile (no ``shareDataWith``)
      so cookies and sessions stay strictly isolated per Space.
    - On a fresh Ardia install (single profile ``id == "default"`` named
      ``"Personal"``), adopts ``id == "default"`` for the declared default Space
      (renaming it to ``"Default"``) and creates ``School`` and ``Personal`` as
      separate isolated profiles.
    - Never deletes extra user-created profiles; places declared Spaces first in
      declared order followed by any extra profiles in their existing order.
    """
    if not specs:
        return {"profiles": [], "mapping": {}, "mutations": []}

    current: list[dict[str, Any]] = client.call("profiles.list") or []
    by_id: dict[str, dict[str, Any]] = {p["id"]: p for p in current if isinstance(p, dict) and p.get("id")}
    saved_map = _load_space_map(space_map_path)
    mutations: list[str] = []

    claimed_ids: set[str] = set()
    resolved: dict[str, str] = {}

    # Pass 1: honor persisted key -> profile_id mappings if those profiles still exist.
    for spec in specs:
        mapped_id = saved_map.get(spec.key)
        if mapped_id and mapped_id in by_id and mapped_id not in claimed_ids:
            resolved[spec.key] = mapped_id
            claimed_ids.add(mapped_id)

    # Pass 2: adopt Ardia's built-in "default" profile for the declared default Space
    # when bootstrapping (before name-matching so a factory-named "Personal" default
    # profile becomes "Default" instead of stealing the isolated "Personal" slot).
    for spec in specs:
        if spec.key in resolved or not spec.default:
            continue
        exact = next(
            (
                p["id"]
                for p in current
                if p["id"] not in claimed_ids and p.get("name", "").strip().lower() == spec.name.lower()
            ),
            None,
        )
        if exact is not None:
            resolved[spec.key] = exact
            claimed_ids.add(exact)
            continue
        if "default" in by_id and "default" not in claimed_ids:
            resolved[spec.key] = "default"
            claimed_ids.add("default")

    # Pass 3: match remaining declared Spaces by case-insensitive name.
    for spec in specs:
        if spec.key in resolved:
            continue
        exact = next(
            (
                p["id"]
                for p in current
                if p["id"] not in claimed_ids and p.get("name", "").strip().lower() == spec.name.lower()
            ),
            None,
        )
        if exact is not None:
            resolved[spec.key] = exact
            claimed_ids.add(exact)

    # Pass 4: create missing Spaces as isolated profiles (no shareDataWith) and
    # converge name/icon/color on existing ones.
    for spec in specs:
        pid = resolved.get(spec.key)
        if pid is None:
            create_params: dict[str, Any] = {"name": spec.name}
            if spec.color:
                create_params["color"] = spec.color
            if spec.icon:
                create_params["icon"] = spec.icon
            created = client.call("profiles.create", create_params)
            pid = created["id"]
            resolved[spec.key] = pid
            claimed_ids.add(pid)
            by_id[pid] = created
            current.append(created)
            mutations.append(f"create:{spec.name}({pid})")
            continue

        prof = by_id[pid]
        update_params: dict[str, Any] = {}
        if prof.get("name") != spec.name:
            update_params["name"] = spec.name
        if spec.icon is not None and prof.get("icon") != spec.icon:
            update_params["icon"] = spec.icon
        if update_params:
            update_params["profile"] = pid
            updated = client.call("profiles.update", update_params)
            if isinstance(updated, dict):
                by_id[pid] = updated
            mutations.append(f"update:{spec.name}({pid})")

        if spec.color and by_id[pid].get("color") != spec.color:
            updated = client.call("profiles.setLook", {"profile": pid, "color": spec.color})
            if isinstance(updated, dict):
                by_id[pid] = updated
            mutations.append(f"color:{spec.name}->{spec.color}")

    # Pass 5: ensure declared sidebar order, preserving any extra profiles at the end.
    current_order = [p["id"] for p in current]
    declared_order = [resolved[spec.key] for spec in specs]
    extras = [pid for pid in current_order if pid not in declared_order]
    desired_order = declared_order + extras
    if current_order != desired_order:
        reordered = client.call("profiles.reorder", {"profiles": desired_order})
        if isinstance(reordered, list):
            current = reordered
            by_id = {p["id"]: p for p in current if isinstance(p, dict) and p.get("id")}
        mutations.append("reorder")

    # Pass 6: ensure the declared default Space is set as Ardia's default profile.
    default_spec = next((s for s in specs if s.default), None)
    if default_spec is not None:
        default_pid = resolved[default_spec.key]
        if not by_id.get(default_pid, {}).get("default"):
            client.call("profiles.setDefault", {"profile": default_pid})
            mutations.append(f"default:{default_spec.name}({default_pid})")

    _save_space_map(space_map_path, resolved)
    final_profiles = client.call("profiles.list") if mutations else current
    return {
        "profiles": final_profiles or current,
        "mapping": resolved,
        "mutations": mutations,
    }


class JevHttpClient:
    """Persistent HTTP/2 client for ``https://zen-router.internal.therealrishabh.com``."""

    def __init__(self, endpoint: str, timeout_seconds: float = 2.5) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.timeout_seconds = timeout_seconds
        if httpx is None:  # pragma: no cover
            raise RuntimeError("httpx is required to query the Jev space router")
        self._client = httpx.Client(
            http2=True,
            timeout=httpx.Timeout(timeout_seconds, connect=1.0),
            limits=httpx.Limits(max_keepalive_connections=6, max_connections=12),
            headers={"Content-Type": "application/json"},
        )

    def close(self) -> None:
        self._client.close()

    def route(self, payload: dict[str, Any]) -> dict[str, Any]:
        resp = self._client.post(f"{self.endpoint}/route", json=payload)
        resp.raise_for_status()
        return resp.json()


class SpaceRouterEngine:
    """Core pre-load routing state machine for ``tab.opening`` and ``link.opening``."""

    def __init__(
        self,
        config: HomelabArdiaConfig,
        ardia: ArdiaCliClient,
        jev_client: Any,
        *,
        state_dir: Path = DEFAULT_STATE_DIR,
    ) -> None:
        self.config = config
        self.ardia = ardia
        self.jev = jev_client
        self.state_dir = state_dir
        self.space_map_path = state_dir / "space-map.json"
        self.cache = TTLCache()
        self.bypass = BypassRegistry(ttl_seconds=config.router.bypass_ttl_seconds)

        self._profiles_lock = threading.Lock()
        self._profiles: list[dict[str, Any]] = []
        self._space_mapping: dict[str, str] = {}
        self._last_reconcile_ok: float = 0.0
        self._last_reconcile_error: str | None = None

        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=8,
            thread_name_prefix="ardia-jev",
        )
        self._stats_lock = threading.Lock()
        self._stats: dict[str, int] = {
            "requests": 0,
            "cache_hits": 0,
            "sync_jev_hits": 0,
            "deferred_routes": 0,
            "bypasses": 0,
            "non_routable": 0,
            "errors": 0,
        }

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
        if hasattr(self.jev, "close"):
            try:
                self.jev.close()
            except Exception:
                pass

    def _inc(self, key: str) -> None:
        with self._stats_lock:
            self._stats[key] = self._stats.get(key, 0) + 1

    def reconcile_now(self) -> dict[str, Any]:
        try:
            result = reconcile_spaces(
                self.ardia,
                self.config.spaces,
                space_map_path=self.space_map_path,
            )
            with self._profiles_lock:
                self._profiles = list(result["profiles"])
                self._space_mapping = dict(result["mapping"])
                self._last_reconcile_ok = time.time()
                self._last_reconcile_error = None
            if result["mutations"]:
                LOG.info("Reconciled Ardia spaces: %s", ", ".join(result["mutations"]))
            return result
        except Exception as exc:
            with self._profiles_lock:
                self._last_reconcile_error = str(exc)
            raise

    def refresh_profiles(self) -> list[dict[str, Any]]:
        profiles = self.ardia.call("profiles.list") or []
        with self._profiles_lock:
            self._profiles = list(profiles)
        return list(profiles)

    def get_profiles(self) -> list[dict[str, Any]]:
        with self._profiles_lock:
            return list(self._profiles)

    def _criteria_map(self) -> dict[str, str]:
        return {s.name: s.criteria for s in self.config.spaces if s.criteria}

    def _default_profile_id(self, profiles: list[dict[str, Any]]) -> str | None:
        for p in profiles:
            if p.get("default"):
                return str(p["id"])
        return str(profiles[0]["id"]) if profiles else None

    def _spaces_payload(self, profiles: list[dict[str, Any]]) -> list[dict[str, str]]:
        return [
            {"uuid": str(p["id"]), "name": str(p["name"])}
            for p in profiles
            if p.get("id") and p.get("name")
        ]

    def _query_jev(
        self,
        *,
        url: str,
        current_profile_id: str | None,
        profiles: list[dict[str, Any]],
        cache_key: str,
        is_page_key: bool,
    ) -> dict[str, Any]:
        spaces = self._spaces_payload(profiles)
        payload: dict[str, Any] = {
            "url": url,
            "title": "",
            "currentSpaceId": current_profile_id or "",
            "spaces": spaces,
            "customCriteria": self._criteria_map(),
        }
        result = self.jev.route(payload)
        if isinstance(result, dict):
            target_id = result.get("targetSpaceId")
            target_name = result.get("targetSpaceName")
            # Cache confident decisions (both move and already-in-space hits).
            if target_id and result.get("reason") in ("routed", "already_in_space"):
                ttl = (
                    self.config.router.page_cache_ttl_seconds
                    if is_page_key
                    else self.config.router.host_cache_ttl_seconds
                )
                self.cache.set(
                    cache_key,
                    {
                        "targetSpaceId": str(target_id),
                        "targetSpaceName": str(target_name or ""),
                        "shouldMove": float(result.get("shouldMove", 1.0)),
                        "confidence": float(result.get("confidence", 1.0)),
                    },
                    ttl_seconds=ttl,
                )
        return result

    def _resolve_target_from_decision(
        self,
        decision: dict[str, Any] | None,
        profiles: list[dict[str, Any]],
    ) -> str | None:
        if not isinstance(decision, dict):
            return None
        valid_ids = {str(p["id"]) for p in profiles}
        by_name = {str(p["name"]).lower(): str(p["id"]) for p in profiles}
        target_id = decision.get("targetSpaceId")
        if isinstance(target_id, str) and target_id in valid_ids:
            return target_id
        target_name = decision.get("targetSpaceName")
        if isinstance(target_name, str) and target_name.lower() in by_name:
            return by_name[target_name.lower()]
        return None

    def _open_in_space(
        self,
        *,
        url: str,
        target_profile_id: str,
        window_id: str | None,
        source_tab_id: str | None = None,
        source_via: str | None = None,
        focus_window: bool = False,
    ) -> None:
        """Open URL directly in ``target_profile_id`` and switch the window to it."""
        self.bypass.add(target_profile_id, url)

        chosen_window = window_id
        if not chosen_window:
            try:
                windows = self.ardia.call("windows") or []
                normal = [w for w in windows if isinstance(w, dict) and w.get("kind") == "normal"]
                focused = next((w for w in normal if w.get("focused")), None)
                if focused:
                    chosen_window = str(focused["id"])
                elif normal:
                    chosen_window = str(normal[0]["id"])
            except Exception as exc:
                LOG.warning("Failed to inspect Ardia windows: %s", exc)

        # Before opening, check whether source_tab_id is a blank tab we should clean up.
        should_close_source = False
        if source_tab_id and source_via == "typed":
            try:
                tab_info = self.ardia.call("tabs.get", {"tab": source_tab_id})
                tab_url = str((tab_info or {}).get("url") or "").strip().lower()
                if tab_url in BLANK_TAB_URLS:
                    should_close_source = True
            except Exception:
                should_close_source = False

        if not chosen_window:
            self.ardia.call("windows.create", {"profile": target_profile_id, "url": url})
            return

        open_op: dict[str, Any] = {
            "op": "open",
            "urls": [url],
            "profile": target_profile_id,
            "window": chosen_window,
            "activate": True,
        }
        ops: list[dict[str, Any]] = [open_op]
        if should_close_source and source_tab_id:
            ops.append({"op": "tab.close", "tabs": [source_tab_id]})

        self.ardia.apply(ops)
        try:
            self.ardia.call(
                "windows.switchProfile",
                {"window": chosen_window, "profile": target_profile_id},
            )
        except Exception as exc:
            LOG.warning("windows.switchProfile failed: %s", exc)
        if focus_window:
            try:
                self.ardia.call("windows.focus", {"window": chosen_window})
            except Exception:
                pass

    def _resume_in_current_space(
        self,
        *,
        url: str,
        current_profile_id: str | None,
        window_id: str | None,
        tab_id: str | None,
        via: str | None,
    ) -> None:
        """Fail-open / stay continuation after a deferred cold Jev lookup."""
        self.bypass.add(current_profile_id, url)
        if via == "typed" and tab_id:
            try:
                self.ardia.call("tabs.navigate", {"tab": tab_id, "url": url})
                return
            except Exception as exc:
                LOG.debug("tabs.navigate fallback to open (%s)", exc)

        fallback_profile = current_profile_id or self._default_profile_id(self.get_profiles())
        if not fallback_profile:
            return
        self._open_in_space(
            url=url,
            target_profile_id=fallback_profile,
            window_id=window_id,
            source_tab_id=None,
            source_via=None,
            focus_window=False,
        )

    def _finish_deferred_link(
        self,
        future: concurrent.futures.Future[dict[str, Any]],
        *,
        url: str,
        profiles: list[dict[str, Any]],
    ) -> None:
        target_id: str | None = None
        try:
            decision = future.result(timeout=self.config.router.async_timeout_seconds)
            if isinstance(decision, dict) and (
                decision.get("action") == "move" or decision.get("reason") == "already_in_space"
            ):
                target_id = self._resolve_target_from_decision(decision, profiles)
        except Exception as exc:
            self._inc("errors")
            LOG.warning("Deferred link Jev lookup failed for %s: %s", url, exc)

        if not target_id:
            target_id = self._default_profile_id(profiles)
        if not target_id:
            return
        try:
            self._open_in_space(
                url=url,
                target_profile_id=target_id,
                window_id=None,
                focus_window=True,
            )
        except Exception as exc:
            self._inc("errors")
            LOG.warning("Deferred link open failed for %s: %s", url, exc)

    def _finish_deferred_tab(
        self,
        future: concurrent.futures.Future[dict[str, Any]],
        *,
        url: str,
        current_profile_id: str | None,
        window_id: str | None,
        tab_id: str | None,
        via: str | None,
        profiles: list[dict[str, Any]],
    ) -> None:
        target_id: str | None = None
        should_move = False
        try:
            decision = future.result(timeout=self.config.router.async_timeout_seconds)
            if isinstance(decision, dict) and decision.get("action") == "move":
                target_id = self._resolve_target_from_decision(decision, profiles)
                should_move = bool(target_id and target_id != current_profile_id)
        except Exception as exc:
            self._inc("errors")
            LOG.warning("Deferred tab Jev lookup failed for %s: %s", url, exc)

        try:
            if should_move and target_id:
                self._open_in_space(
                    url=url,
                    target_profile_id=target_id,
                    window_id=window_id,
                    source_tab_id=tab_id,
                    source_via=via,
                    focus_window=False,
                )
            else:
                self._resume_in_current_space(
                    url=url,
                    current_profile_id=current_profile_id,
                    window_id=window_id,
                    tab_id=tab_id,
                    via=via,
                )
        except Exception as exc:
            self._inc("errors")
            LOG.warning("Deferred tab continuation failed for %s: %s", url, exc)

    def handle_decide(self, req: dict[str, Any]) -> dict[str, Any] | None:
        """Process an Ardia decide hook request (``tab.opening`` or ``link.opening``)."""
        started = time.monotonic()
        self._inc("requests")

        if not self.config.router.enable:
            return None

        event = req.get("event")
        data = req.get("data")
        if not isinstance(data, dict):
            return None

        url = str(data.get("url") or "").strip()
        if event == "tab.opening" and data.get("via") == "external":
            # Let link.opening handle external links before any tab exists.
            return None

        if classify_non_routable(url) is not None:
            self._inc("non_routable")
            return None

        current_profile = data.get("profile")
        current_profile_id = str(current_profile) if isinstance(current_profile, str) and current_profile else None
        window_id = str(data["windowId"]) if isinstance(data.get("windowId"), str) and data.get("windowId") else None
        tab_id = str(data["tabId"]) if isinstance(data.get("tabId"), str) and data.get("tabId") else None
        via = str(data["via"]) if isinstance(data.get("via"), str) else None

        if self.bypass.check(current_profile_id, url):
            self._inc("bypasses")
            return None

        profiles = self.get_profiles()
        if len(profiles) < 2:
            return None

        spaces = self._spaces_payload(profiles)
        criteria = self._criteria_map()
        cache_key, is_page_key = build_cache_key(url, spaces, criteria)

        # 1. Local cache hit (<1 ms)
        cached = self.cache.get(cache_key)
        if cached is not None:
            self._inc("cache_hits")
            target_id = self._resolve_target_from_decision(cached, profiles)
            return self._apply_sync_verdict(
                event=str(event),
                url=url,
                target_id=target_id,
                current_profile_id=current_profile_id,
                window_id=window_id,
                tab_id=tab_id,
                via=via,
            )

        # 2. Cold miss -> query Jev asynchronously and race against sync_deadline_ms
        future = self._executor.submit(
            self._query_jev,
            url=url,
            current_profile_id=current_profile_id,
            profiles=profiles,
            cache_key=cache_key,
            is_page_key=is_page_key,
        )

        # Respect Ardia's advertised deadline if tighter than configured sync_deadline_ms.
        raw_deadline = req.get("deadline")
        budget_ms = self.config.router.sync_deadline_ms
        if isinstance(raw_deadline, (int, float)) and raw_deadline > 60:
            budget_ms = min(budget_ms, int(raw_deadline) - 65)
        elapsed_ms = (time.monotonic() - started) * 1000.0
        remaining_s = max(0.015, (budget_ms - elapsed_ms) / 1000.0)

        try:
            decision = future.result(timeout=remaining_s)
            self._inc("sync_jev_hits")
            target_id = None
            if isinstance(decision, dict) and (
                decision.get("action") == "move"
                or (event == "link.opening" and decision.get("reason") == "already_in_space")
            ):
                target_id = self._resolve_target_from_decision(decision, profiles)
            return self._apply_sync_verdict(
                event=str(event),
                url=url,
                target_id=target_id,
                current_profile_id=current_profile_id,
                window_id=window_id,
                tab_id=tab_id,
                via=via,
            )
        except concurrent.futures.TimeoutError:
            # Cold Jev is still in flight at ~185 ms! Cancel/drop BEFORE Ardia's
            # 250 ms deadline so ZERO wrong-space requests or cookies fire, then
            # open in the chosen Space once Jev replies.
            self._inc("deferred_routes")
            if event == "link.opening":
                self._executor.submit(
                    self._finish_deferred_link,
                    future,
                    url=url,
                    profiles=profiles,
                )
                return {"drop": True}
            if event == "tab.opening":
                self._executor.submit(
                    self._finish_deferred_tab,
                    future,
                    url=url,
                    current_profile_id=current_profile_id,
                    window_id=window_id,
                    tab_id=tab_id,
                    via=via,
                    profiles=profiles,
                )
                return {"cancel": True}
            return None
        except Exception as exc:
            self._inc("errors")
            LOG.warning("Sync Jev lookup error for %s: %s", url, exc)
            return None

    def _apply_sync_verdict(
        self,
        *,
        event: str,
        url: str,
        target_id: str | None,
        current_profile_id: str | None,
        window_id: str | None,
        tab_id: str | None,
        via: str | None,
    ) -> dict[str, Any] | None:
        if event == "link.opening":
            if target_id:
                return {"profile": target_id, "open": "tab"}
            return None

        if event == "tab.opening":
            if not target_id or target_id == current_profile_id:
                return None
            # Pre-load cancel in source Space, open directly in target Space!
            self._executor.submit(
                self._open_in_space,
                url=url,
                target_profile_id=target_id,
                window_id=window_id,
                source_tab_id=tab_id,
                source_via=via,
                focus_window=False,
            )
            return {"cancel": True}

        return None

    def handle_control(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = req.get("control")
        if cmd == "status":
            with self._profiles_lock:
                profiles = list(self._profiles)
                last_ok = self._last_reconcile_ok
                last_err = self._last_reconcile_error
            with self._stats_lock:
                stats = dict(self._stats)
            return {
                "ok": True,
                "enabled": self.config.router.enable,
                "endpoint": self.config.router.endpoint,
                "ardiaCliInstalled": self.ardia.is_installed(),
                "declaredSpaces": [s.name for s in self.config.spaces],
                "profiles": [
                    {"id": p.get("id"), "name": p.get("name"), "default": bool(p.get("default"))}
                    for p in profiles
                ],
                "cacheEntries": len(self.cache),
                "lastReconcileAt": last_ok,
                "lastReconcileError": last_err,
                "stats": stats,
            }
        if cmd == "sync":
            try:
                res = self.reconcile_now()
                return {
                    "ok": True,
                    "mutations": res["mutations"],
                    "profiles": [
                        {"id": p.get("id"), "name": p.get("name"), "default": bool(p.get("default"))}
                        for p in res["profiles"]
                    ],
                }
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        if cmd == "clear-cache":
            cleared = self.cache.clear()
            return {"ok": True, "cleared": cleared}
        if cmd == "bypass":
            raw_urls = req.get("urls")
            if isinstance(raw_urls, str):
                raw_urls = [raw_urls]
            if not isinstance(raw_urls, list):
                return {"ok": False, "error": "urls must be a list of strings"}
            raw_ttl = req.get("ttlSeconds")
            ttl_val = max(1.0, min(60.0, float(raw_ttl))) if isinstance(raw_ttl, (int, float)) else None
            profile = req.get("profile")
            profile_id = str(profile) if isinstance(profile, str) and profile else None
            added = 0
            for item in raw_urls:
                if isinstance(item, str) and item.strip():
                    self.bypass.add(profile_id, item.strip(), ttl_seconds=ttl_val)
                    added += 1
            return {"ok": True, "added": added}
        if cmd == "route":
            url = str(req.get("url") or "").strip()
            profiles = self.get_profiles()
            if not profiles:
                try:
                    profiles = self.refresh_profiles()
                except Exception:
                    profiles = [
                        {"id": s.key, "name": s.name, "default": s.default}
                        for s in self.config.spaces
                    ]
            skip = classify_non_routable(url)
            if skip is not None:
                return {"ok": True, "action": "stay", "reason": skip}
            spaces = self._spaces_payload(profiles)
            criteria = self._criteria_map()
            cache_key, is_page_key = build_cache_key(url, spaces, criteria)
            try:
                res = self._query_jev(
                    url=url,
                    current_profile_id=req.get("currentProfile"),
                    profiles=profiles,
                    cache_key=cache_key,
                    is_page_key=is_page_key,
                )
                return {"ok": True, "result": res}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": f"unknown control command: {cmd}"}


class UnixSocketRouterServer:
    """Multi-threaded Unix domain socket server for ``ardia-hook-client`` and CLI control."""

    def __init__(self, socket_path: Path, engine: SpaceRouterEngine) -> None:
        self.socket_path = socket_path
        self.engine = engine
        self._stop = threading.Event()
        self._sock: socket.socket | None = None

    def start(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.socket_path.parent, 0o700)
        except OSError:
            pass
        if self.socket_path.exists() or self.socket_path.is_symlink():
            self.socket_path.unlink()

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            sock.bind(str(self.socket_path))
        finally:
            os.umask(old_umask)
        sock.listen(64)
        sock.settimeout(0.5)
        self._sock = sock
        LOG.info("Listening on %s", self.socket_path)

    def serve_forever(self) -> None:
        if self._sock is None:
            self.start()
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_conn, args=(conn,), daemon=True)
            t.start()

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass

    def _handle_conn(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(3.0)
            chunks: list[bytes] = []
            total = 0
            while total < 65536:
                data = conn.recv(4096)
                if not data:
                    break
                chunks.append(data)
                total += len(data)
                if b"\n" in data:
                    break
            raw = b"".join(chunks).strip()
            if not raw:
                conn.sendall(b"null\n")
                return
            req = json.loads(raw.decode("utf-8"))
            if isinstance(req, dict) and "control" in req:
                reply: Any = self.engine.handle_control(req)
            elif isinstance(req, dict):
                reply = self.engine.handle_decide(req)
            else:
                reply = None
            conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))
        except Exception as exc:
            LOG.warning("Socket request error: %s", exc)
            try:
                conn.sendall(b"null\n")
            except OSError:
                pass
        finally:
            try:
                conn.close()
            except OSError:
                pass


def send_control_request(socket_path: Path, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(socket_path))
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        sock.shutdown(socket.SHUT_WR)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
        return json.loads(b"".join(chunks).decode("utf-8"))
    finally:
        sock.close()


def _reconcile_loop(engine: SpaceRouterEngine, stop_event: threading.Event) -> None:
    """Keep Spaces reconciled on startup and periodically refreshed."""
    reconciled_once = False
    while not stop_event.is_set():
        try:
            if not reconciled_once:
                engine.reconcile_now()
                reconciled_once = True
            else:
                engine.refresh_profiles()
        except Exception as exc:
            LOG.debug("Space reconcile/refresh pending: %s", exc)
        interval = 60.0 if reconciled_once else 15.0
        stop_event.wait(interval)


def cmd_serve(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    hooks_changed = install_managed_hooks(
        args.hooks_file,
        hook_client_bin=config.router.hook_client_bin,
        enable=config.router.enable,
    )
    if hooks_changed:
        LOG.info("Updated managed Ardia hooks in %s", args.hooks_file)

    ardia = ArdiaCliClient(args.ardia_bin)
    jev = JevHttpClient(config.router.endpoint, timeout_seconds=config.router.async_timeout_seconds)
    engine = SpaceRouterEngine(config, ardia, jev, state_dir=args.state_dir)
    server = UnixSocketRouterServer(args.socket, engine)
    stop_event = threading.Event()

    def _on_signal(signum: int, _frame: Any) -> None:
        LOG.info("Received signal %d; shutting down", signum)
        stop_event.set()
        server.stop()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    bg = threading.Thread(target=_reconcile_loop, args=(engine, stop_event), daemon=True)
    bg.start()

    try:
        server.start()
        server.serve_forever()
    finally:
        stop_event.set()
        server.stop()
        engine.close()
    return 0


def cmd_install_hooks(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    changed = install_managed_hooks(
        args.hooks_file,
        hook_client_bin=config.router.hook_client_bin,
        enable=config.router.enable,
    )
    print(f"hooks.json {'updated' if changed else 'up to date'}: {args.hooks_file}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    if args.socket.exists():
        try:
            res = send_control_request(args.socket, {"control": "sync"}, timeout=15.0)
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
        except OSError:
            pass
    config = load_config(args.config)
    ardia = ArdiaCliClient(args.ardia_bin)
    res = reconcile_spaces(ardia, config.spaces, space_map_path=args.state_dir / "space-map.json")
    print(json.dumps({"ok": True, "mutations": res["mutations"], "profiles": res["profiles"]}, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    if not args.socket.exists():
        print(f"ardia-space-router daemon is not running (missing {args.socket})", file=sys.stderr)
        return 1
    try:
        res = send_control_request(args.socket, {"control": "status"})
    except OSError as exc:
        print(f"ardia-space-router daemon unreachable: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        spaces = ", ".join(p["name"] for p in res.get("profiles", [])) or "(not reconciled yet)"
        stats = res.get("stats", {})
        print(
            f"OK | spaces=[{spaces}] | cache={res.get('cacheEntries', 0)} "
            f"| req={stats.get('requests', 0)} hit={stats.get('cache_hits', 0)} "
            f"jev={stats.get('sync_jev_hits', 0)} deferred={stats.get('deferred_routes', 0)}"
        )
        if res.get("lastReconcileError"):
            print(f"last reconcile note: {res['lastReconcileError']}", file=sys.stderr)
    return 0


def cmd_route(args: argparse.Namespace) -> int:
    if args.socket.exists():
        try:
            res = send_control_request(
                args.socket,
                {"control": "route", "url": args.url, "currentProfile": args.current_profile},
                timeout=8.0,
            )
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
        except OSError:
            pass
    config = load_config(args.config)
    jev = JevHttpClient(config.router.endpoint, timeout_seconds=config.router.async_timeout_seconds)
    try:
        payload = {
            "url": args.url,
            "title": "",
            "currentSpaceId": args.current_profile or "",
            "spaces": [{"uuid": s.key, "name": s.name} for s in config.spaces],
            "customCriteria": {s.name: s.criteria for s in config.spaces if s.criteria},
        }
        print(json.dumps(jev.route(payload), indent=2))
    finally:
        jev.close()
    return 0


def cmd_clear_cache(args: argparse.Namespace) -> int:
    res = send_control_request(args.socket, {"control": "clear-cache"})
    print(json.dumps(res))
    return 0 if res.get("ok") else 1


def cmd_bypass(args: argparse.Namespace) -> int:
    res = send_control_request(
        args.socket,
        {"control": "bypass", "urls": args.urls, "ttlSeconds": args.ttl},
    )
    print(json.dumps(res))
    return 0 if res.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ardia-space-router", description="Ardia declarative spaces + Jev router")
    p.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ.get("ARDIA_ROUTER_CONFIG", str(DEFAULT_CONFIG_PATH))),
    )
    p.add_argument(
        "--socket",
        type=Path,
        default=Path(os.environ.get("ARDIA_ROUTER_SOCK", str(DEFAULT_SOCKET_PATH))),
    )
    p.add_argument(
        "--state-dir",
        type=Path,
        default=Path(os.environ.get("ARDIA_ROUTER_STATE_DIR", str(DEFAULT_STATE_DIR))),
    )
    p.add_argument(
        "--hooks-file",
        type=Path,
        default=Path(os.environ.get("ARDIA_HOOKS_FILE", str(DEFAULT_HOOKS_PATH))),
    )
    p.add_argument(
        "--ardia-bin",
        type=Path,
        default=Path(os.environ.get("ARDIA_BIN", str(DEFAULT_ARDIA_BIN))),
    )
    p.add_argument("--verbose", action="store_true")

    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="Run the Unix-socket router daemon")
    sub.add_parser("install-hooks", help="Install/update managed hooks in ~/.config/ardia/hooks.json")
    sub.add_parser("sync", help="Reconcile declarative Spaces with Ardia now")

    st = sub.add_parser("status", help="Show daemon and space reconciliation status")
    st.add_argument("--json", action="store_true")

    rt = sub.add_parser("route", help="Test Jev routing for a URL")
    rt.add_argument("url")
    rt.add_argument("--current-profile", default=None)

    sub.add_parser("clear-cache", help="Clear the local routing TTL cache")

    bp = sub.add_parser("bypass", help="Temporarily bypass auto-space routing for URL(s)")
    bp.add_argument("urls", nargs="+")
    bp.add_argument("--ttl", type=float, default=10.0)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    handlers = {
        "serve": cmd_serve,
        "install-hooks": cmd_install_hooks,
        "sync": cmd_sync,
        "status": cmd_status,
        "route": cmd_route,
        "clear-cache": cmd_clear_cache,
        "bypass": cmd_bypass,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
