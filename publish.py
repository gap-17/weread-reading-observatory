#!/usr/bin/env python3
"""一键发布阅读观测台：构建 → 本地提交 → GitHub Pages → 校验线上为最新版。

默认流程不需要人工确认；验收标准不是「推送成功」，而是公开链接返回的内容
与本地 index.html 逐字节一致（SHA-256 相同）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SITE_URL = "https://gap-17.github.io/weread-reading-observatory/"
LOCAL_PAGE = ROOT / "index.html"
# 页面与按需加载资产都要逐字节校验：只校验 index.html 会漏掉摘录库 404 或旧版
SITE_FILES = [
    ("index.html", LOCAL_PAGE),
    ("assets/excerpts.json", ROOT / "assets" / "excerpts.json"),
]
WAIT_SECONDS = 120
INTERVAL_SECONDS = 3


def run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=check
    )


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


FORBIDDEN_PREFIXES = ("data/", ".workbuddy/")


def guard_tracked_files() -> None:
    """发布前拦截内部日志、临时脚本与凭证文件，避免被公开仓库收录。"""
    files = run(["git", "ls-files"]).stdout.splitlines()
    bad = [f for f in files if f.startswith(FORBIDDEN_PREFIXES)]
    if bad:
        raise RuntimeError(
            f"检测到不应发布的内部/临时文件，已阻止发布: {bad}。"
            "请先 git rm --cached 并确认 .gitignore 已覆盖。"
        )


def local_commit(message: str) -> str:
    status = run(["git", "status", "--porcelain"]).stdout.strip()
    if not status:
        return run(["git", "rev-parse", "--short", "HEAD"]).stdout.strip()
    run(["git", "add", "-A"])
    run([
        "git", "-c", "user.name=沉安", "-c", "user.email=gap-17@users.noreply.github.com",
        "commit", "-m", message,
    ])
    return run(["git", "rev-parse", "--short", "HEAD"]).stdout.strip()


def fetch_live(rel: str = "index.html") -> bytes:
    url = SITE_URL if rel == "index.html" else SITE_URL + rel
    req = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def verify_live(expected: dict[str, bytes]) -> tuple[bool, str]:
    """以用户实际打开的默认链接为准，逐字节比对页面与按需资产，避开缓存造成的假阳性。"""
    for rel, data in expected.items():
        try:
            live = fetch_live(rel)
        except Exception as exc:  # noqa: BLE001 - 轮询期间网络抖动可重试
            return False, f"{rel} 请求失败: {exc}"
        if live != data:
            return False, f"{rel} 仍为旧版 (live {sha256(live)[:16]} / local {sha256(data)[:16]})"
    return True, sha256(expected["index.html"])[:16]


def main() -> None:
    parser = argparse.ArgumentParser(description="构建并发布阅读观测台到 GitHub Pages")
    parser.add_argument("--skip-build", action="store_true", help="跳过重建页面，仅发布现有 index.html")
    parser.add_argument("--message", default="Update reading observatory", help="本地提交说明")
    parser.add_argument("--no-wait", action="store_true", help="不等待线上构建完成（不推荐）")
    args = parser.parse_args()

    guard_tracked_files()
    if not args.skip_build:
        print("1/4 构建页面（DOM id / 响应式护栏自检）...", flush=True)
        print(run([sys.executable, str(ROOT / "build_site.py")]).stdout.strip(), flush=True)
        print("   390px 移动视口实测...", flush=True)
        print(run([sys.executable, str(ROOT / "verify_layout.py")]).stdout.strip(), flush=True)

    expected = {rel: path.read_bytes() for rel, path in SITE_FILES}
    for rel, data in expected.items():
        if not data:
            raise RuntimeError(f"待发布文件为空: {rel}")
    digest = sha256(expected["index.html"])[:16]
    print(f"2/4 本地提交... index sha256={digest}（页面 {len(expected['index.html'])} B · 摘录资产 {len(expected['assets/excerpts.json'])} B）", flush=True)
    head = local_commit(args.message)
    print(f"    HEAD={head}", flush=True)

    print("3/4 同步仓库并触发 Pages 构建...", flush=True)
    deploy = run([sys.executable, str(ROOT / "deploy_github_pages.py")])
    print(deploy.stdout.strip(), flush=True)
    if deploy.returncode != 0:
        raise RuntimeError(f"部署失败: {deploy.stderr[:600]}")
    if args.no_wait:
        print(json.dumps({"url": SITE_URL, "sha256": digest, "verified": False}, ensure_ascii=False))
        return

    print(f"4/4 校验公开链接内容（最多 {WAIT_SECONDS}s）...", flush=True)
    deadline = time.monotonic() + WAIT_SECONDS
    last = ""
    while time.monotonic() < deadline:
        ok, last = verify_live(expected)
        if ok:
            print(json.dumps({
                "url": SITE_URL, "sha256": digest,
                "bytes": len(expected["index.html"]),
                "assets": {rel: len(data) for rel, data in expected.items() if rel != "index.html"},
                "commit": head, "verified": True,
            }, ensure_ascii=False, indent=2), flush=True)
            return
        time.sleep(INTERVAL_SECONDS)
    raise RuntimeError(f"超时：公开链接尚未更新为最新版（{last}）。链接：{SITE_URL}")


if __name__ == "__main__":
    main()
