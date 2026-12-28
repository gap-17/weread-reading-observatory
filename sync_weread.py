#!/usr/bin/env python3
"""微信读书全量同步脚本：唯一数据源，产出 data/*.json。

凭证只从环境变量或 Windows 用户级环境变量读取，绝不写入代码、日志或数据文件。
所有时长单位为秒，展示时由脚本统一换算；时间戳统一转为 Asia/Shanghai 日期。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ENDPOINT = "https://i.weread.qq.com/api/agent/gateway"
SKILL_VERSION = "1.0.7"
TZ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
WORKERS = 2
MIN_INTERVAL = 0.12
_RATE = {"last": 0.0}
_RATE_LOCK = threading.Lock()


def get_api_key() -> str:
    key = os.environ.get("WEREAD_API_KEY", "").strip()
    if key:
        return key
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as reg:
                val, _ = winreg.QueryValueEx(reg, "WEREAD_API_KEY")
                if val and str(val).strip():
                    return str(val).strip()
        except OSError:
            pass
    raise RuntimeError("未找到 WEREAD_API_KEY，请先设置用户级环境变量")


API_KEY = get_api_key()


def to_date(ts) -> str:
    if not isinstance(ts, (int, float)) or ts <= 0:
        return ""
    try:
        return datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


def fmt_duration(seconds) -> str:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return ""
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m = divmod(rem, 60)[0]
    if h:
        return f"{h}小时{m}分钟"
    if m:
        return f"{m}分钟"
    return f"{s}秒"


def call_api(body: dict, retries: int = 5) -> dict:
    """业务参数平铺在 body 顶层；每次请求必须带 skill_version。

    网关对突发并发会返回 499，因此全局限速 + 指数退避重试。
    """
    payload = dict(body)
    payload["skill_version"] = SKILL_VERSION
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_err = None
    for attempt in range(retries):
        with _RATE_LOCK:
            wait = MIN_INTERVAL - (time.monotonic() - _RATE["last"])
            if wait > 0:
                time.sleep(wait)
            _RATE["last"] = time.monotonic()
        req = Request(
            ENDPOINT,
            data=raw,
            headers={
                "Authorization": f"Bearer {API_KEY}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - 统一重试并在 meta 中记录
            last_err = exc
            if attempt < retries - 1:
                time.sleep(min(1.5 * (2**attempt), 12))
    raise RuntimeError(f"接口调用失败 {body.get('api_name')}: {last_err}")


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def fetch_shelf() -> dict:
    return call_api({"api_name": "/shelf/sync"})


def fetch_progress(book_id: str) -> dict:
    try:
        res = call_api({"api_name": "/book/getprogress", "bookId": book_id})
        return {"ok": True, "data": res.get("book") or {}, "errcode": res.get("errcode")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "data": {}}


def fetch_bookmarks(book_id: str) -> dict:
    try:
        res = call_api({"api_name": "/book/bookmarklist", "bookId": book_id})
        return {"ok": True, "updated": res.get("updated") or [], "chapters": res.get("chapters") or []}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "updated": [], "chapters": []}


def fetch_notebooks() -> dict:
    """按 count + lastSort 游标分页到 hasMore=0，防止游标重复死循环。"""
    all_books = []
    seen_sorts = set()
    pages = 0
    last_sort = None
    while True:
        body = {"api_name": "/user/notebooks", "count": 100}
        if last_sort is not None:
            body["lastSort"] = last_sort
        res = call_api(body)
        pages += 1
        chunk = res.get("books") or []
        all_books.extend(chunk)
        if res.get("hasMore") != 1 or not chunk:
            break
        new_sort = chunk[-1].get("sort")
        if new_sort is None or new_sort in seen_sorts or pages >= 30:
            break
        seen_sorts.add(new_sort)
        last_sort = new_sort
    return {
        "totalBookCount": res.get("totalBookCount"),
        "totalNoteCount": res.get("totalNoteCount"),
        "pages": pages,
        "books": all_books,
    }


def fetch_readdata(mode: str) -> dict:
    return call_api({"api_name": "/readdata/detail", "mode": mode})


def merge_progress_fields(entry: dict, info: dict) -> dict:
    """把 /book/getprogress 的字段合并到书架条目，主同步与补拉共用同一口径。"""
    progress = info.get("progress")
    read_sec = info.get("readingTime") or info.get("recordReadingTime") or 0
    entry.update(
        {
            "progress": progress if isinstance(progress, int) else None,
            "progressText": f"{progress}%" if isinstance(progress, int) else "",
            "readingSeconds": read_sec,
            "readingDuration": fmt_duration(read_sec),
            "startReadingDate": to_date(info.get("startReadingTime")),
            "lastProgressDate": to_date(info.get("updateTime")),
            "finishDate": to_date(info.get("finishTime")),
            "chapterUid": info.get("chapterUid"),
            "chapterIdx": info.get("chapterIdx"),
            "progressFetched": True,
        }
    )
    return entry


def build_excerpts(bid: str, bm: dict, title_map: dict) -> list[dict]:
    """把 /book/bookmarklist 回包转为标准摘录条目，主同步与补拉共用同一口径。"""
    chapter_map = {str(c.get("chapterUid")): c for c in bm.get("chapters", [])}
    out = []
    for u in bm.get("updated", []):
        cuid = str(u.get("chapterUid", ""))
        ch = chapter_map.get(cuid, {})
        create_ts = u.get("createTime")
        out.append(
            {
                "excerptId": u.get("bookmarkId", ""),
                "bookId": bid,
                "bookTitle": title_map.get(bid, ""),
                "chapterUid": u.get("chapterUid"),
                "chapterIdx": ch.get("chapterIdx"),
                "chapterTitle": ch.get("title", ""),
                "chapterResolved": bool(ch.get("title")),
                "markText": u.get("markText", ""),
                "range": u.get("range", ""),
                "createDate": to_date(create_ts),
                "createTime": create_ts,
                "visibility": "public",
            }
        )
    return out


def repair() -> None:
    """仅补拉上次同步中失败的条目并回填缺书名，不重写已成功的数据。"""
    meta_path = DATA_DIR / "sync_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))

    books_path = DATA_DIR / "books.json"
    excerpts_path = DATA_DIR / "excerpts.json"
    books_obj = json.loads(books_path.read_text(encoding="utf-8"))
    by_id = {b["bookId"]: b for b in books_obj["books"]}
    ex_obj = json.loads(excerpts_path.read_text(encoding="utf-8"))
    title_map = {b["bookId"]: b["title"] for b in books_obj["books"]}
    nb_path = DATA_DIR / "notebooks_raw.json"
    if nb_path.exists():
        for nb in json.loads(nb_path.read_text(encoding="utf-8")).get("books", []):
            nb_title = (nb.get("book") or {}).get("title")
            if nb_title:
                title_map[str(nb["bookId"])] = nb_title
    titles_filled = 0
    for ex in ex_obj["excerpts"]:
        if not ex.get("bookTitle") and title_map.get(str(ex.get("bookId", ""))):
            ex["bookTitle"] = title_map[str(ex["bookId"])]
            titles_filled += 1
    if titles_filled:
        write_json(excerpts_path, ex_obj)

    pending = meta.get("errors", [])
    if not pending:
        print(json.dumps({"repaired": 0, "remaining": 0, "titlesFilled": titles_filled}, ensure_ascii=False))
        return

    existing_ids = {e["excerptId"] for e in ex_obj["excerpts"]}

    remaining = []
    repaired = 0
    for item in pending:
        bid, etype = str(item.get("bookId", "")), item.get("type")
        time.sleep(0.6)
        if etype == "progress":
            res = fetch_progress(bid)
            if res.get("ok") and by_id.get(bid):
                merge_progress_fields(by_id[bid], res["data"])
                repaired += 1
            else:
                remaining.append(item)
        elif etype == "bookmarks":
            res = fetch_bookmarks(bid)
            if res.get("ok"):
                for e in build_excerpts(bid, res, title_map):
                    if e["excerptId"] not in existing_ids:
                        ex_obj["excerpts"].append(e)
                        existing_ids.add(e["excerptId"])
                repaired += 1
            else:
                remaining.append(item)
        else:
            remaining.append(item)

    ex_obj["excerpts"].sort(key=lambda x: x.get("createTime") or 0, reverse=True)
    ex_obj["total"] = len(ex_obj["excerpts"])
    write_json(books_path, books_obj)
    write_json(excerpts_path, ex_obj)
    meta["errors"] = remaining
    meta["errorCount"] = len(remaining)
    meta["lastRepairAt"] = datetime.now(TZ).isoformat()
    write_json(meta_path, meta)
    print(json.dumps({"repaired": repaired, "remaining": len(remaining), "titlesFilled": titles_filled, "excerptsTotal": ex_obj["total"]}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="微信读书全量同步")
    parser.add_argument("--limit", type=int, default=0, help="试跑：仅处理前 N 本（0=全量）")
    parser.add_argument("--repair", action="store_true", help="仅补拉上次同步失败的条目")
    args = parser.parse_args()
    if args.repair:
        repair()
        return

    started = datetime.now(TZ)
    stats = {"startedAt": started.isoformat(), "errors": [], "counts": {}}

    shelf = fetch_shelf()
    raw_books = shelf.get("books") or []
    raw_albums = shelf.get("albums") or []
    has_mp = bool(shelf.get("mp"))
    stats["counts"]["shelfBooks"] = len(raw_books)
    stats["counts"]["shelfAlbums"] = len(raw_albums)
    stats["counts"]["mpEntry"] = 1 if has_mp else 0
    stats["counts"]["shelfTotal"] = len(raw_books) + len(raw_albums) + (1 if has_mp else 0)
    write_json(DATA_DIR / "shelf_raw.json", shelf)

    target_books = raw_books[: args.limit] if args.limit > 0 else raw_books
    progress_results = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(fetch_progress, str(b["bookId"])): b["bookId"] for b in target_books}
        for fut in as_completed(futs):
            bid = futs[fut]
            progress_results[bid] = fut.result()

    books = []
    for b in raw_books:
        bid = str(b["bookId"])
        pr = progress_results.get(bid)
        info = (pr or {}).get("data") or {}
        if pr and not pr.get("ok"):
            stats["errors"].append({"type": "progress", "bookId": bid, "error": pr.get("error")})
        entry = {
            "bookId": bid,
            "title": b.get("title", ""),
            "author": b.get("author", ""),
            "category": b.get("category", ""),
            "itemType": "ebook",
            "visibility": "public",
            "secret": 1 if b.get("secret") == 1 else 0,
            "isTop": 1 if b.get("isTop") == 1 else 0,
            "cover": b.get("cover", ""),
            "readerLink": b.get("readerLink", ""),
            "deepLink": b.get("deepLink", ""),
            "readUpdateDate": to_date(b.get("readUpdateTime")),
            "updateDate": to_date(b.get("updateTime")),
            "finishReading": 1 if b.get("finishReading") == 1 else 0,
        }
        merge_progress_fields(entry, info)
        if not (pr and pr.get("ok")):
            entry["progressFetched"] = False
        books.append(entry)

    albums = []
    for a in raw_albums:
        ai = a.get("albumInfo") or {}
        extra = a.get("albumInfoExtra") or {}
        albums.append(
            {
                "albumId": str(ai.get("albumId", "")),
                "title": ai.get("name", ""),
                "author": ai.get("authorName", ""),
                "itemType": "album",
                "visibility": "public",
                "secret": 1 if extra.get("secret") == 1 else 0,
                "isTop": 1 if extra.get("isTop") == 1 else 0,
                "cover": ai.get("cover", ""),
                "trackCount": ai.get("trackCount"),
                "finishStatus": ai.get("finishStatus", ""),
                "intro": ai.get("intro", ""),
                "lastListenDate": to_date(extra.get("lectureReadUpdateTime")),
                "updateDate": to_date(ai.get("updateTime")),
            }
        )
    write_json(DATA_DIR / "books.json", {"total": len(books) + len(albums) + (1 if has_mp else 0), "books": books, "albums": albums, "mpEntry": has_mp})

    notebooks = fetch_notebooks()
    write_json(DATA_DIR / "notebooks_raw.json", notebooks)
    stats["counts"]["notebookBooks"] = len(notebooks["books"])
    stats["counts"]["notebookTotalNoteCount"] = notebooks["totalNoteCount"]

    note_books = notebooks["books"]
    if args.limit > 0:
        note_books = note_books[: args.limit]
    bm_results = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(fetch_bookmarks, str(nb["bookId"])): nb for nb in note_books}
        for fut in as_completed(futs):
            nb = futs[fut]
            bm_results[str(nb["bookId"])] = (nb, fut.result())

    title_map = {b["bookId"]: b["title"] for b in books}
    excerpts = []
    for bid, (nb, bm) in bm_results.items():
        if not bm.get("ok"):
            stats["errors"].append({"type": "bookmarks", "bookId": bid, "error": bm.get("error")})
        nb_title = (nb.get("book") or {}).get("title")
        if nb_title:
            title_map[bid] = nb_title
        excerpts.extend(build_excerpts(bid, bm, title_map))
    excerpts.sort(key=lambda x: x.get("createTime") or 0, reverse=True)
    write_json(DATA_DIR / "excerpts.json", {"total": len(excerpts), "excerpts": excerpts})
    stats["counts"]["excerpts"] = len(excerpts)
    stats["counts"]["excerptsChapterResolved"] = sum(1 for e in excerpts if e["chapterResolved"])
    stats["counts"]["excerptsWithDate"] = sum(1 for e in excerpts if e["createDate"])

    monthly = fetch_readdata("monthly")
    base_time = monthly.get("baseTime")
    total_sec = monthly.get("totalReadTime") or 0
    avg_sec = monthly.get("dayAverageReadTime") or 0
    compare = monthly.get("compare")
    monthly_view = {
        "periodStart": to_date(base_time),
        "generatedAt": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
        "totalReadTime": total_sec,
        "totalDuration": fmt_duration(total_sec),
        "dayAverageReadTime": avg_sec,
        "dayAverageDuration": fmt_duration(avg_sec),
        "compare": compare,
        "comparePercent": round(compare * 100, 1) if isinstance(compare, (int, float)) else None,
        "readDays": monthly.get("readDays"),
        "readStat": monthly.get("readStat") or [],
        "readLongest": [
            {
                "title": (x.get("book") or {}).get("title") or (x.get("albumInfo") or {}).get("name", ""),
                "author": (x.get("book") or {}).get("author") or (x.get("albumInfo") or {}).get("authorName", ""),
                "readTime": x.get("readTime"),
                "duration": fmt_duration(x.get("readTime")),
                "tags": x.get("tags") or [],
            }
            for x in (monthly.get("readLongest") or [])
        ],
        "preferCategory": [
            {
                "categoryTitle": c.get("categoryTitle"),
                "readingTime": c.get("readingTime"),
                "duration": fmt_duration(c.get("readingTime")),
                "readingCount": c.get("readingCount"),
            }
            for c in (monthly.get("preferCategory") or [])
            if (c.get("readingTime") or 0) > 0
        ],
        "preferCategoryWord": monthly.get("preferCategoryWord", ""),
        "shareInfo": {
            k: monthly.get("shareInfo", {}).get(k)
            for k in ("hadReadingCount", "finishReadingCount", "notesCount", "readingWordCount", "finishReadingWordCount")
        },
        "readTimes": {to_date(int(k)): v for k, v in (monthly.get("readTimes") or {}).items()},
    }
    write_json(DATA_DIR / "monthly.json", monthly_view)
    write_json(DATA_DIR / "monthly_raw.json", monthly)

    stats["finishedAt"] = datetime.now(TZ).isoformat()
    stats["elapsedSeconds"] = round((datetime.now(TZ) - started).total_seconds(), 1)
    stats["errorCount"] = len(stats["errors"])
    write_json(DATA_DIR / "sync_meta.json", stats)
    print(json.dumps({"counts": stats["counts"], "errorCount": stats["errorCount"], "errorsPreview": stats["errors"][:5], "elapsedSeconds": stats["elapsedSeconds"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
