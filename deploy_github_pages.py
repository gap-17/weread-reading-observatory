#!/usr/bin/env python3
"""通过 GitHub API 同步仓库并启用 Pages（当本机 git push 受代理限制时使用）。

读取当前仓库 git ls-files 的文件，创建 blob/tree/commit 并更新 main 分支，
首次运行时调用 Pages API 开启静态站点。
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = "gap-17/weread-reading-observatory"
BRANCH = "main"


def gh_api(path: str, method: str = "GET", payload: dict | None = None) -> dict:
    cmd = ["gh", "api", path, "--method", method]
    if payload is not None:
        cmd += ["--input", "-"]
    proc = subprocess.run(
        cmd, input=json.dumps(payload, ensure_ascii=False) if payload is not None else None,
        capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"gh api {method} {path} 失败: {proc.stderr[:600]}")
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


def main() -> None:
    files = subprocess.check_output(["git", "ls-files"], text=True, encoding="utf-8", cwd=str(ROOT)).splitlines()
    print(f"待同步文件 {len(files)} 个", flush=True)

    ref_path = f"repos/{REPO}/git/refs/heads/{BRANCH}"
    try:
        ref = gh_api(ref_path)
    except RuntimeError:
        # 空仓库不允许直接建 blob，先用 Contents API 产生初始提交
        gh_api(f"repos/{REPO}/contents/.gitignore", "PUT", {
            "message": "Init repository",
            "content": base64.b64encode((ROOT / ".gitignore").read_bytes()).decode("ascii"),
            "branch": BRANCH,
        })
        ref = gh_api(ref_path)
    parent_sha = ref["object"]["sha"]

    tree_items = []
    for rel in files:
        content = (ROOT / rel).read_bytes()
        blob = gh_api(f"repos/{REPO}/git/blobs", "POST", {
            "content": base64.b64encode(content).decode("ascii"),
            "encoding": "base64",
        })
        tree_items.append({"path": rel.replace("\\", "/"), "mode": "100644", "type": "blob", "sha": blob["sha"]})
        print(f"  blob {rel} ({len(content)} B)", flush=True)

    # 不使用 base_tree：全量替换树，保证远端文件集与本地 git ls-files 严格一致
    tree = gh_api(f"repos/{REPO}/git/trees", "POST", {"tree": tree_items})

    local_msg = subprocess.check_output(
        ["git", "log", "-1", "--pretty=%s"], text=True, encoding="utf-8", cwd=str(ROOT)
    ).strip()
    commit_payload = {
        "message": local_msg or "Sync reading observatory site and data",
        "tree": tree["sha"],
    }
    if parent_sha:
        commit_payload["parents"] = [parent_sha]
    commit = gh_api(f"repos/{REPO}/git/commits", "POST", commit_payload)

    if parent_sha:
        gh_api(ref_path, "PATCH", {"sha": commit["sha"], "force": False})
    else:
        gh_api(f"repos/{REPO}/git/refs", "POST", {"ref": f"refs/heads/{BRANCH}", "sha": commit["sha"]})
    print(f"commit: {commit['sha'][:8]}", flush=True)

    try:
        pages = gh_api(f"repos/{REPO}/pages")
        print(f"Pages 已启用: {pages.get('html_url') or pages.get('url')}", flush=True)
    except RuntimeError:
        for body in ({"source": {"branch": BRANCH, "path": "/"}}, {"build_type": "deploy"}):
            try:
                pages = gh_api(f"repos/{REPO}/pages", "POST", body)
                print(f"Pages 已开启: {pages.get('html_url') or pages.get('url')}", flush=True)
                break
            except RuntimeError as exc:
                last = exc
        else:
            print(f"Pages 开启需手动处理: {last}", file=sys.stderr)


if __name__ == "__main__":
    main()
