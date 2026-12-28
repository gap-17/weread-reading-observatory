#!/usr/bin/env python3
"""把本地唯一数据源 data/*.json 同步到飞书多维表格（幂等、可重复执行）。

用法：
    python build_feishu_base.py            # 全量同步（存在则重建记录）
    python build_feishu_base.py --limit 5  # 试跑：每表仅写前 N 条

凭证来自 ~/.lark-cli 本地配置与系统钥匙串，不落盘、不打印。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
BASE_META = DATA_DIR / "feishu_base.json"
HOME = Path.home()
NODE = HOME / ".workbuddy/binaries/node/versions/22.23.4-6/node.exe"
RUN_JS = HOME / ".workbuddy/binaries/node/cli-connector-packages/node_modules/@larksuite/cli/scripts/run.js"
BATCH_SIZE = 200

BASE_NAME = "沉安的阅读记录"

SCHEMAS = {
    "书单台账": [
        {"type": "text", "name": "书名"},
        {"type": "text", "name": "bookId"},
        {"type": "text", "name": "作者"},
        {"type": "text", "name": "分类"},
        {"type": "select", "name": "条目类型", "options": [{"name": "电子书"}, {"name": "有声书"}, {"name": "文章收藏"}]},
        {"type": "number", "name": "进度%", "style": {"type": "plain", "precision": 0}},
        {"type": "number", "name": "累计阅读(分钟)", "style": {"type": "plain", "precision": 0}},
        {"type": "datetime", "name": "起读日期", "style": {"format": "yyyy-MM-dd"}},
        {"type": "datetime", "name": "读完日期", "style": {"format": "yyyy-MM-dd"}},
        {"type": "datetime", "name": "最近阅读日", "style": {"format": "yyyy-MM-dd"}},
        {"type": "number", "name": "摘录数", "style": {"type": "plain", "precision": 0}},
        {"type": "checkbox", "name": "公开可见"},
        {"type": "checkbox", "name": "私密条目"},
        {"type": "checkbox", "name": "置顶"},
        {"type": "text", "name": "阅读链接", "style": {"type": "url"}},
        {"type": "text", "name": "主题标签"},
    ],
    "摘录库": [
        {"type": "text", "name": "划线原文"},
        {"type": "text", "name": "excerptId"},
        {"type": "text", "name": "bookId"},
        {"type": "text", "name": "书名"},
        {"type": "text", "name": "章节位置"},
        {"type": "datetime", "name": "摘录日期", "style": {"format": "yyyy-MM-dd"}},
        {"type": "checkbox", "name": "公开可见"},
        {"type": "text", "name": "主题标签"},
    ],
    "月度专栏": [
        {"type": "text", "name": "月份"},
        {"type": "number", "name": "总时长(分钟)", "style": {"type": "plain", "precision": 0}},
        {"type": "number", "name": "有效阅读天数", "style": {"type": "plain", "precision": 0}},
        {"type": "number", "name": "日均时长(分钟)", "style": {"type": "plain", "precision": 0}},
        {"type": "number", "name": "环比(%)", "style": {"type": "plain", "precision": 1}},
        {"type": "number", "name": "读过本数", "style": {"type": "plain", "precision": 0}},
        {"type": "number", "name": "读完本数", "style": {"type": "plain", "precision": 0}},
        {"type": "number", "name": "新增笔记数", "style": {"type": "plain", "precision": 0}},
        {"type": "number", "name": "阅读字数", "style": {"type": "plain", "precision": 0}},
        {"type": "text", "name": "偏好分类"},
        {"type": "text", "name": "主题观察(AI初稿·待审定)"},
        {"type": "text", "name": "摘录精选"},
    ],
}


def lark(args: list[str], retries: int = 3) -> dict:
    cmd = [str(NODE), str(RUN_JS), *args, "--as", "user"]
    last = None
    for attempt in range(retries):
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
        try:
            out = json.loads(proc.stdout)
        except Exception:  # noqa: BLE001
            out = {"ok": False, "raw": proc.stdout[:500], "stderr": proc.stderr[:500]}
        if out.get("ok") is True or proc.returncode == 0 and out.get("ok") is not False:
            return out
        last = out
        if attempt < retries - 1:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"lark-cli 调用失败 {args[:3]}: {json.dumps(last, ensure_ascii=False)[:800]}")


def load_json(name: str) -> dict:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def ensure_base() -> dict:
    if BASE_META.exists():
        meta = json.loads(BASE_META.read_text(encoding="utf-8"))
        if meta.get("base_token") and meta.get("tables"):
            return meta
    fields = SCHEMAS["书单台账"]
    res = lark([
        "base", "+base-create", "--name", BASE_NAME,
        "--table-name", "书单台账", "--fields", json.dumps(fields, ensure_ascii=False),
        "--time-zone", "Asia/Shanghai",
    ])
    data = res["data"]
    meta = {
        "base_token": data["base"]["base_token"],
        "url": data["base"]["url"],
        "tables": {"书单台账": data["table"]["id"] if isinstance(data.get("table"), dict) else data.get("table_id", "")},
    }
    BASE_META.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def ensure_tables(meta: dict) -> dict:
    token = meta["base_token"]
    listed = lark(["base", "+table-list", "--base-token", token])["data"]["tables"]
    by_name = {t["name"]: t["id"] for t in listed}
    for name, fields in SCHEMAS.items():
        if name in by_name:
            meta["tables"][name] = by_name[name]
            continue
        res = lark([
            "base", "+table-create", "--base-token", token,
            "--name", name, "--fields", json.dumps(fields, ensure_ascii=False),
        ])
        tid = res["data"].get("table", {}).get("id") or res["data"].get("table_id")
        if not tid:
            # 重新拉取列表定位
            listed = lark(["base", "+table-list", "--base-token", token])["data"]["tables"]
            tid = {t["name"]: t["id"] for t in listed}[name]
        meta["tables"][name] = tid
    BASE_META.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def dt(value: str | None) -> str | None:
    if not value or len(str(value)) < 10:
        return None
    return f"{str(value)[:10]} 00:00"


def book_rows() -> list[dict]:
    b = load_json("books.json")
    ex = load_json("excerpts.json")["excerpts"]
    counts: dict[str, int] = {}
    for x in ex:
        counts[x["bookId"]] = counts.get(x["bookId"], 0) + 1

    rows = []
    for x in b["books"]:
        row = {
            "书名": x["title"],
            "bookId": x["bookId"],
            "作者": x.get("author", ""),
            "分类": x.get("category", ""),
            "条目类型": ["电子书"],
            "进度%": x.get("progress"),
            "累计阅读(分钟)": round((x.get("readingSeconds") or 0) / 60),
            "起读日期": dt(x.get("startReadingDate")),
            "读完日期": dt(x.get("finishDate")),
            "最近阅读日": dt(x.get("readUpdateDate")),
            "摘录数": counts.get(x["bookId"], 0),
            "公开可见": x.get("visibility") == "public",
            "私密条目": x.get("secret") == 1,
            "置顶": x.get("isTop") == 1,
            "阅读链接": x.get("readerLink") or "",
            "主题标签": "",
        }
        rows.append({k: v for k, v in row.items() if v is not None and v != ""})

    for a in b["albums"]:
        row = {
            "书名": a["title"],
            "bookId": a["albumId"],
            "作者": a.get("author", ""),
            "分类": "有声书",
            "条目类型": ["有声书"],
            "摘录数": counts.get(a["albumId"], 0),
            "公开可见": a.get("visibility") == "public",
            "私密条目": a.get("secret") == 1,
            "置顶": a.get("isTop") == 1,
            "最近阅读日": dt(a.get("lastListenDate")),
            "阅读链接": "",
            "主题标签": "",
        }
        rows.append({k: v for k, v in row.items() if v is not None and v != ""})

    if b.get("mpEntry"):
        rows.append({"书名": "文章收藏", "条目类型": ["文章收藏"], "公开可见": True})
    return rows


def excerpt_rows() -> list[dict]:
    ex = load_json("excerpts.json")["excerpts"]
    rows = []
    for x in ex:
        chapter = x.get("chapterTitle") or "章节位置未返回"
        row = {
            "划线原文": x["markText"],
            "excerptId": x["excerptId"],
            "bookId": x["bookId"],
            "书名": x.get("bookTitle") or "未知书名",
            "章节位置": chapter,
            "摘录日期": dt(x.get("createDate")),
            "公开可见": x.get("visibility") == "public",
            "主题标签": "",
        }
        rows.append({k: v for k, v in row.items() if v is not None and v != ""})
    return rows


def monthly_rows() -> list[dict]:
    m = load_json("monthly.json")
    share = m.get("shareInfo") or {}
    stats = {s["stat"]: s["counts"] for s in m.get("readStat", [])}
    import re

    def num(s: str) -> int:
        match = re.search(r"\d+", str(s or ""))
        return int(match.group()) if match else 0

    cats = " / ".join(
        f"{c['categoryTitle']} {c['duration']}({c['readingCount']}本)"
        for c in m.get("preferCategory", []) if c.get("readingTime", 0) > 0
    )
    return [{
        "月份": str(m["periodStart"])[:7],
        "总时长(分钟)": round(m["totalReadTime"] / 60),
        "有效阅读天数": m["readDays"],
        "日均时长(分钟)": round(m["dayAverageReadTime"] / 60),
        "环比(%)": round(m["comparePercent"], 1),
        "读过本数": num(stats.get("读过")),
        "读完本数": num(stats.get("读完")),
        "新增笔记数": share.get("notesCount", 0),
        "阅读字数": share.get("readingWordCount", 0),
        "偏好分类": cats,
        "主题观察(AI初稿·待审定)": "",
        "摘录精选": "",
    }]


def write_records(token: str, table_id: str, rows: list[dict], label: str, limit: int) -> int:
    """先删旧记录再全量写入，保证重复运行不产生重复行。"""
    ids: list[str] = []
    offset = 0
    tmp = DATA_DIR / "_feishu_records.ndjson"
    while True:
        raw = lark([
            "base", "+record-list", "--base-token", token, "--table-id", table_id,
            "--field-id", "record_id", "--format", "ndjson",
            "--output", "data/_feishu_records.ndjson", "--overwrite", "--offset", str(offset),
        ])
        recs = []
        if tmp.exists():
            recs = [json.loads(line) for line in tmp.read_text(encoding="utf-8").splitlines() if line.strip()]
        ids.extend(r["record_id"] for r in recs if r.get("record_id"))
        if not raw.get("has_more") or not recs:
            break
        offset += len(recs)
    tmp.unlink(missing_ok=True)
    for i in range(0, len(ids), BATCH_SIZE):
        lark([
            "base", "+record-delete", "--base-token", token, "--table-id", table_id, "--yes",
            *[arg for rid in ids[i:i + BATCH_SIZE] for arg in ("--record-id", rid)],
        ])
    target = rows[:limit] if limit > 0 else rows
    batch_file = DATA_DIR / "_feishu_batch.json"
    for i in range(0, len(target), BATCH_SIZE):
        chunk = target[i:i + BATCH_SIZE]
        batch_file.write_text(json.dumps({"create_records": chunk}, ensure_ascii=False), encoding="utf-8")
        lark([
            "base", "+record-batch-create", "--base-token", token, "--table-id", table_id,
            "--json", "@data/_feishu_batch.json",
        ])
        print(f"[{label}] 已写入 {min(i + BATCH_SIZE, len(target))}/{len(target)}", flush=True)
    batch_file.unlink(missing_ok=True)
    return len(target)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="试跑：每表最多写 N 条（0=全量）")
    args = parser.parse_args()

    meta = ensure_base()
    meta = ensure_tables(meta)
    print(f"Base: {meta['url']}", flush=True)

    payload = {
        "书单台账": book_rows(),
        "摘录库": excerpt_rows(),
        "月度专栏": monthly_rows(),
    }
    result = {}
    for name, rows in payload.items():
        tid = meta["tables"][name]
        result[name] = write_records(meta["base_token"], tid, rows, name, args.limit)
    print(json.dumps({"base_url": meta["url"], "written": result}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
