# -*- coding: utf-8 -*-
"""用本机 ego-browser 真在浏览器里读文档（平台按"真在读"记账时用）.

超星的文档阅读时长不是"发没发打点"，而是看阅读器里有没有真实滚动：
同一个请求，纯 HTTP 打点只记一小部分，真实浏览器滚动接近 1:1。
ego-browser 不存在时返回 False，调用方退回纯 HTTP 打点，功能不受影响。
"""

import json
import os
import shutil
import subprocess

from api.logger import logger

EGO_BIN = "ego-browser"
# 页面脚本：读 cookie 文件 → 注入 → 打开 → 在阅读器 iframe 上滚轮滚动
_READ_SCRIPT = """
import fs from "node:fs";
const raw = fs.readFileSync(__COOKIE_FILE__, "utf8").trim();
const cookies = raw.split(";").map(s => s.trim()).filter(Boolean).map(s => {
  const i = s.indexOf("=");
  return { name: s.slice(0, i), value: s.slice(i + 1), domain: ".chaoxing.com", path: "/" };
});
const task = await taskSpace("read chaoxing document");
const page = task.page("p1");
await page.cdp("Network.enable", {});
await page.cdp("Network.setCookies", { cookies });
await page.goto(__URL__);
await page.waitForTimeout(6000);
const size = await page.evaluate("({w: window.innerWidth, h: window.innerHeight})");
await page.mouse.move(Math.round(size.w / 2), Math.round(size.h / 2));
const started = Date.now();
let dir = 1;
while (Date.now() - started < __SECONDS__ * 1000) {
  await page.mouse.wheel(0, dir * 200);
  await page.waitForTimeout(3000);
  dir = -dir;
}
console.log("read-seconds", Math.round((Date.now() - started) / 1000));
"""


def available() -> bool:
    """本机有没有 ego-browser."""
    return shutil.which(EGO_BIN) is not None


def _script(url: str, cookie_file: str, seconds: int) -> str:
    return (
        _READ_SCRIPT.replace("__COOKIE_FILE__", json.dumps(cookie_file))
        .replace("__URL__", json.dumps(url))
        .replace("__SECONDS__", str(int(seconds)))
    )


_OPEN_SCRIPT = """
import fs from "node:fs";
const raw = fs.readFileSync(__COOKIE_FILE__, "utf8").trim();
const cookies = raw.split(";").map(s => s.trim()).filter(Boolean).map(s => {
  const i = s.indexOf("=");
  return { name: s.slice(0, i), value: s.slice(i + 1), domain: ".chaoxing.com", path: "/" };
});
const task = await taskSpace("open chaoxing page");
const page = task.page("p1");
await page.cdp("Network.enable", {});
await page.cdp("Network.setCookies", { cookies });
await page.goto(__URL__);
await page.waitForTimeout(__SECONDS__ * 1000);
console.log("opened", (await page.url()).slice(0, 80));
"""

_CLICK_SCRIPT = """
import fs from "node:fs";
const raw = fs.readFileSync(__COOKIE_FILE__, "utf8").trim();
const cookies = raw.split(";").map(s => s.trim()).filter(Boolean).map(s => {
  const i = s.indexOf("=");
  return { name: s.slice(0, i), value: s.slice(i + 1), domain: ".chaoxing.com", path: "/" };
});
const task = await taskSpace("submit chaoxing form");
const page = task.page("p1");
await page.cdp("Network.enable", {});
await page.cdp("Network.setCookies", { cookies });
await page.goto(__URL__);
await page.waitForTimeout(9000);
for (let i = 0; i < 6; i += 1) {
  const state = await page.evaluate("(function(){var r=document.querySelectorAll('input[type=radio]');if(r[0]){r[0].click();}var bs=Array.from(document.querySelectorAll('button,.btn')).filter(function(b){return /提交|完成/.test(b.innerText)});if(!bs.length)return 'no-submit';bs[bs.length-1].click();return 'clicked';})()");
  if (state === "clicked") { console.log("submitted"); break; }
  await page.waitForTimeout(2000);
}
await page.waitForTimeout(6000);
"""


def _run_script(script: str, budget: int) -> bool:
    if not available():
        return False
    try:
        completed = subprocess.run(
            [EGO_BIN, "nodejs"], input=script.encode("utf-8"),
            capture_output=True, timeout=budget,
        )
    except FileNotFoundError:
        return False
    except subprocess.TimeoutExpired:
        logger.warning("ego-browser 执行超时（{} 秒）", budget)
        return False
    except Exception as e:
        logger.warning("ego-browser 执行失败: {}", e)
        return False
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or b"").decode("utf-8", "replace")
        logger.warning("ego-browser 执行失败: {}", detail.strip()[:200])
        return False
    return True


def open_page(url: str, cookie_file: str, seconds: int = 10) -> bool:
    """用真实浏览器打开页面并停留几秒（让页面自己的 JS 跑完，例如章节同步）."""
    if not (url and cookie_file and os.path.exists(cookie_file)):
        return False
    script = (_OPEN_SCRIPT.replace("__COOKIE_FILE__", json.dumps(cookie_file))
              .replace("__URL__", json.dumps(url))
              .replace("__SECONDS__", str(int(seconds))))
    return _run_script(script, int(seconds) + 120)


def submit_form(url: str, cookie_file: str) -> bool:
    """用真实浏览器点一次表单的"提交"（问卷这类要页面 JS 写令牌的页面）."""
    if not (url and cookie_file and os.path.exists(cookie_file)):
        return False
    script = (_CLICK_SCRIPT.replace("__COOKIE_FILE__", json.dumps(cookie_file))
              .replace("__URL__", json.dumps(url)))
    return _run_script(script, 120)


def read_document(url: str, seconds: int, cookie_file: str, timeout=None) -> bool:
    """在真实浏览器里滚动阅读 seconds 秒；不可用或失败都返回 False."""
    if not available():
        logger.info("没有 ego-browser，文档继续用纯 HTTP 打点")
        return False
    if not (url and cookie_file and os.path.exists(cookie_file)):
        logger.info("缺少任务页地址或登录 cookie 文件，跳过浏览器阅读")
        return False
    script = _script(url, cookie_file, seconds)
    budget = int(timeout or (seconds + 180))
    try:
        completed = subprocess.run(
            [EGO_BIN, "nodejs"],
            input=script.encode("utf-8"),
            capture_output=True,
            timeout=budget,
        )
    except FileNotFoundError:
        logger.info("ego-browser 不可执行，文档继续用纯 HTTP 打点")
        return False
    except subprocess.TimeoutExpired:
        logger.warning("浏览器阅读超时（{} 秒），按未完成处理", budget)
        return False
    except Exception as e:
        logger.warning("浏览器阅读失败: {}", e)
        return False
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or b"").decode("utf-8", "replace")
        logger.warning("浏览器阅读失败: {}", detail.strip()[:200])
        return False
    logger.info("浏览器阅读完成 {} 秒", seconds)
    return True
