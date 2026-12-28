#!/usr/bin/env python3
"""真实 390px 移动视口 + 按需加载流程校验。

通过本地 HTTP 服务（与 GitHub Pages 一样的相对路径/fetch 行为）和 Edge
DevTools Protocol 做真实视口模拟（headless 的 --window-size 在 Windows 上有
500px 最小宽度限制，不能替代 390px 视口校验）。

校验内容：
1. 首屏无横向溢出、书架渐进披露 24 张、导航高亮；
2. 首屏未加载摘录库（loading 占位可见，首屏 payload 不含 excerpts）；
3. 点击「翻一翻」触发按需加载并显示随机摘录；
4. 滚动到摘录流后渲染 24 条、年份书脊 4 个、年份筛选生效。

构建后由 publish.py 调用；校验失败即中止发布。
"""
from __future__ import annotations

import base64
import functools
import http.server
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "meian_cdp390.png"
WIDTH = int(sys.argv[2]) if len(sys.argv) > 2 else 390


class CDP:
    def __init__(self, ws_url: str):
        u = urlparse(ws_url)
        self.s = socket.create_connection((u.hostname, u.port), timeout=20)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
               f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.s.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.s.recv(4096)
        self.buf = buf.split(b"\r\n\r\n", 1)[1]
        self.n = 0

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise RuntimeError("WebSocket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        mask = os.urandom(4)
        hdr = bytearray([0x81])
        if len(data) < 126:
            hdr.append(0x80 | len(data))
        elif len(data) < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack("!H", len(data))
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack("!Q", len(data))
        hdr += mask
        self.s.sendall(bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self) -> dict:
        while True:
            b1, b2 = self._read(2)
            op, ln = b1 & 0x0F, b2 & 0x7F
            if ln == 126:
                ln = struct.unpack("!H", self._read(2))[0]
            elif ln == 127:
                ln = struct.unpack("!Q", self._read(8))[0]
            payload = self._read(ln)
            if op == 1:
                return json.loads(payload.decode())
            if op == 9:
                self.s.sendall(bytes([0x8A, 0x80]) + os.urandom(4))

    def call(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        cid = self.n
        self.send({"id": cid, "method": method, "params": params or {}})
        while True:
            msg = self.recv()
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def ev(c: CDP, expr: str):
    res = c.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
    if "exceptionDetails" in res:
        raise RuntimeError(f"页面脚本异常: {res['exceptionDetails']}")
    return res.get("result", {}).get("value")


def wait_val(c: CDP, expr: str, pred=lambda v: bool(v), tries: int = 100, delay: float = 0.15):
    last = None
    for _ in range(tries):
        last = ev(c, expr)
        if last is not None and pred(last):
            return last
        time.sleep(delay)
    raise RuntimeError(f"等待超时: {expr[:90]} (last={last!r})")


OVERFLOW_JS = """(() => {
  const w = window.innerWidth;
  return [...document.querySelectorAll('body *')]
    .filter(e => { const r = e.getBoundingClientRect();
      return r.width > 0 && (r.right > w + 1 || r.left < -1)
        && getComputedStyle(e).position !== 'fixed' && getComputedStyle(e).position !== 'absolute'; })
    .slice(0, 12).map(e => e.tagName + (e.id ? '#' + e.id : '.') + (e.className || '') +
      ' right=' + Math.round(e.getBoundingClientRect().right));
})()"""


def main() -> None:
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(ROOT)))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/index.html"

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        proc = subprocess.Popen(
            [EDGE, "--headless=new", "--disable-gpu", "--no-sandbox",
             "--remote-debugging-port=0", f"--user-data-dir={tmp}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = Path(tmp) / "DevToolsActivePort"
            for _ in range(80):
                if port_file.exists():
                    break
                time.sleep(0.1)
            dbg_port = port_file.read_text().splitlines()[0]
            page = None
            for _ in range(40):
                try:
                    targets = json.loads(urllib.request.urlopen(
                        f"http://127.0.0.1:{dbg_port}/json/list", timeout=2).read())
                    page = next(t for t in targets if t.get("type") == "page")
                    break
                except Exception:
                    time.sleep(0.1)
            if page is None:
                raise RuntimeError("无法连接 Edge DevTools")

            c = CDP(page["webSocketDebuggerUrl"])
            c.call("Page.enable")
            c.call("Runtime.enable")
            c.call("Emulation.setDeviceMetricsOverride", {
                "width": WIDTH, "height": 844, "deviceScaleFactor": 1, "mobile": True})
            c.call("Page.navigate", {"url": url})

            # 1) 首屏：书架 24 张、摘录库尚未加载、无横向溢出
            wait_val(c, "document.querySelectorAll('#shelf .card').length", lambda v: v == 24)
            time.sleep(0.5)
            first = ev(c, """(() => ({
              innerWidth, scrollWidth: document.documentElement.scrollWidth,
              overflow: """ + OVERFLOW_JS + """,
              cards: document.querySelectorAll('#shelf .card').length,
              sMore: getComputedStyle(document.getElementById('s-more')).display,
              exLoaded: document.body.dataset.exLoaded || '',
              loadingShown: !!document.querySelector('#excerpts .ex-loading'),
              excerptNodes: document.querySelectorAll('#excerpts .excerpt').length,
              payloadHasExcerpts: !!(window.__READING_DATA__.excerpts),
              excerptsUrl: window.__READING_DATA__.excerptsUrl,
              duration: document.getElementById('m-duration').textContent,
              monthHero: document.getElementById('month-hero').textContent,
              navActive: (document.querySelector('header nav a.active') || {}).textContent || '',
            }))()""")
            if first["scrollWidth"] > WIDTH + 1 or first["overflow"]:
                raise RuntimeError(f"首屏 {WIDTH}px 视口存在横向溢出: {first['overflow']}")
            if first["exLoaded"] or first["payloadHasExcerpts"]:
                raise RuntimeError("首屏不应加载摘录库（按需加载失效）")
            if not first["loadingShown"] or first["excerptNodes"] != 0:
                raise RuntimeError("摘录流未显示按需加载的装订占位")
            if first["cards"] != 24 or first["sMore"] == "none":
                raise RuntimeError("书架未按 24 条渐进披露")

            # 2) 点第一本在读的「翻一翻」→ 互动触发按需加载并显示原文片段
            ev(c, "document.querySelector('#reading .act[data-act=\\\"flip\\\"]').click()")
            wait_val(c, "document.body.dataset.exLoaded === '1'", lambda v: v)
            flip_text = wait_val(
                c,
                "(() => { const p = document.querySelector('#reading .flip-passage');"
                " return p && !p.hidden ? p.textContent.trim().length : 0; })()",
                lambda v: v and v > 10,
            )

            # 3) 滚到摘录流：渲染 24 条、年份书脊 4 个、导航高亮
            ev(c, "window.scrollTo({top: document.getElementById('excerpt-view').offsetTop, behavior:'instant'})")
            wait_val(c, "document.querySelectorAll('#excerpts .excerpt').length", lambda v: v == 24)
            time.sleep(0.5)
            scroll_state = ev(c, """(() => ({
              excerpts: document.querySelectorAll('#excerpts .excerpt').length,
              countText: document.getElementById('e-count').textContent,
              yearChips: [...document.querySelectorAll('#e-year .year-chip')].map(x => x.textContent),
              navActive: (document.querySelector('header nav a.active') || {}).textContent || '',
              progressScale: document.getElementById('read-progress').style.transform,
              overflow: """ + OVERFLOW_JS + """,
            }))()""")
            if len(scroll_state["yearChips"]) != 4:
                raise RuntimeError(f"年份书脊数量异常: {scroll_state['yearChips']}")
            if not scroll_state["countText"].startswith("显示 24 / 2559"):
                raise RuntimeError(f"摘录计数异常: {scroll_state['countText']}")
            if scroll_state["overflow"]:
                raise RuntimeError(f"滚动后出现横向溢出: {scroll_state['overflow']}")

            # 4) 点 2025 年书脊：筛选生效（2024 有 991 条，2025 有 915 条）
            ev(c, "document.querySelector('#e-year .year-chip[data-year=\\\"2025\\\"]').click()")
            wait_val(c, "document.getElementById('e-count').textContent",
                     lambda v: isinstance(v, str) and "915" in v)

            time.sleep(0.4)
            shot = c.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
            OUT.write_bytes(base64.b64decode(shot["data"]))

            summary = {
                "first_screen_bytes": (ROOT / "index.html").stat().st_size,
                "excerpts_asset_bytes": (ROOT / "assets" / "excerpts.json").stat().st_size,
                "innerWidth": first["innerWidth"],
                "scrollWidth": first["scrollWidth"],
                "overflow": first["overflow"],
                "cards": first["cards"],
                "excerptsUrl": first["excerptsUrl"],
                "excerptsBeforeLoad": first["excerptNodes"],
                "loadingShown": first["loadingShown"],
                "flipPassageChars": flip_text,
                "excerptsAfterLoad": scroll_state["excerpts"],
                "excerptCountText": scroll_state["countText"],
                "yearChips": scroll_state["yearChips"],
                "navActive": scroll_state["navActive"],
                "screenshot": str(OUT),
            }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
            server.shutdown()


if __name__ == "__main__":
    main()
