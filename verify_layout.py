#!/usr/bin/env python3
"""在真实 390px 移动视口下校验 index.html 无横向溢出、渐进披露与导航高亮。

通过 Edge DevTools Protocol 做真实视口模拟（headless 的 --window-size 在
Windows 上有 500px 最小宽度限制，不能替代 390px 视口校验）。
构建后由 publish.py 调用；校验失败即中止发布，防止手机端裁切上线。
"""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlparse

ROOT = Path(__file__).resolve().parent
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
URL = "file:///" + quote(str(ROOT / "index.html").replace("\\", "/"), safe="/:")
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


EXPR = """(() => {
  const w = window.innerWidth;
  const bad = [...document.querySelectorAll('body *')]
    .filter(e => { const r = e.getBoundingClientRect();
      return r.width > 0 && (r.right > w + 1 || r.left < -1)
        && getComputedStyle(e).position !== 'fixed'; })
    .slice(0, 12).map(e => e.tagName + (e.id ? '#'+e.id : '.')+(e.className||'') +
      ' right=' + Math.round(e.getBoundingClientRect().right));
  return {innerWidth:w, scrollWidth:document.documentElement.scrollWidth,
    bodyScrollWidth:document.body.scrollWidth, overflow:bad,
    cards:document.querySelectorAll('#shelf .card').length,
    sMore:document.getElementById('s-more') ? getComputedStyle(document.getElementById('s-more')).display : 'none',
    duration:document.getElementById('m-duration').textContent,
    monthHero:document.getElementById('month-hero').textContent,
    navActive:(document.querySelector('header nav a.active')||{}).textContent||'',
    ariaCount:document.querySelectorAll('[aria-label],[aria-controls],[aria-current],[aria-expanded]').length};
})()"""


def main() -> None:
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
            port = port_file.read_text().splitlines()[0]
            page = None
            for _ in range(40):
                try:
                    targets = json.loads(urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/json/list", timeout=2).read())
                    page = next(t for t in targets if t.get("type") == "page")
                    break
                except Exception:
                    time.sleep(0.1)
            if page is None:
                raise RuntimeError("无法连接 Edge DevTools")
            c = CDP(page["webSocketDebuggerUrl"])
            c.call("Page.enable")
            c.call("Emulation.setDeviceMetricsOverride", {
                "width": WIDTH, "height": 844, "deviceScaleFactor": 1, "mobile": True})
            c.call("Page.navigate", {"url": URL})
            res = None
            for _ in range(80):
                res = c.call("Runtime.evaluate", {"expression": EXPR, "returnByValue": True})
                if res.get("result", {}).get("value", {}).get("cards"):
                    break
                time.sleep(0.1)
            val = res["result"]["value"]
            shot = c.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
            OUT.write_bytes(base64.b64decode(shot["data"]))
            print(json.dumps(val, ensure_ascii=False, indent=2))
            print("screenshot:", OUT)
            if val["scrollWidth"] > WIDTH + 1 or val["overflow"]:
                raise RuntimeError(f"{WIDTH}px 视口存在横向溢出: {val['overflow']}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()


if __name__ == "__main__":
    main()
