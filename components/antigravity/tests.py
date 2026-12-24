"""Validate the T3 CLI wrapper, settings merge, release pins and Mac release checks."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, root / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


client = load("client", "mac-client.py")
for bad in (
    {},
    {"schema": 1, "target": "darwin-arm64", "storePath": "/tmp/agy", "version": "1.0.0"},
    {"schema": 1, "target": "darwin-arm64", "storePath": "/nix/store/" + "a" * 32 + "-antigravity-cli-darwin-1.0.0", "version": "2.0.0"},
):
    try:
        client.validate_release(bad)
    except RuntimeError:
        pass
    else:
        raise AssertionError("accepted untrusted release")
good = "/nix/store/" + "a" * 32 + "-antigravity-cli-darwin-1.5.14"
assert str(client.validate_release({"schema": 1, "target": "darwin-arm64", "storePath": good, "version": "1.5.14"})) == good

update = load("update", "update.py")
linux = {"version": "1.5.14", "url": "https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.14-123/linux-x64/cli_linux_x64.tar.gz", "sha512": "0f" * 64}
assert update.cli_release("linux", linux)[2].startswith("sha512-")
for field, value in (("version", '1.5.14";'), ("url", "https://example.com/cli_linux_x64.tar.gz"), ("sha512", "0f")):
    try:
        update.cli_release("linux", {**linux, field: value})
    except AssertionError:
        pass
    else:
        raise AssertionError(f"accepted malformed manifest {field}")
rendered = update.render({"linux": update.cli_release("linux", linux), "mac": ("1.5.14", "https://mac", "sha512-m")})
assert 'version = "1.5.14";' in rendered.splitlines()[1] and "acpVersion" not in rendered

with tempfile.TemporaryDirectory() as temporary:
    settings = Path(temporary) / "settings.json"
    settings.write_text(json.dumps({"idleCompaction": True, "providerInstances": {
        "claudeAgent": {"driver": "claudeAgent", "config": {"binaryPath": "/bin/claude"}},
        "antigravity": {"driver": "antigravity", "enabled": False, "config": {"authMethod": "gemini-api-key", "binaryPath": "/old/bin/agy-acp-server"}},
    }}))
    subprocess.run(["python3", str(root / "t3-settings.py"), str(settings), "/nix/store/acp/bin/agy"], check=True)
    merged = json.loads(settings.read_text())
    assert merged["idleCompaction"] is True
    assert merged["providerInstances"]["claudeAgent"]["config"] == {"binaryPath": "/bin/claude"}
    assert merged["providerInstances"]["antigravity"] == {"driver": "antigravity", "enabled": False, "config": {
        "authMethod": "gemini-api-key", "binaryPath": "/nix/store/acp/bin/agy"}}
    settings.write_text("{}")
    subprocess.run(["python3", str(root / "t3-settings.py"), str(settings), "/nix/store/acp/bin/agy"], check=True)
    assert json.loads(settings.read_text())["providerInstances"]["antigravity"] == {
        "driver": "antigravity", "enabled": True, "config": {"binaryPath": "/nix/store/acp/bin/agy"}}

    wrapper = load("acp_wrapper", "acp-wrapper.py")
    inst = Path(temporary) / "AGENTS.md"
    inst.write_text("# Policy\n\n## User Memory\n- Prefers concise answers\n", encoding="utf-8")

    # Appends after existing systemPrompt.append on session/new and session/resume
    req = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "session/new",
        "params": {"cwd": "/tmp", "_meta": {"antigravity": {"systemPrompt": {"append": "<pr/>"}}}},
    }).encode() + b"\n"
    out = json.loads(wrapper.transform_line(req, inst))
    appended = out["params"]["_meta"]["antigravity"]["systemPrompt"]["append"]
    assert appended.startswith("<pr/>\n\n# Policy")
    assert "Prefers concise answers" in appended

    # Creates _meta.antigravity.systemPrompt when absent on session/load
    load_req = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/load", "params": {"sessionId": "abc"}}).encode() + b"\n"
    out_load = json.loads(wrapper.transform_line(load_req, inst))
    assert "Prefers concise answers" in out_load["params"]["_meta"]["antigravity"]["systemPrompt"]["append"]

    # Non-session messages pass through untouched byte-for-byte
    prompt_req = b'{"jsonrpc":"2.0","id":3,"method":"session/prompt","params":{"text":"hi"}}\n'
    assert wrapper.transform_line(prompt_req, inst) == prompt_req

    # Missing instructions file fails open verbatim
    assert wrapper.transform_line(req, Path(temporary) / "missing.md") == req

    # Exercise T3's actual argv with a stand-in CLI. Probes must not wait for ACP input.
    cli = Path(temporary) / "agy"
    cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "print(json.dumps(sys.argv[1:]), flush=True)\n"
        "if '--login' in sys.argv:\n"
        "    assert sys.stdin.readline().strip() == 'example'\n"
        "elif sys.argv[1:2] == ['acp'] and '--help' not in sys.argv:\n"
        "    sys.stdout.buffer.write(sys.stdin.buffer.read())\n"
    )
    cli.chmod(0o700)
    command = [sys.executable, str(root / "acp-wrapper.py"), str(cli)]
    for args in (["--version"], ["acp", "--help"]):
        with subprocess.Popen(command + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as probe:
            assert probe.wait(timeout=5) == 0
            assert json.loads(probe.stdout.read()) == args
    args = ["acp", "--gemini-dir", temporary, "--app-data-dir", "antigravity-acp"]
    # T3 waits for login to exit before closing stdin.
    with subprocess.Popen(command + args + ["--login"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as login:
        login.stdin.write(b"example\n")
        login.stdin.flush()
        try:
            assert login.wait(timeout=5) == 0
            assert json.loads(login.stdout.read()) == args + ["--login"]
        finally:
            login.stdin.close()
    output = subprocess.check_output(
        command + args, input=req + prompt_req, timeout=5,
        env={**os.environ, "HOMELAB_ANTIGRAVITY_INSTRUCTIONS": str(inst)},
    )
    argv, opened, prompt = output.splitlines(keepends=True)
    assert json.loads(argv) == args and json.loads(opened) == out and prompt == prompt_req
