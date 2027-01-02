import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

spec = importlib.util.spec_from_file_location(
    "agent", Path(__file__).parent / "bin/agent.py"
)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


class AgentTests(unittest.TestCase):
    def test_strict_actions(self):
        for action in (
            {"tap": [-1, 2]},
            {"tap": [720, 0]},
            {"tap": [True, 3]},
            {"key": "home"},
            {"search": "unrelated"},
            {"search": "--help"},
            {"tap": [20, 30], "done": True},
            {"shell": "ls"},
            {"done": 1},
        ):
            with self.assertRaises(agent.Stop):
                agent.command(action, "search for jazz --help")
        self.assertEqual(
            agent.command({"search": "jazz"}, "search for jazz"),
            ["text", "jazz", "--submit"],
        )

    def test_ocr_boundary(self):
        words = ["Library", "private@example.org", "330981", "password", "Jazz"]
        raw = "\n".join("5\t1\t1\t1\t1\t1\t0\t0\t20\t30\t99\t" + w for w in words)
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(agent, "run", return_value=raw),
        ):
            frame = Path(d) / "frame.jpg"
            frame.write_bytes(b"private")
            self.assertEqual(
                agent.observe(MagicMock(), frame, "find jazz"),
                [["library", 10, 15], ["jazz", 10, 15]],
            )
            self.assertFalse(frame.exists())

    def test_cerebras(self):
        client = MagicMock()
        response = client.open.return_value.__enter__.return_value
        response.read.return_value = json.dumps(
            dict(
                usage=dict(prompt_tokens=23, completion_tokens=8),
                choices=[dict(message=dict(content='{"tap":[100,40]}'))],
            )
        )
        stats = dict(input_tokens=0, output_tokens=0)
        with (
            patch.object(agent, "key", return_value="test-credential"),
            patch.object(agent.urllib.request, "build_opener", return_value=client),
        ):
            self.assertEqual(
                agent.decide("qwen", {}, stats, 10, None), {"tap": [100, 40]}
            )
        req = client.open.call_args.args[0]
        self.assertEqual(json.loads(req.data)["model"], "qwen-3.8-27b")
        self.assertNotIn(b"test-credential", req.data)
        self.assertEqual(stats, dict(input_tokens=23, output_tokens=8))

    def test_shortcut_not_destination(self):
        self.assertFalse(agent.verify("charts", [["charts", 400, 825]]))
        self.assertTrue(agent.verify("charts", [["charts", 30, 118]]))
        self.assertFalse(agent.verify("library", [["library", 600, 1250]]))
