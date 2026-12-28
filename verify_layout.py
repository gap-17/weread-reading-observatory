#!/usr/bin/env python3
"""真实 390px 移动视口 + 按需加载 + 交互回归校验。

通过本地 HTTP 服务（与 GitHub Pages 一样的相对路径/fetch 行为）和 Edge
DevTools Protocol 做真实视口模拟（headless 的 --window-size 在 Windows 上有
500px 最小宽度限制，不能替代 390px 视口校验）。

校验内容：
1. 首屏无横向溢出、书架 24 张整卡按钮、导航高亮；
2. 首屏未加载摘录库（loading 占位可见，首屏 payload 不含 excerpts）；
3. 点击「翻一翻」触发按需加载并显示随机摘录；
4. 滚动到摘录流后渲染 24 条、年份书脊 4 个、年份筛选生效；
5. 书页抽屉：书架整卡可点、390px 内不溢出、Esc 关闭并把焦点还给触卡；
   在读书名也能开抽屉，抽屉内「翻一翻」取到原文；
6. 带走一句：原生 dialog 焦点圈定、选项为 button + aria-pressed、
   预览是 1080px 宽 PNG 的 <img>（不是假长按的 canvas）、Esc 关闭后焦点归还；
7. 站内留言弹层：自动聚焦输入框、预览包含留言与本机痕迹、复制结果如实反馈；
8. 摘录出处按钮可打开对应书目抽屉；
9. 手机吸顶头压成一行（≤64px），锚点不被导航遮挡；
10. 日历日期格为可点按钮，点选后显示当天阅读明细，未到日期禁用；
11. 看板分类柱条（父分类）跳到书架并按子分类命中；状态柱条按状态筛选；
12. 书架空状态可一键清除筛选；搜索防抖 + IME 合成阶段不重渲染；到底显示「已全部显示」；
13. 摘录流书目筛选用可搜索 input + datalist（不再是巨型下拉），按书名筛选生效；
14. 摘录分享按钮给出诚实反馈；自动翻页不计数、真实翻页计数且文案写「你在本机」；
15. 空纸条不静默失败、取下纸条可撤销；
16. 回到顶部按钮出现并可回顶，焦点交给品牌链接；
17. #ex=<id> 深链打开带走一句并选中该条，关闭后清理 hash。
18. 全程 390px 无横向溢出；按需资产地址带 ?v= 内容指纹。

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


def press_escape(c: CDP) -> None:
    for typ in ("keyDown", "keyUp"):
        c.call("Input.dispatchKeyEvent", {
            "type": typ, "key": "Escape", "code": "Escape",
            "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27,
        })


def shot(c: CDP, path: Path) -> None:
    data = c.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
    path.write_bytes(base64.b64decode(data["data"]))


OVERFLOW_JS = """(() => {
  const w = window.innerWidth;
  const clipped = e => {
    let p = e.parentElement;
    while(p && p !== document.body){
      const cs = getComputedStyle(p);
      if(cs.overflowX !== 'visible') return true;
      p = p.parentElement;
    }
    return false;
  };
  return [...document.querySelectorAll('body *')]
    .filter(e => { const r = e.getBoundingClientRect();
      return r.width > 0 && (r.right > w + 1 || r.left < -1)
        && getComputedStyle(e).position !== 'fixed' && getComputedStyle(e).position !== 'absolute'
        && !clipped(e); })
    .slice(0, 12).map(e => e.tagName + (e.id ? '#' + e.id : '.') + (e.className || '') +
      ' right=' + Math.round(e.getBoundingClientRect().right));
})()"""


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise RuntimeError(msg)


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

            # 1) 首屏：书架 24 张整卡按钮、摘录库尚未加载、无横向溢出
            wait_val(c, "document.querySelectorAll('#shelf .card-open').length", lambda v: v == 24)
            time.sleep(0.5)
            first = ev(c, """(() => ({
              innerWidth, scrollWidth: document.documentElement.scrollWidth,
              overflow: """ + OVERFLOW_JS + """,
              cards: document.querySelectorAll('#shelf .card-open').length,
              tinyJumpLinks: document.querySelectorAll('.jump-link').length,
              cardHeight: Math.round(document.querySelector('#shelf .card-open').getBoundingClientRect().height),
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
            check(not (first["scrollWidth"] > WIDTH + 1 or first["overflow"]),
                  f"首屏 {WIDTH}px 视口存在横向溢出: {first['overflow']}")
            check(not first["exLoaded"] and not first["payloadHasExcerpts"],
                  "首屏不应加载摘录库（按需加载失效）")
            check(first["loadingShown"] and first["excerptNodes"] == 0,
                  "摘录流未显示按需加载的装订占位")
            check(first["cards"] == 24 and first["sMore"] != "none", "书架未按 24 条渐进披露")
            check(first["tinyJumpLinks"] == 0, "书架仍存在 30×13px 的「去催读」小链接")
            check(first["cardHeight"] >= 44, f"书架整卡热区不足 44px: {first['cardHeight']}")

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
              srcButtons: document.querySelectorAll('#excerpts .excerpt .src-btn').length,
              countText: document.getElementById('e-count').textContent,
              yearChips: [...document.querySelectorAll('#e-year .year-chip')].map(x => x.textContent),
              navActive: (document.querySelector('header nav a.active') || {}).textContent || '',
              progressScale: document.getElementById('read-progress').style.transform,
              overflow: """ + OVERFLOW_JS + """,
            }))()""")
            check(len(scroll_state["yearChips"]) == 4, f"年份书脊数量异常: {scroll_state['yearChips']}")
            check(scroll_state["countText"].startswith("显示 24 / 2559"),
                  f"摘录计数异常: {scroll_state['countText']}")
            check(not scroll_state["overflow"], f"滚动后出现横向溢出: {scroll_state['overflow']}")
            check(scroll_state["srcButtons"] == 24, "摘录出处不是可点的书页入口")

            # 4) 点 2025 年书脊：筛选生效（2025 有 915 条）
            ev(c, "document.querySelector('#e-year .year-chip[data-year=\\\"2025\\\"]').click()")
            wait_val(c, "document.getElementById('e-count').textContent",
                     lambda v: isinstance(v, str) and "915" in v)

            # 5) 书页抽屉：书架整卡点击（先聚焦以验证 Esc 后焦点归还）
            ev(c, "window.scrollTo({top: document.getElementById('shelf-view').offsetTop, behavior:'instant'})")
            time.sleep(0.3)
            ev(c, "(() => { const el = document.querySelector('#shelf .card-open'); el.focus(); el.click(); return true; })()")
            wait_val(c, "document.getElementById('book-drawer').open", lambda v: v is True)
            time.sleep(0.4)
            drawer = ev(c, """(() => {
              const d = document.getElementById('book-drawer');
              const r = d.getBoundingClientRect();
              const body = document.getElementById('bd-body');
              return {
                open: d.open,
                title: document.getElementById('bd-title').textContent,
                facts: document.querySelectorAll('#book-drawer .bd-facts div').length,
                actions: document.querySelectorAll('#book-drawer .bd-actions .btn').length,
                width: Math.round(r.width), left: Math.round(r.left),
                bodyOverflowX: body.scrollWidth - body.clientWidth,
                htmlOverflow: getComputedStyle(document.documentElement).overflow,
                activeInDrawer: d.contains(document.activeElement),
                overflow: """ + OVERFLOW_JS + """,
              };
            })()""")
            check(drawer["open"] and drawer["title"].strip(), "书页抽屉未打开或缺少书名")
            check(drawer["facts"] >= 6 and drawer["actions"] >= 2, "书页抽屉缺少事实或操作按钮")
            check(drawer["width"] <= WIDTH + 1 and drawer["left"] >= -1,
                  f"书页抽屉超出 {WIDTH}px 视口: width={drawer['width']} left={drawer['left']}")
            check(drawer["bodyOverflowX"] <= 1, f"书页抽屉内容横向溢出 {drawer['bodyOverflowX']}px")
            check(drawer["overflow"] == [] or not drawer["overflow"], f"抽屉打开时页面溢出: {drawer['overflow']}")
            check(drawer["htmlOverflow"] == "hidden", "抽屉打开时背景未锁定滚动")
            shot(c, OUT.with_name(OUT.stem + "_drawer" + OUT.suffix))

            press_escape(c)
            wait_val(c, "document.getElementById('book-drawer').open", lambda v: v is False)
            time.sleep(0.3)
            focus_back = ev(c, "({ cls: (document.activeElement.className || '').toString(), insideShelf: !!document.activeElement.closest('#shelf') })")
            check(focus_back["insideShelf"], f"Esc 关闭书页抽屉后焦点未回到触发的书架卡: {focus_back}")
            wait_val(c, "getComputedStyle(document.documentElement).overflow", lambda v: v != "hidden")

            # 5b) 从在读书名打开抽屉，抽屉内「翻一翻」取到原文
            ev(c, "document.querySelector('#reading .book-title-btn').click()")
            wait_val(c, "document.getElementById('book-drawer').open", lambda v: v is True)
            time.sleep(0.3)
            ev(c, "document.querySelector('#book-drawer [data-bd-act=\\\"flip\\\"]').click()")
            drawer_flip_text = wait_val(
                c,
                "(() => { const p = document.getElementById('bd-passage');"
                " return p && !p.hidden ? p.textContent.trim().length : 0; })()",
                lambda v: v and v > 10,
            )
            drawer_status = ev(c, "document.getElementById('bd-status').textContent")
            check(bool(drawer_status.strip()), "抽屉内翻一翻未给出状态反馈")
            ev(c, "document.getElementById('bd-close').click()")
            wait_val(c, "document.getElementById('book-drawer').open", lambda v: v is False)
            time.sleep(0.2)

            # 6) 带走一句：原生 dialog 焦点、button 选项、PNG <img> 预览、Esc 关闭归焦
            ev(c, "(() => { const b = document.querySelector('#reading .act[data-act=\\\"take\\\"]'); b.focus(); b.click(); return true; })()")
            wait_val(c, "document.getElementById('ex-modal').open", lambda v: v is True)
            img_w = wait_val(
                c,
                "(() => { const i = document.getElementById('ex-preview');"
                " return i && !i.hidden && i.complete && i.naturalWidth ? i.naturalWidth : 0; })()",
                lambda v: v == 1080,
                tries=160,
            )
            time.sleep(0.2)
            modal = ev(c, """(() => {
              const m = document.getElementById('ex-modal');
              const pick = document.querySelector('#ex-pick-list .pick-item');
              return {
                open: m.open,
                activeInside: m.contains(document.activeElement),
                activeTag: document.activeElement.tagName,
                pickTag: pick ? pick.tagName : '',
                pickPressed: pick ? pick.getAttribute('aria-pressed') : '',
                pickCount: document.querySelectorAll('#ex-pick-list .pick-item').length,
                imgSrc: (document.getElementById('ex-preview').src || '').slice(0, 15),
                imgW: document.getElementById('ex-preview').naturalWidth,
                canvasHidden: getComputedStyle(document.getElementById('ex-canvas')).display === 'none',
                htmlOverflow: getComputedStyle(document.documentElement).overflow,
              };
            })()""")
            check(modal["open"], "带走一句弹层未打开")
            check(modal["activeInside"], "弹层打开后焦点未进入 dialog")
            check(modal["pickTag"] == "BUTTON" and modal["pickPressed"] == "true" and modal["pickCount"] > 0,
                  f"摘录选项不是带选中语义的 button: {modal}")
            check(modal["imgSrc"].startswith("data:image/png") and modal["imgW"] == 1080 and modal["canvasHidden"],
                  f"预览不是 1080px PNG 的 data: <img>: {modal}")
            check(modal["htmlOverflow"] == "hidden", "带走一句弹层打开时背景未锁定滚动")
            shot(c, OUT.with_name(OUT.stem + "_modal" + OUT.suffix))

            press_escape(c)
            wait_val(c, "document.getElementById('ex-modal').open", lambda v: v is False)
            time.sleep(0.3)
            focus_take = ev(c, "({ act: (document.activeElement.dataset || {}).act || '', insideReading: !!document.activeElement.closest('#reading') })")
            check(focus_take["insideReading"] and focus_take["act"] == "take",
                  f"Esc 关闭弹层后焦点未回到「带走一句」按钮: {focus_take}")

            # 7) 站内留言弹层：自动聚焦、预览含留言与痕迹、复制有真实反馈
            ev(c, "document.getElementById('e-feishu').click()")
            wait_val(c, "document.getElementById('note-dialog').open", lambda v: v is True)
            time.sleep(0.4)
            note1 = ev(c, "({ activeId: document.activeElement.id, inside: document.getElementById('note-dialog').contains(document.activeElement) })")
            check(note1["inside"] and note1["activeId"] == "note-text",
                  f"留言弹层未自动聚焦输入框: {note1}")
            ev(c, "(() => { const ta = document.getElementById('note-text'); ta.value = '测试留言：这一页停住了';"
                  " ta.dispatchEvent(new Event('input', {bubbles: true})); return true; })()")
            preview = ev(c, "document.getElementById('note-preview-text').textContent")
            check("测试留言：这一页停住了" in preview, "留言预览未包含刚写的留言")
            check("访客痕迹" in preview, "留言预览未附带本机痕迹汇总")
            ev(c, "document.getElementById('note-copy').click()")
            note_status = wait_val(c, "document.getElementById('note-status').textContent",
                                   lambda v: isinstance(v, str) and len(v.strip()) > 0)
            check(("已复制" in note_status) or ("受限" in note_status), f"复制结果反馈不诚实: {note_status}")
            shot(c, OUT.with_name(OUT.stem + "_note" + OUT.suffix))
            press_escape(c)
            wait_val(c, "document.getElementById('note-dialog').open", lambda v: v is False)

            # 8) 摘录出处按钮打开对应书页抽屉
            ev(c, "window.scrollTo({top: document.getElementById('excerpt-view').offsetTop, behavior:'instant'})")
            time.sleep(0.4)
            src_name = ev(c, "(() => { const b = document.querySelector('#excerpts .src-btn');"
                             " b.click(); return b.textContent.replace(/^——《/, '').replace(/》$/, ''); })()")
            wait_val(c, "document.getElementById('book-drawer').open", lambda v: v is True)
            time.sleep(0.3)
            drawer_title = ev(c, "document.getElementById('bd-title').textContent")
            check(drawer_title == src_name, f"摘录出处打开的抽屉书目不一致: {drawer_title!r} != {src_name!r}")
            ev(c, "document.getElementById('bd-close').click()")
            wait_val(c, "document.getElementById('book-drawer').open", lambda v: v is False)

            # 9) P1：手机吸顶头压成一行 + 锚点不被遮挡
            ev(c, "window.scrollTo({top: 0, behavior: 'instant'})")
            time.sleep(0.4)
            header_info = ev(c, """(() => {
              const h = document.querySelector('header').getBoundingClientRect();
              const nav = document.querySelector('header nav');
              return { height: Math.round(h.height), navScrolls: nav.scrollWidth > nav.clientWidth,
                       navTag: nav.tagName };
            })()""")
            check(header_info["height"] <= 64, f"手机端吸顶头过高: {header_info['height']}px")
            ev(c, "document.querySelector('header nav a[href=\\\"#shelf-view\\\"]').click()")
            wait_val(c, "Math.round(document.querySelector('#shelf-view').getBoundingClientRect().top)", lambda v: v <= 110, tries=80)
            time.sleep(0.3)
            anchor = ev(c, """(() => {
              const hb = Math.round(document.querySelector('header').getBoundingClientRect().bottom);
              const sb = Math.round(document.querySelector('#shelf-view .sec-bar').getBoundingClientRect().top);
              return { headerBottom: hb, secBarTop: sb, hidden: Math.max(0, hb - sb) };
            })()""")
            check(anchor["hidden"] <= 2, f"锚点被吸顶导航遮挡: {anchor}")

            # 10) P1：可点日历 → 选中某天显示阅读明细
            ev(c, "window.scrollTo({top: document.getElementById('dashboard').offsetTop, behavior: 'instant'})")
            time.sleep(0.3)
            cal = ev(c, """(() => {
              const cell = document.querySelector('#calendar .cal-cell .m')?.closest('button');
              if(!cell) return { found: false };
              cell.click();
              return { found: true, pressed: cell.getAttribute('aria-pressed'),
                       detail: document.getElementById('cal-detail').textContent,
                       buttons: document.querySelectorAll('#calendar button.cal-cell').length,
                       disabled: document.querySelectorAll('#calendar button.cal-cell[disabled]').length };
            })()""")
            check(cal["found"] and cal["buttons"] >= 27, f"日历日期格不是可点按钮: {cal}")
            check(cal["pressed"] == "true", f"日历点选后无选中态: {cal}")
            check("阅读" in cal["detail"] and ("m" in cal["detail"]), f"日历明细未显示当天时长: {cal['detail']}")
            check(cal["disabled"] >= 1, "未到日期应禁用（不假装有数据）")

            # 11) P1：看板分类柱条 → 跳到书架并按父分类筛选（文学 → 文学-古代诗词等）
            ev(c, "document.querySelector('#cat-bars .bar-btn[data-shelf-cat=\\\"文学\\\"]').click()")
            wait_val(c, "document.getElementById('f-cat').value", lambda v: v == "文学", tries=80)
            wait_val(c, "document.querySelectorAll('#shelf .card-open').length", lambda v: v == 24, tries=60)
            wait_val(c, "Math.round(document.querySelector('#shelf-view').getBoundingClientRect().top)", lambda v: v <= 110, tries=80)
            cat_filter = ev(c, """(() => ({
              cat: document.getElementById('f-cat').value,
              count: document.getElementById('shelf-count').textContent,
              cards: document.querySelectorAll('#shelf .card-open').length,
              toast: document.getElementById('toast').textContent,
              top: Math.round(document.querySelector('#shelf-view').getBoundingClientRect().top),
            }))()""")
            check(" / 79 条" in cat_filter["count"], f"父分类筛选结果不符: {cat_filter}")
            check(cat_filter["top"] <= 110, f"柱条点击后未滚到书架: {cat_filter['top']}")

            # 12) P1：状态柱条 → 书架按状态筛选；再用无效搜索进空状态 → 一键清除筛选
            ev(c, "window.scrollTo({top: 0, behavior: 'instant'})")
            time.sleep(0.2)
            ev(c, "document.querySelector('#state-bars .bar-btn[data-shelf-state=\\\"读完\\\"]').click()")
            wait_val(c, "document.getElementById('f-st').value", lambda v: v == "读完", tries=60)
            state_count = ev(c, "document.getElementById('shelf-count').textContent")
            check("显示" in state_count and " / 169 条" not in state_count, f"状态筛选未生效: {state_count}")
            ev(c, "(() => { const el = document.getElementById('f-q'); el.value = '不存在的书名zzz'; el.dispatchEvent(new Event('input', {bubbles: true})); return true; })()")
            wait_val(c, "!!document.querySelector('#shelf .empty [data-reset=\\\"shelf\\\"]')", lambda v: v is True, tries=60)
            ev(c, "document.querySelector('#shelf [data-reset=\\\"shelf\\\"]').click()")
            wait_val(c, "document.querySelectorAll('#shelf .card-open').length", lambda v: v == 24, tries=60)
            reset_shelf = ev(c, """(() => ({
              q: document.getElementById('f-q').value, cat: document.getElementById('f-cat').value,
              st: document.getElementById('f-st').value, count: document.getElementById('shelf-count').textContent,
            }))()""")
            check(reset_shelf["q"] == "" and reset_shelf["cat"] == "" and reset_shelf["st"] == "" and "/ 169 条" in reset_shelf["count"],
                  f"空状态清除筛选未恢复全部: {reset_shelf}")

            # 13) P1：搜索防抖 + 中文输入法合成阶段不重渲染；少量结果时显示「已全部显示」
            ev(c, "(() => { const el = document.getElementById('f-q'); el.value = '历史';"
                  " el.dispatchEvent(new CompositionEvent('compositionstart', {bubbles: true}));"
                  " el.dispatchEvent(new InputEvent('input', {bubbles: true, isComposing: true, data: '历史'})); return true; })()")
            time.sleep(0.45)
            ime_cards = ev(c, "document.querySelectorAll('#shelf .card-open').length")
            check(ime_cards == 24, f"输入法拼字阶段不应触发重渲染: cards={ime_cards}")
            ev(c, "(() => { const el = document.getElementById('f-q');"
                  " el.dispatchEvent(new CompositionEvent('compositionend', {bubbles: true, data: '历史'})); return true; })()")
            wait_val(c, "document.querySelectorAll('#shelf .card-open').length", lambda v: v < 24, tries=60)
            ev(c, "(() => { const el = document.getElementById('f-q'); el.value = '呼兰河传'; el.dispatchEvent(new Event('input', {bubbles: true})); return true; })()")
            wait_val(c, "document.querySelectorAll('#shelf .card-open').length", lambda v: 1 <= v <= 4, tries=60)
            time.sleep(0.3)
            end_tip = ev(c, """(() => ({
              more: getComputedStyle(document.getElementById('s-more')).display,
              endHidden: document.getElementById('s-end').hidden,
              endText: document.getElementById('s-end').textContent,
            }))()""")
            check(end_tip["more"] == "none" and end_tip["endHidden"] is False and "已全部显示" in end_tip["endText"],
                  f"结果到底时未显示「已全部显示」: {end_tip}")
            ev(c, "(() => { const el = document.getElementById('f-q'); el.value = ''; el.dispatchEvent(new Event('input', {bubbles: true})); return true; })()")
            wait_val(c, "document.querySelectorAll('#shelf .card-open').length", lambda v: v == 24, tries=60)

            # 14) P1：摘录流书目筛选改为可搜索 input + datalist；空状态可清除；分享这一句
            ev(c, "window.scrollTo({top: document.getElementById('excerpt-view').offsetTop, behavior: 'instant'})")
            time.sleep(0.4)
            book_ui = ev(c, """(() => ({
              tag: document.getElementById('e-book').tagName,
              listTag: document.getElementById('e-book-list').tagName,
              options: document.querySelectorAll('#e-book-list option').length,
              excerptsUrl: window.__READING_DATA__.excerptsUrl,
            }))()""")
            check(book_ui["tag"] == "INPUT" and book_ui["listTag"] == "DATALIST" and book_ui["options"] > 100,
                  f"书目筛选未改为可搜索 input + datalist: {book_ui}")
            check("?v=" in book_ui["excerptsUrl"], f"按需资产地址缺少版本指纹: {book_ui['excerptsUrl']}")
            ev(c, "(() => { const el = document.getElementById('e-book'); el.value = '不存在的书名zzz'; el.dispatchEvent(new Event('input', {bubbles: true})); return true; })()")
            wait_val(c, "!!document.querySelector('#excerpts .empty [data-reset=\\\"excerpts\\\"]')", lambda v: v is True, tries=60)
            ev(c, "document.querySelector('#excerpts [data-reset=\\\"excerpts\\\"]').click()")
            wait_val(c, "document.getElementById('e-count').textContent", lambda v: isinstance(v, str) and "2559" in v, tries=60)
            year_reset = ev(c, "document.querySelector('#e-year .year-chip[data-year=\\\"\\\"]').getAttribute('aria-pressed')")
            check(year_reset == "true", "摘录空状态清除后年份书脊未回到「全部」")
            first_book = ev(c, "document.querySelector('#e-book-list option').value")
            ev(c, f"(() => {{ const el = document.getElementById('e-book'); el.value = {json.dumps(first_book)}; el.dispatchEvent(new Event('input', {{bubbles: true}})); return true; }})()")
            wait_val(c, "document.getElementById('e-count').textContent", lambda v: isinstance(v, str) and "2559" not in v, tries=60)
            book_filter = ev(c, """(() => ({
              count: document.getElementById('e-count').textContent,
              srcs: [...document.querySelectorAll('#excerpts .src-btn')].slice(0,3).map(x=>x.textContent),
            }))()""")
            nums = book_filter["count"].replace("显示", "").replace("条", "").split("/")
            total = int(nums[1].strip())
            check(total > 0, f"按书名筛选无结果: {book_filter}")
            check(all(first_book[:6] in s for s in book_filter["srcs"]), f"书目筛选结果混入其他书: {book_filter}")
            ev(c, "(() => { const el = document.getElementById('e-book'); el.value = ''; el.dispatchEvent(new Event('input', {bubbles: true})); return true; })()")
            wait_val(c, "document.getElementById('e-count').textContent", lambda v: isinstance(v, str) and "2559" in v, tries=60)
            ev(c, "document.querySelector('#excerpts .ex-share-btn').click()")
            share_toast = wait_val(c, "(() => { const t = document.getElementById('toast'); return t.classList.contains('show') ? t.textContent : ''; })()",
                                   lambda v: isinstance(v, str) and len(v) > 0, tries=60)
            check("链接" in share_toast or "分享" in share_toast, f"分享这一句无诚实反馈: {share_toast}")

            # 15) P1：自动翻页不计入访客翻页数，真实点「翻一翻」才 +1，且文案写「你在本机」
            ev(c, "window.scrollTo({top: document.getElementById('reading-view').offsetTop, behavior: 'instant'})")
            time.sleep(0.4)
            rid = ev(c, "document.querySelector('#reading .book-page').id.slice(2)")
            cnt_js = f"(() => {{ try {{ return (JSON.parse(localStorage.getItem('weread-flip-' + {json.dumps(rid)}) || '{{}}').count) || 0; }} catch(e) {{ return 0; }} }})()"
            before_count = ev(c, cnt_js)
            ev(c, f"document.querySelector('#r-{rid} .book-title-btn').click()")
            wait_val(c, "document.getElementById('book-drawer').open", lambda v: v is True)
            time.sleep(0.3)
            ev(c, "document.querySelector('#book-drawer [data-bd-act=\\\"goto\\\"]').click()")
            wait_val(c, f"document.getElementById('fm-{rid}').textContent", lambda v: isinstance(v, str) and len(v.strip()) > 0, tries=80)
            after_auto = ev(c, cnt_js)
            check(after_auto == before_count, f"自动翻页不应计入翻页数: {before_count} -> {after_auto}")
            check("来访者" not in ev(c, f"document.getElementById('fc-{rid}').textContent"), "翻页计数仍写作「来访者」")
            ev(c, f"document.querySelector('#r-{rid} .act[data-act=\\\"flip\\\"]').click()")
            wait_val(c, cnt_js, lambda v: v == before_count + 1, tries=80)
            fc_text = ev(c, f"document.getElementById('fc-{rid}').textContent")
            check("你在本机已翻开" in fc_text, f"翻页计数文案不诚实: {fc_text}")

            # 16) P1：空纸条不静默失败；删除纸条可撤销
            ev(c, f"document.querySelector('#r-{rid} .act[data-act=\\\"slip\\\"]').click()")
            wait_val(c, f"document.getElementById('sf-{rid}').classList.contains('open')", lambda v: v is True)
            ev(c, f"document.querySelector('#sf-{rid} [data-act=\\\"slip-save\\\"]').click()")
            empty_msg = ev(c, f"document.getElementById('fm-{rid}').textContent")
            check("还没有写字" in empty_msg, f"空纸条提交未给出提示: {empty_msg}")
            ev(c, f"(() => {{ const ta = document.querySelector('#sf-{rid} textarea'); ta.value = '测试纸条：这一页很安静'; ta.dispatchEvent(new Event('input', {{bubbles: true}})); return true; }})()")
            ev(c, f"document.querySelector('#sf-{rid} [data-act=\\\"slip-save\\\"]').click()")
            wait_val(c, f"document.querySelectorAll('#sl-{rid} .slip').length", lambda v: v == 1, tries=60)
            ev(c, f"document.querySelector('#sl-{rid} [data-act=\\\"slip-del\\\"]').click()")
            wait_val(c, f"document.querySelectorAll('#sl-{rid} .slip').length", lambda v: v == 0, tries=60)
            undo_toast = ev(c, "(() => { const b = document.querySelector('#toast .toast-action'); return b ? b.textContent : ''; })()")
            check(undo_toast == "撤销", f"取下纸条后没有撤销入口: {undo_toast!r}")
            ev(c, "document.querySelector('#toast .toast-action').click()")
            wait_val(c, f"document.querySelectorAll('#sl-{rid} .slip').length", lambda v: v == 1, tries=60)
            ev(c, f"document.querySelector('#sl-{rid} [data-act=\\\"slip-del\\\"]').click()")
            wait_val(c, f"document.querySelectorAll('#sl-{rid} .slip').length", lambda v: v == 0, tries=60)

            # 17) P1：一屏后出现回到顶部，点击回顶并把焦点交给品牌链接
            ev(c, "window.scrollTo({top: document.getElementById('excerpt-view').offsetTop, behavior: 'instant'})")
            time.sleep(0.5)
            check(ev(c, "document.getElementById('to-top').classList.contains('show')") is True, "滚动一屏后未出现回到顶部按钮")
            ev(c, "document.getElementById('to-top').click()")
            wait_val(c, "window.scrollY", lambda v: v <= 4, tries=100)
            time.sleep(0.2)
            top_focus = ev(c, "({ cls: (document.activeElement.className || '').toString(), y: Math.round(window.scrollY) })")
            check(top_focus["y"] <= 4 and "brand" in top_focus["cls"], f"回到顶部后焦点未回到品牌链接: {top_focus}")

            # 18) P1：摘录深链 #ex=<id> 打开带走一句并选中该条，关闭后清理 hash
            ev(c, "window.scrollTo({top: document.getElementById('excerpt-view').offsetTop, behavior: 'instant'})")
            time.sleep(0.3)
            share_id = ev(c, "document.querySelector('#excerpts .ex-share-btn').dataset.shareEx")
            share_txt = ev(c, "document.querySelector('#excerpts .excerpt blockquote').textContent.trim()")
            ev(c, f"(() => {{ location.hash = '#ex=' + encodeURIComponent({json.dumps(share_id)}); return true; }})()")
            wait_val(c, "document.getElementById('ex-modal').open", lambda v: v is True, tries=80)
            time.sleep(0.4)
            deep = ev(c, """(() => {
              const sel = document.querySelector('#ex-pick-list .pick-item[aria-pressed="true"] .p-txt');
              return { text: sel ? sel.textContent.trim() : '', open: document.getElementById('ex-modal').open,
                       linkBtn: !!document.getElementById('ex-link') };
            })()""")
            check(deep["text"] == share_txt, f"#ex 深链未选中对应摘录: {deep['text'][:40]!r} != {share_txt[:40]!r}")
            check(deep["linkBtn"], "带走一句缺少「复制这一句的链接」按钮")
            press_escape(c)
            wait_val(c, "document.getElementById('ex-modal').open", lambda v: v is False)
            time.sleep(0.3)
            check("#ex=" not in ev(c, "location.hash"), "关闭带走一句后未清理 #ex= hash")

            # 19) 全流程结束仍在 390px 内无横向溢出
            final_overflow = ev(c, OVERFLOW_JS)
            check(not final_overflow, f"交互结束后出现横向溢出: {final_overflow}")

            time.sleep(0.3)
            shot(c, OUT)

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
                "drawer": drawer,
                "drawerFocusRestored": focus_back["insideShelf"],
                "drawerFlipChars": drawer_flip_text,
                "modal": modal,
                "modalFocusRestored": focus_take,
                "noteFocus": note1,
                "noteCopyStatus": note_status,
                "excerptSrcOpensDrawer": drawer_title,
                "mobileHeaderHeight": header_info["height"],
                "anchorHiddenPx": anchor["hidden"],
                "calendarDetail": cal["detail"].strip(),
                "shelfCatFilter": cat_filter["count"],
                "shelfReset": reset_shelf["count"],
                "imeGuard": ime_cards == 24,
                "shelfEndTip": end_tip["endText"],
                "bookFilter": book_filter["count"],
                "shareToast": share_toast,
                "flipAutoUncounted": after_auto == before_count,
                "slipUndo": undo_toast,
                "excerptDeepLink": deep["text"][:24],
                "toTopFocus": top_focus,
                "excerptsUrl": book_ui["excerptsUrl"],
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
