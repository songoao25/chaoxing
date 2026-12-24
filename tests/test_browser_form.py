# -*- coding: utf-8 -*-
"""Chrome 管道提交的离线测试（不启动浏览器）."""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api import browser_form


class FindChromeTestCase(unittest.TestCase):
    def test_invalid_env_override_falls_back(self):
        """CHROME_PATH 指向不存在的文件时，继续按候选列表找，不能直接判没有."""
        with mock.patch.dict(os.environ, {"CHROME_PATH": "/tmp/definitely-no-chrome"}), \
             mock.patch.object(browser_form, "CHROME_CANDIDATES", ()):
            self.assertIsNone(browser_form.find_chrome())

    def test_no_chrome_returns_none(self):
        with mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch.object(browser_form, "CHROME_CANDIDATES", ()):
            os.environ.pop("CHROME_PATH", None)
            self.assertIsNone(browser_form.find_chrome())

    def test_submit_without_chrome_fails_closed(self):
        with mock.patch.object(browser_form, "find_chrome", return_value=None):
            self.assertFalse(browser_form.submit_in_browser("https://example.com", {}))


class PipeTestCase(unittest.TestCase):
    """\\0 分隔的 JSON 往返：id 对得上才返回，error 要抛，读不到就超时."""

    def _make(self):
        cmd_r, cmd_w = os.pipe()
        resp_r, resp_w = os.pipe()
        self.addCleanup(os.close, cmd_w)
        self.addCleanup(os.close, resp_r)
        pipe = browser_form._Pipe(object(), cmd_w, resp_r)
        return pipe, cmd_r, resp_w

    def test_send_frames_json_with_nul(self):
        pipe, cmd_r, resp_w = self._make()
        try:
            self.assertEqual(pipe.send("Browser.getVersion"), 1)
            raw = os.read(cmd_r, 65536)
            self.assertTrue(raw.endswith(b"\0"))
            message = json.loads(raw.split(b"\0")[0])
            self.assertEqual(message["method"], "Browser.getVersion")
            self.assertEqual(message["id"], 1)
        finally:
            os.close(cmd_r)
            os.close(resp_w)

    def test_call_returns_matching_result(self):
        pipe, cmd_r, resp_w = self._make()
        try:
            with mock.patch.object(pipe, "send", return_value=3):
                os.write(resp_w, json.dumps({"id": 3, "result": {"ok": True}}).encode() + b"\0")
                self.assertEqual(pipe.call("Browser.getVersion", timeout=5), {"ok": True})
        finally:
            os.close(cmd_r)
            os.close(resp_w)

    def test_error_response_raises(self):
        pipe, cmd_r, resp_w = self._make()
        try:
            with mock.patch.object(pipe, "send", return_value=4):
                os.write(resp_w, json.dumps({"id": 4, "error": {"message": "boom"}}).encode() + b"\0")
                with self.assertRaises(RuntimeError):
                    pipe.call("Browser.getVersion", timeout=5)
        finally:
            os.close(cmd_r)
            os.close(resp_w)

    def test_no_response_times_out(self):
        pipe, _cmd_r, _resp_w = self._make()
        with mock.patch.object(pipe, "send", return_value=5):
            with self.assertRaises(TimeoutError):
                pipe.call("Browser.getVersion", timeout=0.2)

    def test_closed_pipe_raises(self):
        pipe, cmd_r, resp_w = self._make()
        os.close(cmd_r)
        os.close(resp_w)
        with mock.patch.object(pipe, "send", return_value=6):
            with self.assertRaises(RuntimeError):
                pipe.call("Browser.getVersion", timeout=5)


class LaunchTestCase(unittest.TestCase):
    """Chrome 管道用 sh 重定向到 fd 3/4，不再用 preexec_fn 或 close_fds=False."""

    def test_launch_redirects_fds_without_preexec(self):
        process = mock.Mock()
        with mock.patch.object(browser_form.subprocess, "Popen", return_value=process) as popen:
            pipe = browser_form._launch("/tmp/Chrome Path/Chrome", "/tmp/profile dir")
            try:
                args, kwargs = popen.call_args
                self.assertEqual(args[0][:2], ["/bin/sh", "-c"])
                self.assertIn("3<&", args[0][2])
                self.assertIn("4>&", args[0][2])
                self.assertIn("Chrome Path", args[0][2])
                self.assertTrue(kwargs["close_fds"])
                self.assertEqual(len(kwargs["pass_fds"]), 2)
                self.assertNotIn("preexec_fn", kwargs)
            finally:
                pipe.close()


if __name__ == "__main__":
    unittest.main()
