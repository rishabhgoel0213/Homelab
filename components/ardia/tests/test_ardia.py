#!/usr/bin/env python3
"""Unit and integration tests for Homelab's Ardia component."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ardia_remote = _load_module(
    "ardia_remote",
    Path(os.environ.get("ARDIA_REMOTE_SCRIPT", str(REPO_ROOT / "bin" / "ardia-remote.py"))),
)
daemon = _load_module(
    "ardia_daemon",
    Path(os.environ.get("ARDIA_DAEMON_SCRIPT", str(REPO_ROOT / "router" / "daemon.py"))),
)


class FakeArdiaCli:
    """In-memory mock of Ardia's control socket via ``ardia call``."""

    def __init__(
        self,
        profiles: list[dict[str, Any]] | None = None,
        windows: list[dict[str, Any]] | None = None,
        tabs: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.profiles: list[dict[str, Any]] = list(profiles or [])
        self.windows: list[dict[str, Any]] = list(
            windows
            or [
                {
                    "id": "w-1",
                    "kind": "normal",
                    "focused": True,
                    "profile": "default",
                    "profileName": "Default",
                    "tabs": [],
                }
            ]
        )
        self.tabs: dict[str, dict[str, Any]] = dict(tabs or {})
        self.calls: list[tuple[str, dict[str, Any] | None]] = []
        self._next_id = 1
        self._lock = threading.Lock()
        self.action_event = threading.Event()

    def is_installed(self) -> bool:
        return True

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        with self._lock:
            self.calls.append((method, params))
            if method == "profiles.list":
                return [dict(p) for p in self.profiles]
            if method == "profiles.create":
                assert params is not None
                pid = f"p-{self._next_id}"
                self._next_id += 1
                row = {
                    "id": pid,
                    "name": params["name"],
                    "color": params.get("color", "blue"),
                    "icon": params.get("icon"),
                    "default": False,
                    "sharesDataWith": [],
                }
                self.profiles.append(row)
                return dict(row)
            if method == "profiles.update":
                assert params is not None
                pid = params["profile"]
                for p in self.profiles:
                    if p["id"] == pid:
                        if "name" in params:
                            p["name"] = params["name"]
                        if "icon" in params:
                            p["icon"] = params["icon"]
                        return dict(p)
                raise RuntimeError(f"unknown profile {pid}")
            if method == "profiles.setLook":
                assert params is not None
                pid = params["profile"]
                for p in self.profiles:
                    if p["id"] == pid:
                        if "color" in params:
                            p["color"] = params["color"]
                        return dict(p)
                raise RuntimeError(f"unknown profile {pid}")
            if method == "profiles.reorder":
                assert params is not None
                order = params["profiles"]
                by_id = {p["id"]: p for p in self.profiles}
                self.profiles = [by_id[pid] for pid in order]
                return [dict(p) for p in self.profiles]
            if method == "profiles.setDefault":
                assert params is not None
                pid = params["profile"]
                for p in self.profiles:
                    p["default"] = p["id"] == pid
                return next(dict(p) for p in self.profiles if p["id"] == pid)
            if method == "windows":
                return [dict(w) for w in self.windows]
            if method == "tabs.get":
                assert params is not None
                return dict(self.tabs.get(params["tab"], {"id": params["tab"], "url": ""}))
            if method in ("windows.switchProfile", "windows.focus", "tabs.navigate", "windows.create"):
                self.action_event.set()
                return {"ok": True}
            if method == "apply":
                self.action_event.set()
                return {"ok": True, "applied": len((params or {}).get("ops", []))}
            raise RuntimeError(f"unexpected method {method}")

    def apply(self, ops: list[dict[str, Any]]) -> Any:
        return self.call("apply", {"ops": ops})


class FakeJevClient:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.requests: list[dict[str, Any]] = []

    def route(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(payload)
        return self.handler(payload)


def _sample_config(sync_deadline_ms: int = 120) -> Any:
    return daemon.HomelabArdiaConfig(
        spaces=(
            daemon.SpaceSpec(key="default", name="Default", color="blue", default=True, criteria="General"),
            daemon.SpaceSpec(key="school", name="School", color="purple", default=False, criteria="UMD School"),
            daemon.SpaceSpec(key="personal", name="Personal", color="green", default=False, criteria="Personal"),
        ),
        router=daemon.RouterSettings(
            enable=True,
            endpoint="https://zen-router.internal.therealrishabh.com",
            sync_deadline_ms=sync_deadline_ms,
            async_timeout_seconds=1.5,
            host_cache_ttl_seconds=3600,
            page_cache_ttl_seconds=600,
            bypass_ttl_seconds=6.0,
        ),
    )


class TestArdiaRemote(unittest.TestCase):
    def test_ssh_base_cmd_multiplexed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "ssh"
            cmd = ardia_remote.build_ssh_base_cmd(host="u@mac.ts.net", cache_dir=cache)
            self.assertEqual(cmd[0], "ssh")
            self.assertIn("ControlMaster=auto", cmd)
            self.assertIn("BatchMode=yes", cmd)
            self.assertEqual(cmd[-1], "u@mac.ts.net")
            self.assertTrue(cache.is_dir())

    def test_remote_shell_quoting(self) -> None:
        sh = ardia_remote.build_remote_ardia_shell(["tabs", "open", "https://example.com/?a=1&b=2"])
        self.assertIn('"$HOME"/.local/bin/ardia', sh)
        self.assertIn("'https://example.com/?a=1&b=2'", sh)
        self.assertNotIn("ardia-hook-client", sh)

    def test_extract_browse_bypass_urls_and_shell_injection(self) -> None:
        self.assertEqual(
            ardia_remote.extract_browse_bypass_urls(["browse", "open", "https://news.ycombinator.com/newest"]),
            ["https://news.ycombinator.com/newest"],
        )
        self.assertEqual(
            ardia_remote.extract_browse_bypass_urls(
                ["browse", "--session", "s1", "read", "--links", "10", "example.org/docs"]
            ),
            ["https://example.org/docs", "http://example.org/docs"],
        )
        self.assertEqual(
            ardia_remote.extract_browse_bypass_urls(["browse", "tab", "new", "https://arxiv.org/abs/1234"]),
            ["https://arxiv.org/abs/1234"],
        )
        self.assertEqual(ardia_remote.extract_browse_bypass_urls(["browse", "snapshot", "-i"]), [])
        self.assertEqual(ardia_remote.extract_browse_bypass_urls(["tabs", "open", "https://example.com"]), [])

        sh = ardia_remote.build_remote_ardia_shell(["browse", "open", "https://cold.example.org/page"])
        self.assertIn("/run/current-system/sw/bin/ardia-hook-client", sh)
        self.assertIn('"control":"bypass"', sh)
        self.assertIn('"https://cold.example.org/page"', sh)
        self.assertIn('exec "$HOME"/.local/bin/ardia browse open', sh)

    def test_plan_file_transfers_screenshot_pdf_snapshot_upload(self) -> None:
        rewritten, downs, ups, cleanups = ardia_remote.plan_file_transfers(
            ["browse", "screenshot", "/tmp/local-shot.png"],
            token="abcd",
        )
        self.assertEqual(rewritten, ["browse", "screenshot", "/tmp/ardia-remote-abcd.png"])
        self.assertEqual(downs, [("/tmp/ardia-remote-abcd.png", Path("/tmp/local-shot.png"))])
        self.assertEqual(ups, [])
        self.assertEqual(cleanups, ["/tmp/ardia-remote-abcd.png"])

        rewritten, downs, _, _ = ardia_remote.plan_file_transfers(
            ["browse", "snapshot", "--with-screenshot=/tmp/snap.png"],
            token="ef01",
        )
        self.assertEqual(rewritten, ["browse", "snapshot", "--with-screenshot=/tmp/ardia-remote-ef01.png"])
        self.assertEqual(downs, [("/tmp/ardia-remote-ef01.png", Path("/tmp/snap.png"))])

        rewritten, downs, _, _ = ardia_remote.plan_file_transfers(
            ["browse", "pdf", "-o", "/tmp/page.pdf"],
            token="2345",
        )
        self.assertEqual(rewritten, ["browse", "pdf", "-o", "/tmp/ardia-remote-2345.pdf"])
        self.assertEqual(downs, [("/tmp/ardia-remote-2345.pdf", Path("/tmp/page.pdf"))])

        with tempfile.TemporaryDirectory() as tmp:
            upfile = Path(tmp) / "resume.pdf"
            upfile.write_bytes(b"%PDF-1.4")
            rewritten, downs, ups, cleanups = ardia_remote.plan_file_transfers(
                ["browse", "upload", "@e5", str(upfile)],
                token="6789",
            )
            self.assertEqual(rewritten, ["browse", "upload", "@e5", "/tmp/ardia-upload-6789/0-resume.pdf"])
            self.assertEqual(downs, [])
            self.assertEqual(ups, [(upfile, "/tmp/ardia-upload-6789/0-resume.pdf")])
            self.assertEqual(cleanups, ["/tmp/ardia-upload-6789"])

        rewritten, downs, ups, cleanups = ardia_remote.plan_file_transfers(["tabs", "--json"])
        self.assertEqual(rewritten, ["tabs", "--json"])
        self.assertEqual((downs, ups, cleanups), ([], [], []))


class TestManagedHooksAndSpaces(unittest.TestCase):
    def test_install_managed_hooks_preserves_user_hooks_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hooks_path = Path(tmp) / "hooks.json"
            hooks_path.write_text(
                json.dumps({"hooks": [{"name": "my-custom", "on": "tab.opened", "run": ["/bin/true"]}]}),
                encoding="utf-8",
            )
            changed = daemon.install_managed_hooks(
                hooks_path,
                hook_client_bin="/run/current-system/sw/bin/ardia-hook-client",
                enable=True,
            )
            self.assertTrue(changed)
            doc = json.loads(hooks_path.read_text(encoding="utf-8"))
            names = [h["name"] for h in doc["hooks"]]
            self.assertEqual(
                names,
                ["homelab-jev-tab-router", "homelab-jev-link-router", "my-custom"],
            )
            self.assertEqual(doc["hooks"][0]["run"], ["/run/current-system/sw/bin/ardia-hook-client"])
            self.assertTrue(doc["hooks"][0]["fullUrls"])
            self.assertTrue(doc["hooks"][1]["fullUrls"])

            # Second call is a no-op.
            self.assertFalse(
                daemon.install_managed_hooks(
                    hooks_path,
                    hook_client_bin="/run/current-system/sw/bin/ardia-hook-client",
                    enable=True,
                )
            )

    def test_reconcile_spaces_from_fresh_install_is_isolated_and_idempotent(self) -> None:
        cfg = _sample_config()
        # Fresh Ardia install has a single profile id="default" named "Personal".
        fake = FakeArdiaCli(
            profiles=[
                {
                    "id": "default",
                    "name": "Personal",
                    "color": "blue",
                    "icon": None,
                    "default": True,
                    "sharesDataWith": [],
                }
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            smap = Path(tmp) / "space-map.json"
            res = daemon.reconcile_spaces(fake, cfg.spaces, space_map_path=smap)
            self.assertEqual([p["name"] for p in res["profiles"]], ["Default", "School", "Personal"])
            self.assertEqual(res["mapping"]["default"], "default")
            self.assertTrue(res["profiles"][0]["default"])

            # Verify no created profile passed shareDataWith (strict cookie isolation).
            create_calls = [params for method, params in fake.calls if method == "profiles.create"]
            self.assertEqual(len(create_calls), 2)
            for params in create_calls:
                assert params is not None
                self.assertNotIn("shareDataWith", params)

            # Second reconciliation makes zero mutations.
            res2 = daemon.reconcile_spaces(fake, cfg.spaces, space_map_path=smap)
            self.assertEqual(res2["mutations"], [])
            self.assertEqual([p["name"] for p in res2["profiles"]], ["Default", "School", "Personal"])

    def test_reconcile_preserves_extra_user_profiles(self) -> None:
        cfg = _sample_config()
        fake = FakeArdiaCli(
            profiles=[
                {"id": "p-extra", "name": "Sandbox", "color": "orange", "icon": None, "default": False},
                {"id": "default", "name": "Default", "color": "blue", "icon": None, "default": True},
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            smap = Path(tmp) / "space-map.json"
            res = daemon.reconcile_spaces(fake, cfg.spaces, space_map_path=smap)
            self.assertEqual(
                [p["name"] for p in res["profiles"]],
                ["Default", "School", "Personal", "Sandbox"],
            )


class TestPreLoadRouting(unittest.TestCase):
    def _make_engine(
        self,
        jev_handler: Any,
        *,
        sync_deadline_ms: int = 120,
        tabs: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[Any, FakeArdiaCli, FakeJevClient, tempfile.TemporaryDirectory[str]]:
        tmp = tempfile.TemporaryDirectory()
        cfg = _sample_config(sync_deadline_ms=sync_deadline_ms)
        fake_ardia = FakeArdiaCli(
            profiles=[
                {"id": "default", "name": "Default", "color": "blue", "default": True},
                {"id": "p-school", "name": "School", "color": "purple", "default": False},
                {"id": "p-personal", "name": "Personal", "color": "green", "default": False},
            ],
            tabs=tabs,
        )
        fake_jev = FakeJevClient(jev_handler)
        engine = daemon.SpaceRouterEngine(cfg, fake_ardia, fake_jev, state_dir=Path(tmp.name))
        engine.refresh_profiles()
        return engine, fake_ardia, fake_jev, tmp

    def test_non_routable_and_external_skip(self) -> None:
        engine, _, jev, tmp = self._make_engine(lambda _: {"action": "move", "targetSpaceId": "p-school"})
        try:
            self.assertIsNone(
                engine.handle_decide(
                    {
                        "event": "tab.opening",
                        "data": {"url": "https://elms.umd.edu", "via": "external", "profile": "default"},
                    }
                )
            )
            self.assertIsNone(
                engine.handle_decide(
                    {
                        "event": "tab.opening",
                        "data": {"url": "https://api-123.duosecurity.com/frame/web", "via": "typed", "profile": "default"},
                    }
                )
            )
            self.assertIsNone(
                engine.handle_decide(
                    {
                        "event": "tab.opening",
                        "data": {"url": "ardia://settings", "via": "typed", "profile": "default"},
                    }
                )
            )
            self.assertEqual(len(jev.requests), 0)
        finally:
            engine.close()
            tmp.cleanup()

    def test_fast_link_opening_and_local_cache(self) -> None:
        def jev_fn(_: dict[str, Any]) -> dict[str, Any]:
            return {
                "action": "move",
                "reason": "routed",
                "targetSpaceId": "p-school",
                "targetSpaceName": "School",
                "confidence": 0.96,
                "shouldMove": 0.98,
            }

        engine, _, jev, tmp = self._make_engine(jev_fn)
        try:
            req = {
                "event": "link.opening",
                "deadline": 250,
                "data": {"url": "https://elms.umd.edu/courses/123", "source": {"appName": "Mail"}},
            }
            verdict1 = engine.handle_decide(req)
            self.assertEqual(verdict1, {"profile": "p-school", "open": "tab"})
            self.assertEqual(len(jev.requests), 1)

            # Second request hits local cache with 0 additional Jev calls.
            verdict2 = engine.handle_decide(req)
            self.assertEqual(verdict2, {"profile": "p-school", "open": "tab"})
            self.assertEqual(len(jev.requests), 1)
        finally:
            engine.close()
            tmp.cleanup()

    def test_fast_tab_opening_cancels_and_opens_in_target_closing_blank_source(self) -> None:
        def jev_fn(_: dict[str, Any]) -> dict[str, Any]:
            return {
                "action": "move",
                "reason": "routed",
                "targetSpaceId": "p-school",
                "targetSpaceName": "School",
                "confidence": 0.95,
                "shouldMove": 0.97,
            }

        engine, ardia, _, tmp = self._make_engine(
            jev_fn,
            tabs={"t-blank": {"id": "t-blank", "url": "ardia://newtab"}},
        )
        try:
            verdict = engine.handle_decide(
                {
                    "event": "tab.opening",
                    "deadline": 250,
                    "data": {
                        "url": "https://gradescope.com/courses",
                        "via": "typed",
                        "windowId": "w-1",
                        "tabId": "t-blank",
                        "profile": "default",
                    },
                }
            )
            self.assertEqual(verdict, {"cancel": True})
            self.assertTrue(ardia.action_event.wait(timeout=1.0))
            time.sleep(0.05)

            apply_calls = [params for m, params in ardia.calls if m == "apply"]
            self.assertEqual(len(apply_calls), 1)
            ops = apply_calls[0]["ops"]
            self.assertEqual(ops[0]["op"], "open")
            self.assertEqual(ops[0]["profile"], "p-school")
            self.assertEqual(ops[0]["urls"], ["https://gradescope.com/courses"])
            self.assertEqual(ops[1], {"op": "tab.close", "tabs": ["t-blank"]})

            switch_calls = [params for m, params in ardia.calls if m == "windows.switchProfile"]
            self.assertEqual(switch_calls, [{"window": "w-1", "profile": "p-school"}])

            # Router-initiated open triggers tab.opening again; bypass lets it pass immediately!
            bypass_verdict = engine.handle_decide(
                {
                    "event": "tab.opening",
                    "deadline": 250,
                    "data": {
                        "url": "https://gradescope.com/courses",
                        "via": "newTab",
                        "windowId": "w-1",
                        "tabId": "t-new",
                        "profile": "p-school",
                    },
                }
            )
            self.assertIsNone(bypass_verdict)
        finally:
            engine.close()
            tmp.cleanup()

    def test_non_blank_source_tab_is_not_closed(self) -> None:
        engine, ardia, _, tmp = self._make_engine(
            lambda _: {
                "action": "move",
                "reason": "routed",
                "targetSpaceId": "p-school",
                "targetSpaceName": "School",
            },
            tabs={"t-active": {"id": "t-active", "url": "https://news.ycombinator.com"}},
        )
        try:
            verdict = engine.handle_decide(
                {
                    "event": "tab.opening",
                    "deadline": 250,
                    "data": {
                        "url": "https://piazza.com/class/xyz",
                        "via": "typed",
                        "windowId": "w-1",
                        "tabId": "t-active",
                        "profile": "default",
                    },
                }
            )
            self.assertEqual(verdict, {"cancel": True})
            self.assertTrue(ardia.action_event.wait(timeout=1.0))
            time.sleep(0.05)

            apply_calls = [params for m, params in ardia.calls if m == "apply"]
            self.assertEqual(len(apply_calls[0]["ops"]), 1)  # Only open, no tab.close!
        finally:
            engine.close()
            tmp.cleanup()

    def test_cold_slow_jev_cancels_before_deadline_then_opens_in_target_space(self) -> None:
        def slow_jev(_: dict[str, Any]) -> dict[str, Any]:
            time.sleep(0.25)
            return {
                "action": "move",
                "reason": "routed",
                "targetSpaceId": "p-personal",
                "targetSpaceName": "Personal",
                "confidence": 0.92,
                "shouldMove": 0.94,
            }

        engine, ardia, _, tmp = self._make_engine(
            slow_jev,
            sync_deadline_ms=80,
            tabs={"t-1": {"id": "t-1", "url": ""}},
        )
        try:
            t0 = time.monotonic()
            verdict = engine.handle_decide(
                {
                    "event": "tab.opening",
                    "deadline": 250,
                    "data": {
                        "url": "https://netflix.com/browse",
                        "via": "typed",
                        "windowId": "w-1",
                        "tabId": "t-1",
                        "profile": "default",
                    },
                }
            )
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            self.assertEqual(verdict, {"cancel": True})
            self.assertLess(elapsed_ms, 180.0)

            # Wait for deferred Jev completion -> opens directly in p-personal!
            self.assertTrue(ardia.action_event.wait(timeout=1.0))
            time.sleep(0.05)
            apply_calls = [params for m, params in ardia.calls if m == "apply"]
            self.assertEqual(apply_calls[0]["ops"][0]["profile"], "p-personal")
        finally:
            engine.close()
            tmp.cleanup()

    def test_cold_slow_jev_stay_resumes_in_current_tab(self) -> None:
        def slow_stay(_: dict[str, Any]) -> dict[str, Any]:
            time.sleep(0.22)
            return {
                "action": "stay",
                "reason": "already_in_space",
                "targetSpaceId": "default",
                "targetSpaceName": "Default",
                "confidence": 0.9,
                "shouldMove": 0.95,
            }

        engine, ardia, _, tmp = self._make_engine(slow_stay, sync_deadline_ms=70)
        try:
            verdict = engine.handle_decide(
                {
                    "event": "tab.opening",
                    "deadline": 250,
                    "data": {
                        "url": "https://nixos.org",
                        "via": "typed",
                        "windowId": "w-1",
                        "tabId": "t-5",
                        "profile": "default",
                    },
                }
            )
            self.assertEqual(verdict, {"cancel": True})
            self.assertTrue(ardia.action_event.wait(timeout=1.0))
            nav_calls = [params for m, params in ardia.calls if m == "tabs.navigate"]
            self.assertEqual(nav_calls, [{"tab": "t-5", "url": "https://nixos.org"}])
        finally:
            engine.close()
            tmp.cleanup()

    def test_cold_slow_jev_link_drops_then_opens_in_target_space(self) -> None:
        def slow_link(_: dict[str, Any]) -> dict[str, Any]:
            time.sleep(0.22)
            return {
                "action": "move",
                "reason": "routed",
                "targetSpaceId": "p-school",
                "targetSpaceName": "School",
                "confidence": 0.95,
                "shouldMove": 0.96,
            }

        engine, ardia, _, tmp = self._make_engine(slow_link, sync_deadline_ms=70)
        try:
            verdict = engine.handle_decide(
                {
                    "event": "link.opening",
                    "deadline": 250,
                    "data": {"url": "https://testudo.umd.edu", "source": {"appName": "Slack"}},
                }
            )
            self.assertEqual(verdict, {"drop": True})
            self.assertTrue(ardia.action_event.wait(timeout=1.0))
            time.sleep(0.05)
            apply_calls = [params for m, params in ardia.calls if m == "apply"]
            self.assertEqual(apply_calls[0]["ops"][0]["profile"], "p-school")
            focus_calls = [params for m, params in ardia.calls if m == "windows.focus"]
            self.assertEqual(focus_calls, [{"window": "w-1"}])
        finally:
            engine.close()
            tmp.cleanup()


class TestHookClientIntegration(unittest.TestCase):
    def test_compiled_c_hook_client_unix_socket_roundtrip_and_fail_open(self) -> None:
        hook_bin = os.environ.get("ARDIA_HOOK_CLIENT_BIN")
        if not hook_bin or not Path(hook_bin).is_file():
            self.skipTest("ARDIA_HOOK_CLIENT_BIN not provided")

        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "router.sock"

            # 1. Missing socket -> fail-open "null" with exit code 0.
            env = dict(os.environ, ARDIA_ROUTER_SOCK=str(sock_path))
            proc = subprocess.run(
                [hook_bin],
                input=json.dumps({"event": "link.opening", "data": {"url": "https://elms.umd.edu"}}),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                timeout=3,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout.strip(), "null")

            # 2. Live UnixSocketRouterServer -> returns routed profile in <50ms.
            cfg = _sample_config()
            fake_ardia = FakeArdiaCli(
                profiles=[
                    {"id": "default", "name": "Default", "color": "blue", "default": True},
                    {"id": "p-school", "name": "School", "color": "purple", "default": False},
                ]
            )
            fake_jev = FakeJevClient(
                lambda _: {
                    "action": "move",
                    "reason": "routed",
                    "targetSpaceId": "p-school",
                    "targetSpaceName": "School",
                }
            )
            engine = daemon.SpaceRouterEngine(cfg, fake_ardia, fake_jev, state_dir=Path(tmp))
            engine.refresh_profiles()
            server = daemon.UnixSocketRouterServer(sock_path, engine)
            server.start()
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                t0 = time.monotonic()
                proc2 = subprocess.run(
                    [hook_bin],
                    input=json.dumps(
                        {
                            "decide": "d1",
                            "event": "link.opening",
                            "deadline": 250,
                            "data": {"url": "https://elms.umd.edu/courses"},
                        }
                    ),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    timeout=3,
                )
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                self.assertEqual(proc2.returncode, 0)
                self.assertEqual(json.loads(proc2.stdout), {"profile": "p-school", "open": "tab"})
                self.assertLess(elapsed_ms, 150.0)

                # 3. Control bypass via C hook client prevents cold browse URLs from detaching.
                jev_calls_before = len(fake_jev.requests)
                bp_proc = subprocess.run(
                    [hook_bin],
                    input=json.dumps(
                        {
                            "control": "bypass",
                            "urls": ["https://cold-agent-browse.example.org/item?ref=1"],
                            "ttlSeconds": 10.0,
                        }
                    ),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    timeout=3,
                )
                self.assertEqual(bp_proc.returncode, 0)
                self.assertEqual(json.loads(bp_proc.stdout), {"ok": True, "added": 1})

                proc3 = subprocess.run(
                    [hook_bin],
                    input=json.dumps(
                        {
                            "decide": "d2",
                            "event": "tab.opening",
                            "deadline": 250,
                            "data": {"url": "https://cold-agent-browse.example.org/item?ref=1", "profile": "default"},
                        }
                    ),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    timeout=3,
                )
                self.assertEqual(proc3.returncode, 0)
                self.assertEqual(proc3.stdout.strip(), "null")
                self.assertEqual(len(fake_jev.requests), jev_calls_before)
            finally:
                server.stop()
                engine.close()

    def test_control_bypass_skips_jev_for_cold_url(self) -> None:
        cfg = _sample_config()
        fake_ardia = FakeArdiaCli(
            profiles=[
                {"id": "default", "name": "Default", "color": "blue", "default": True},
                {"id": "p-school", "name": "School", "color": "purple", "default": False},
            ]
        )
        fake_jev = FakeJevClient(
            lambda _: {
                "action": "move",
                "reason": "routed",
                "targetSpaceId": "p-school",
                "targetSpaceName": "School",
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            engine = daemon.SpaceRouterEngine(cfg, fake_ardia, fake_jev, state_dir=Path(tmp))
            try:
                engine.refresh_profiles()
                res = engine.handle_control(
                    {"control": "bypass", "urls": ["https://cold.example.org/docs"], "ttlSeconds": 10.0}
                )
                self.assertEqual(res, {"ok": True, "added": 1})
                decision = engine.handle_decide(
                    {
                        "decide": "d-bp",
                        "event": "tab.opening",
                        "deadline": 250,
                        "data": {"url": "https://cold.example.org/docs", "profile": "default"},
                    }
                )
                self.assertIsNone(decision)
                self.assertEqual(fake_jev.requests, [])
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
