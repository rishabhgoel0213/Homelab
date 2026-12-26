import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import doc


class DocumentTests(unittest.TestCase):
    def test_recursive_search_and_cache(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / "notes"
            directory.mkdir()
            pdf = directory / "lecture.PDF"
            pdf.write_bytes(b"version 1")
            cache = Path(root) / ".cache"
            with patch.object(doc.subprocess, "run") as run:
                run.return_value.stdout = b"\fExam\nTwo\f"
                with patch.dict(os.environ, XDG_CACHE_HOME=str(Path(root) / ".private")), patch(
                    "sys.argv", ["doc", "search", root, "--any", "absent", "exam two", "--fields", "page"]
                ), patch("builtins.print") as output:
                    self.assertEqual(doc.main(), 0)
                    output.assert_called_once_with('[{"page": 2}]')
                doc.extract(pdf, cache)
                doc.extract(pdf, cache)
                self.assertEqual(run.call_count, 2)
                pdf.write_bytes(b"version 2")
                doc.extract(pdf, cache)
                self.assertEqual(run.call_count, 3)


if __name__ == "__main__":
    unittest.main()
