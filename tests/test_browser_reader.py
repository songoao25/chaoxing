# -*- coding: utf-8 -*-
"""ego-browser 通道的离线测试（不启动浏览器）."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api import browser_reader


class _Done:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class BrowserReaderTestCase(unittest.TestCase):
    def test_available_follows_which(self):
        with mock.patch("shutil.which", return_value="/usr/local/bin/ego-browser"):
            self.assertTrue(browser_reader.available())
        with mock.patch("shutil.which", return_value=None):
            self.assertFalse(browser_reader.available())

    def test_read_document_without_ego_returns_false(self):
        with mock.patch.object(browser_reader, "available", return_value=False):
            self.assertFalse(browser_reader.read_document("https://x", 60, "/tmp/cookies.txt"))

    def test_read_document_requires_cookie_file(self):
        with mock.patch.object(browser_reader, "available", return_value=True):
            self.assertFalse(browser_reader.read_document("https://x", 60, "/tmp/no-such-cookies"))

    def test_read_document_builds_script_and_succeeds(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as handle:
            handle.write("_uid=1; fid=1336")
            path = handle.name
        try:
            captured = {}

            def _run(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["script"] = kwargs["input"].decode("utf-8")
                return _Done()

            with mock.patch.object(browser_reader, "available", return_value=True), \
                 mock.patch("subprocess.run", side_effect=_run):
                ok = browser_reader.read_document("https://task/doc", 30, path)
            self.assertTrue(ok)
            self.assertEqual(captured["cmd"][0], "ego-browser")
            self.assertIn("https://task/doc", captured["script"])
            self.assertIn("< 30 * 1000", captured["script"])
            self.assertIn(path, captured["script"])
        finally:
            os.unlink(path)

    def test_read_document_nonzero_exit_is_false(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as handle:
            handle.write("_uid=1")
            path = handle.name
        try:
            with mock.patch.object(browser_reader, "available", return_value=True), \
                 mock.patch("subprocess.run", return_value=_Done(1, b"", b"boom")):
                self.assertFalse(browser_reader.read_document("https://task/doc", 5, path))
        finally:
            os.unlink(path)

    def test_timeout_is_false(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as handle:
            handle.write("_uid=1")
            path = handle.name
        try:
            import subprocess
            with mock.patch.object(browser_reader, "available", return_value=True), \
                 mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("ego", 1)):
                self.assertFalse(browser_reader.read_document("https://task/doc", 5, path))
        finally:
            os.unlink(path)

    def test_open_page_requires_url(self):
        self.assertFalse(browser_reader.open_page("", "/tmp/x.txt"))
        self.assertFalse(browser_reader.submit_form("", "/tmp/x.txt"))


if __name__ == "__main__":
    unittest.main()
