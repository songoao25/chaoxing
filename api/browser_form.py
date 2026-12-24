# -*- coding: utf-8 -*-
"""用本机 Chrome 完成"必须浏览器会话"的提交（目前只用于问卷）。

问卷提交要求平台页面 JS 写下的 `oa_uid_enc` cookie，纯 HTTP 复现不出来。
与其伪造这个令牌，不如让真实页面自己发提交请求：用 Chrome 的
`--remote-debugging-pipe`（标准库就能通信，不需要 WebSocket/第三方库），
注入登录态、打开表单、点一下选项和"提交"，然后由调用方用 HTTP 复核结果。

没有 Chrome、系统不支持 pass_fds 或任何一步失败，都返回 False —— 调用方
必须当作"没提交"，不能当成功。
"""

import json
import os
import random
import select
import shutil
import subprocess
import time

from api.logger import logger

CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)

_MSG_SEP = b"\0"


def find_chrome():
    """返回可用的 Chrome 路径；没有就返回 None."""
    override = os.environ.get("CHROME_PATH")
    if override and os.path.exists(override):
        return override
    for path in CHROME_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


class _Pipe:
    """在 fd3/fd4 上和 Chrome DevTools 协议对话（\0 分隔的 JSON）."""

    def __init__(self, process, write_fd, read_fd):
        self.process = process
        self.write_fd = write_fd
        self.read_fd = read_fd
        self._buffer = b""
        self._next_id = 0

    def send(self, method, params=None, session_id=None):
        self._next_id += 1
        message = {"id": self._next_id, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        payload = json.dumps(message).encode("utf-8") + _MSG_SEP
        os.write(self.write_fd, payload)
        return self._next_id

    def _read_message(self, deadline):
        while _MSG_SEP not in self._buffer:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError("等待 Chrome 响应超时")
            # 阻塞式 os.read 在没数据时会一直等，deadline 根本没机会生效，
            # 所以先用 select 等可读。
            ready, _, _ = select.select([self.read_fd], [], [], remaining)
            if not ready:
                raise TimeoutError("等待 Chrome 响应超时")
            chunk = os.read(self.read_fd, 65536)
            if not chunk:
                raise RuntimeError("Chrome 关闭了调试管道")
            self._buffer += chunk
        head, self._buffer = self._buffer.split(_MSG_SEP, 1)
        return json.loads(head.decode("utf-8", errors="replace"))

    def call(self, method, params=None, session_id=None, timeout=20):
        wanted = self.send(method, params, session_id)
        deadline = time.time() + timeout
        while True:
            message = self._read_message(deadline)
            if message.get("id") == wanted:
                if "error" in message:
                    raise RuntimeError(str(message["error"]))
                return message.get("result") or {}

    def close(self):
        try:
            os.close(self.write_fd)
        except OSError:
            pass
        try:
            os.close(self.read_fd)
        except OSError:
            pass
        try:
            self.process.terminate()
            self.process.wait(timeout=5)
        except Exception:
            try:
                self.process.kill()
            except Exception:
                pass


def _launch(chrome, profile_dir):
    cmd_read, cmd_write = os.pipe()
    resp_read, resp_write = os.pipe()

    def _child_fds():
        os.dup2(cmd_read, 3)
        os.dup2(resp_write, 4)

    process = subprocess.Popen(
        [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-sync",
            f"--user-data-dir={profile_dir}",
            "--remote-debugging-pipe",
            "about:blank",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # pass_fds 的关闭列表在 preexec 之前就算好了，dup2 出来的 fd 3/4
        # 会被一并关掉（实测 Chrome 立刻报“调试管道关闭”），所以用 close_fds=False。
        close_fds=False,
        preexec_fn=_child_fds,
    )
    os.close(cmd_read)
    os.close(resp_write)
    return _Pipe(process, cmd_write, resp_read)


def _evaluate(pipe, session_id, expression, timeout=20):
    result = pipe.call(
        "Runtime.evaluate",
        {"expression": expression, "awaitPromise": True, "returnByValue": True},
        session_id,
        timeout=timeout,
    )
    return (result.get("result") or {}).get("value")


def _with_page(url, cookies, callback, profile_root=None, timeout=45):
    """打开 url（注入 cookie），把会话交给 callback(pipe, session_id)，最后清理.

    没有 Chrome / 系统不支持时返回 None，调用方必须当作"读不到"。
    """
    chrome = find_chrome()
    if not chrome or not hasattr(os, "fork"):
        return None
    profile_dir = os.path.join(
        profile_root or os.path.join(os.path.expanduser("~"), ".chaoxing", "browser"),
        "page-%d-%d" % (int(time.time()), random.randint(1000, 9999)),
    )
    os.makedirs(profile_dir, exist_ok=True)
    pipe = None
    try:
        pipe = _launch(chrome, profile_dir)
        target = pipe.call("Target.createTarget", {"url": "about:blank"})
        attached = pipe.call(
            "Target.attachToTarget", {"targetId": target["targetId"], "flatten": True}
        )
        session_id = attached["sessionId"]
        pipe.call("Page.enable", {}, session_id)
        pipe.call("Network.enable", {}, session_id)
        cookie_list = [
            {"name": str(name), "value": str(value), "domain": ".chaoxing.com", "path": "/"}
            for name, value in (cookies or {}).items()
            if name and value
        ]
        if cookie_list:
            pipe.call("Network.setCookies", {"cookies": cookie_list}, session_id)
        pipe.call("Page.navigate", {"url": url}, session_id, timeout=30)
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(2)
            try:
                if _evaluate(pipe, session_id, "document.readyState") == "complete":
                    break
            except Exception:
                continue
        time.sleep(2)
        return callback(pipe, session_id)
    except Exception as e:
        logger.warning("浏览器打开页面失败: {}", e)
        return None
    finally:
        if pipe is not None:
            pipe.close()
        shutil.rmtree(profile_dir, ignore_errors=True)


def open_page(url, cookies, seconds=8, profile_root=None, timeout=45):
    """只用浏览器打开页面并停留几秒（让页面自己的 JS 跑完，比如任务中心章节同步）."""

    def _visit(pipe, session_id):
        time.sleep(max(0, seconds))
        return True

    return bool(_with_page(url, cookies, _visit, profile_root=profile_root, timeout=timeout))


def eval_js(url, cookies, expression, profile_root=None, timeout=45):
    """打开页面后执行一段 JS 并返回结果（只读探测用）."""

    def _run(pipe, session_id):
        return _evaluate(pipe, session_id, expression, timeout=30)

    return _with_page(url, cookies, _run, profile_root=profile_root, timeout=timeout)


def read_page_text(url, cookies, profile_root=None, timeout=45, max_chars=20000):
    """返回页面渲染后可见的正文（成绩页这类必须 JS 渲染的页面用）."""

    def _read(pipe, session_id):
        text = _evaluate(pipe, session_id, "document.body.innerText", timeout=30)
        return str(text or "")[:max_chars]

    return _with_page(url, cookies, _read, profile_root=profile_root, timeout=timeout)


def submit_in_browser(url, cookies, profile_root=None, timeout=45):
    """打开 url，点第一个选项和"提交"，成功返回 True.

    cookies: {name: value}，会被注入到 .chaoxing.com 域下。
    """
    chrome = find_chrome()
    if not chrome or not hasattr(os, "fork"):
        logger.info("没有可用的 Chrome，问卷只能手工提交")
        return False
    profile_dir = os.path.join(
        profile_root or os.path.join(os.path.expanduser("~"), ".chaoxing", "browser"),
        "form-%d-%d" % (int(time.time()), random.randint(1000, 9999)),
    )
    os.makedirs(profile_dir, exist_ok=True)
    pipe = None
    try:
        pipe = _launch(chrome, profile_dir)
        target = pipe.call("Target.createTarget", {"url": "about:blank"})
        attached = pipe.call(
            "Target.attachToTarget", {"targetId": target["targetId"], "flatten": True}
        )
        session_id = attached["sessionId"]
        pipe.call("Page.enable", {}, session_id)
        pipe.call("Network.enable", {}, session_id)
        cookie_list = [
            {"name": str(name), "value": str(value), "domain": ".chaoxing.com", "path": "/"}
            for name, value in (cookies or {}).items()
            if name and value
        ]
        if cookie_list:
            pipe.call("Network.setCookies", {"cookies": cookie_list}, session_id)
        pipe.call("Page.navigate", {"url": url}, session_id, timeout=30)

        deadline = time.time() + timeout
        ready = False
        while time.time() < deadline:
            time.sleep(2)
            try:
                state = _evaluate(pipe, session_id, "document.readyState")
            except Exception:
                continue
            if state == "complete":
                ready = True
                break
        if not ready:
            logger.warning("问卷页面在 {} 秒内没加载完，放弃浏览器提交", timeout)
            return False

        # 表单是 Vue 渲染的，等控件出现再点；找不到就多等一轮
        for _ in range(6):
            clicked = _evaluate(
                pipe,
                session_id,
                "(function(){var r=document.querySelectorAll('input[type=radio]');"
                "if(r[0]){r[0].click();}var bs=Array.from(document.querySelectorAll('button,.btn'))"
                ".filter(function(b){return /提交|完成/.test(b.innerText)});"
                "if(!bs.length)return 'no-submit';"
                "bs[bs.length-1].click();return 'clicked';})()",
            )
            if clicked == "clicked":
                break
            time.sleep(2)
        if clicked != "clicked":
            logger.warning("问卷页面上没找到提交按钮，放弃浏览器提交")
            return False
        time.sleep(6)
        return True
    except Exception as e:
        logger.warning("浏览器提交问卷失败: {}", e)
        return False
    finally:
        if pipe is not None:
            pipe.close()
        shutil.rmtree(profile_dir, ignore_errors=True)
