#!/usr/bin/env python3
"""从唯一数据源 data/*.json 生成单文件静态站点 index.html（GitHub Pages 可直接托管）。

所有展示数字均由本脚本从同步数据计算，禁止在模板中手填统计值。
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
OUT = ROOT / "index.html"
# 摘录库按需加载：不内嵌进首屏 HTML，滚动到在读台/摘录流或触发互动时再取回
EXCERPTS_URL = "assets/excerpts.json"
EXCERPTS_OUT = ROOT / "assets" / "excerpts.json"
EXCERPTS_COLS = ["id", "bookId", "book", "chapter", "chapterResolved", "text", "date"]
# 首屏数据预算（字节）：防止以后又把几百 KB 摘录塞回内嵌 payload
FIRST_SCREEN_BUDGET = 200_000
# 访客痕迹：飞书公开表单（访客主动提交即写入站主 Base，无需暴露任何应用凭证）
FEISHU_FORM_URL = "https://mcnm2ne8m42j.feishu.cn/share/base/shrcnEOEJAdZWvbNFXwjHjgz3ee"
# 可选：若将来部署了受控中转服务，可用环境变量开启静默自动上报
TRACE_ENDPOINT = os.environ.get("MEIAN_TRACE_ENDPOINT", "").strip()


def load(name: str) -> dict:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def fmt_duration(seconds: float) -> str:
    sec = int(round(seconds))
    h, m = divmod(sec // 60, 60)
    if h:
        return f"{h}小时{m}分钟"
    if m:
        return f"{m}分钟"
    return f"{sec}秒"


def build_payload() -> dict:
    books_obj = load("books.json")
    ex_obj = load("excerpts.json")
    monthly = load("monthly.json")
    meta = load("sync_meta.json")
    # 站主决定：个人导入的书籍（bookId 以 CB_ 开头，均为 secret=1）不进入公开站点
    all_books = books_obj["books"]
    all_excerpts = ex_obj["excerpts"]
    books = [b for b in all_books if not str(b["bookId"]).startswith("CB_")]
    albums = books_obj["albums"]
    excerpts = [x for x in all_excerpts if not str(x["bookId"]).startswith("CB_")]
    excluded_books = len(all_books) - len(books)
    excluded_excerpts = len(all_excerpts) - len(excerpts)

    ex_count: dict[str, int] = Counter(x["bookId"] for x in excerpts)
    total_seconds = sum(b.get("readingSeconds") or 0 for b in books)
    total_excerpts = len(excerpts)

    # 书目统一为展示记录（含有声书与文章收藏入口）
    catalog = []
    for b in books:
        p = b.get("progress")
        if p is None:
            state = "未知"
        elif p == 100 or b.get("finishReading") == 1:
            state = "读完"
        elif p == 0:
            state = "未读"
        else:
            state = "在读"
        catalog.append({
            "id": b["bookId"],
            "title": b["title"],
            "author": b.get("author", ""),
            "category": b.get("category") or "未分类",
            "type": "电子书",
            "progress": p,
            "state": state,
            "readingSeconds": b.get("readingSeconds") or 0,
            "readingDuration": fmt_duration(b.get("readingSeconds") or 0),
            "excerptCount": ex_count.get(b["bookId"], 0),
            "startDate": b.get("startReadingDate") or "",
            "finishDate": b.get("finishDate") or "",
            "readDate": b.get("readUpdateDate") or "",
            "link": b.get("readerLink") or "",
            "visibility": b.get("visibility", "public"),
        })
    for a in albums:
        catalog.append({
            "id": a["albumId"],
            "title": a["title"],
            "author": a.get("author", ""),
            "category": "有声书",
            "type": "有声书",
            "progress": None,
            "state": "有声书",
            "readingSeconds": 0,
            "readingDuration": "—",
            "excerptCount": ex_count.get(a["albumId"], 0),
            "startDate": "",
            "finishDate": "",
            "readDate": a.get("lastListenDate") or "",
            "link": "",
            "visibility": a.get("visibility", "public"),
        })
    if books_obj.get("mpEntry"):
        catalog.append({
            "id": "mp-entry", "title": "文章收藏", "author": "", "category": "文章收藏",
            "type": "文章收藏", "progress": None, "state": "收藏入口", "readingSeconds": 0,
            "readingDuration": "—", "excerptCount": 0, "startDate": "", "finishDate": "",
            "readDate": "", "link": "", "visibility": "public",
        })

    # 摘录（前端只负责筛选与渲染）
    ex_rows = [{
        "id": x["excerptId"],
        "bookId": x["bookId"],
        "book": x.get("bookTitle") or "未知书名",
        "chapter": x.get("chapterTitle") or "章节位置未返回",
        "chapterResolved": bool(x.get("chapterResolved")),
        "text": x["markText"],
        "date": x.get("createDate") or "",
    } for x in excerpts]

    # 统计派生值（前端直接展示，不做二次统计口径）
    state_dist = Counter(c["state"] for c in catalog)
    cat_dist = Counter(c["category"] for c in catalog if c["type"] == "电子书")
    month_key = str(monthly["periodStart"])[:7]
    days = []
    start = date.fromisoformat(monthly["periodStart"])
    year, mon = start.year, start.month
    end_day = date.fromisoformat(monthly["generatedAt"][:10])
    d = start
    while d <= end_day:
        days.append({"date": d.isoformat(), "seconds": monthly["readTimes"].get(d.isoformat(), 0)})
        d += timedelta(days=1)
    # 补齐到当月自然天数（未到的日子留空）
    if mon == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, mon + 1, 1)
    total_days = (next_month - start).days
    for i in range(len(days), total_days):
        days.append({"date": (start + timedelta(days=i)).isoformat(), "seconds": None})

    share = monthly.get("shareInfo") or {}
    stats = {s["stat"]: s["counts"] for s in monthly.get("readStat", [])}
    # 本月读得最久 TOP5：排除个人导入文档（标题含 .pdf/.epub/.txt 等或不在公开书目中）
    public_titles = {c["title"] for c in catalog}
    def public_book_title(t: str) -> bool:
        return t in public_titles and not re.search(r"\.(pdf|epub|txt|md|docx?)$", t, re.I)
    top_books = [{
        "title": x["title"], "author": x.get("author", ""),
        "duration": x.get("duration") or fmt_duration(x["readTime"]),
        "seconds": x["readTime"],
    } for x in monthly.get("readLongest", []) if public_book_title(x["title"])][:5]

    # 本月摘录精选：按当月日期取前若干条，优先来自本月读得最久的书
    month_ex = [x for x in ex_rows if x["date"].startswith(month_key)]
    top_titles = {x["title"] for x in top_books}
    featured = sorted(month_ex, key=lambda x: (x["book"] in top_titles, x["date"]), reverse=True)[:6]

    year_counts = Counter(x["date"][:4] for x in ex_rows if x["date"])

    return {
        "traceEndpoint": TRACE_ENDPOINT,
        "feishuFormUrl": FEISHU_FORM_URL,
        "excerptsUrl": EXCERPTS_URL,
        "yearCounts": dict(sorted(year_counts.items(), reverse=True)),
        "meta": {
            "generatedAt": meta["finishedAt"][:16].replace("T", " "),
            "shelfTotal": len(catalog),
            "totalDuration": fmt_duration(total_seconds),
            "totalSeconds": int(total_seconds),
            "totalExcerpts": total_excerpts,
            "chapterResolved": sum(1 for x in excerpts if x["chapterResolved"]),
            "monthKey": month_key,
            "excludedBooks": excluded_books,
            "excludedExcerpts": excluded_excerpts,
        },
        "catalog": catalog,
        "excerpts": ex_rows,
        "stateDist": dict(state_dist),
        "categoryDist": cat_dist.most_common(14),
        "monthly": {
            "month": month_key,
            "totalDuration": monthly["totalDuration"],
            "totalReadTime": monthly["totalReadTime"],
            "dayAverageDuration": monthly["dayAverageDuration"],
            "comparePercent": round(monthly["comparePercent"], 1),
            "readDays": monthly["readDays"],
            "readBooks": stats.get("读过", ""),
            "finishedBooks": stats.get("读完", ""),
            "notesCount": share.get("notesCount", 0),
            "wordCount": share.get("readingWordCount", 0),
            "preferCategoryWord": monthly.get("preferCategoryWord", ""),
            "preferCategory": [
                {"title": c["categoryTitle"], "duration": c["duration"],
                 "seconds": c["readingTime"], "count": c["readingCount"]}
                for c in monthly.get("preferCategory", []) if c.get("readingTime", 0) > 0
            ],
            "days": days,
            "topBooks": top_books,
            "featuredExcerpts": featured,
        },
    }


CSS = r"""
:root{
  --paper:#f2ede3; --paper-2:#faf7f0; --ink:#26221c; --ink-soft:#5d564b;
  --ink-faint:#938b7d; --line:rgba(38,34,28,.14); --line-strong:rgba(38,34,28,.32);
  --accent:#8c3b2c; --accent-soft:rgba(140,59,44,.07);
  --serif:"Songti SC","Noto Serif SC","Source Han Serif SC","STSong",Georgia,serif;
  --sans:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",system-ui,sans-serif;
  --mono:ui-monospace,"SFMono-Regular",Consolas,"Liberation Mono",monospace;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth;max-width:100%}
/* 防横向溢出：任何列/卡片不得被大号数字或长标题撑破 */
body{max-width:100%;overflow-x:clip}
h1,h2,h3,p,.note,.u,.v,.metric,.card,.panel-head{min-width:0;overflow-wrap:anywhere}
canvas,blockquote,textarea,input,select{max-width:100%}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
/* 宣纸底：极淡纤维噪点 + 暖色渐变，无外部图片依赖 */
body{margin:0;color:var(--ink);font-family:var(--sans);
  font-size:14px;line-height:1.7;-webkit-font-smoothing:antialiased;
  background-color:var(--paper);
  background-image:
    radial-gradient(ellipse at 18% 0%,rgba(255,252,244,.65),transparent 55%),
    radial-gradient(ellipse at 88% 100%,rgba(214,201,178,.22),transparent 60%),
    url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='220' height='220'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.82' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix type='saturate' values='0'/%3E%3C/filter%3E%3Crect width='220' height='220' filter='url(%23n)' opacity='0.045'/%3E%3C/svg%3E");
}
/* 左页边装订细线（宽屏可见） */
body::before{content:"";position:fixed;left:0;top:0;bottom:0;width:22px;pointer-events:none;z-index:30;
  background:linear-gradient(90deg,rgba(38,34,28,.06),rgba(255,255,255,.18) 38%,transparent);
  border-right:.5px solid var(--line)}
a{color:inherit;text-decoration:none;border-bottom:.5px solid var(--line-strong);transition:color .2s,border-color .2s}
a:hover{color:var(--accent);border-color:var(--accent)}
.wrap{max-width:1120px;margin:0 auto;padding:0 34px}
header{position:sticky;top:0;z-index:20;background:rgba(242,237,227,.82);
  backdrop-filter:blur(20px) saturate(160%);-webkit-backdrop-filter:blur(20px) saturate(160%);
  border-bottom:1px solid var(--line-strong);box-shadow:0 2px 0 rgba(255,253,248,.55)}
.head-in{display:flex;align-items:center;justify-content:space-between;height:64px}
.brand{font-family:var(--serif);font-size:18px;letter-spacing:.06em;font-weight:600;
  display:inline-flex;flex-direction:column;justify-content:center;min-height:44px;border-bottom:0;text-decoration:none}
.brand small{display:block;font-family:var(--mono);font-size:10px;color:var(--ink-faint);letter-spacing:.12em;font-weight:400}
nav{display:flex;gap:26px;font-size:13px;flex-wrap:wrap}
nav a{border:0;display:inline-flex;align-items:center;min-height:44px;padding:0 2px;color:var(--ink-soft);
  border-bottom:1px solid transparent;transition:color .2s,border-color .2s}
nav a.active,nav a:hover{color:var(--accent);border-bottom:1px solid var(--accent)}
section{padding:52px 0;border-bottom:.5px solid var(--line);transition:padding .38s cubic-bezier(.32,.72,0,1);scroll-margin-top:76px}
section:last-of-type{border-bottom:0}
section.collapsed{padding:24px 0}
/* 章节收起/展开：胶囊控件 + 44px 触控热区（HIG） */
.sec-bar{display:flex;align-items:center;justify-content:space-between;gap:16px;min-height:44px}
.sec-toggle{display:inline-flex;align-items:center;gap:8px;min-height:44px;padding:0 16px;
  border:.5px solid var(--line-strong);border-radius:999px;background:rgba(255,253,248,.55);
  color:var(--ink-soft);font-family:var(--sans);font-size:11px;cursor:pointer;
  transition:transform .3s cubic-bezier(.32,.72,0,1),background .3s,border-color .3s,color .3s}
.sec-toggle:hover{border-color:var(--accent);color:var(--accent);background:var(--accent-soft)}
.sec-toggle .chev{width:7px;height:7px;border-right:1px solid currentColor;border-bottom:1px solid currentColor;
  transform:rotate(45deg) translate(-1px,-1px);transition:transform .3s cubic-bezier(.32,.72,0,1)}
section.collapsed .sec-toggle .chev{transform:rotate(-45deg) translate(-1px,-1px)}
.sec-body{transition:opacity .28s ease,transform .28s cubic-bezier(.32,.72,0,1)}
.sec-body[hidden]{display:none}
section.collapsed .sec-body{opacity:0;transform:translateY(-6px)}
section.collapsed h2,section.collapsed h1{font-size:20px;margin:6px 0 0}
/* 访客翻到的随机书页片段 */
.flip-passage{margin-top:14px;border-top:.5px solid var(--line-strong);padding:14px 16px 12px;
  background:rgba(255,253,248,.72);box-shadow:inset 0 0 22px rgba(214,201,178,.14);
  animation:passage-in .42s cubic-bezier(.32,.72,0,1)}
@keyframes passage-in{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.flip-passage .p-coord{font-family:var(--mono);font-size:10px;color:var(--ink-faint);
  display:flex;justify-content:space-between;gap:10px;margin-bottom:10px}
.flip-passage .p-quote{font-family:var(--serif);font-size:15px;line-height:2;letter-spacing:.02em;
  color:var(--ink);margin:0 0 8px;white-space:pre-wrap;word-break:break-word}
.flip-passage .p-foot{display:flex;justify-content:space-between;align-items:center;gap:10px;
  font-family:var(--mono);font-size:10px;color:var(--ink-faint)}
.flip-passage .p-again{border:0;background:none;color:var(--accent);cursor:pointer;
  font-family:var(--mono);font-size:10px;padding:4px 14px;min-height:44px}
.book-page.focus-highlight{animation:focus-pulse 1.5s ease-out}
@keyframes focus-pulse{0%,100%{box-shadow:2px 3px 0 rgba(38,34,28,.05)}30%{box-shadow:0 0 0 3px rgba(143,59,46,.22),0 0 26px rgba(143,59,46,.14)}}
.trace-panel{background:rgba(255,253,248,.6);border:.5px solid var(--line-strong);padding:22px 24px}
.trace-panel .row{display:flex;flex-wrap:wrap;gap:10px;margin-top:14px;align-items:center}
.trace-list{list-style:none;padding:0;margin:16px 0 0;max-height:220px;overflow:auto}
.trace-list li{font-family:var(--mono);font-size:10px;color:var(--ink-soft);padding:7px 0;border-top:.5px solid var(--line)}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms!important;
  transition-duration:.01ms!important;scroll-behavior:auto!important}}
.eyebrow{font-family:var(--mono);font-size:10px;letter-spacing:.18em;color:var(--ink-faint);text-transform:uppercase}
.page-head{display:flex;justify-content:space-between;align-items:flex-start}
/* 印章固定在章节左侧，与右侧「收起」控件拉开距离，不再抢位 */
.seal{font-family:var(--serif);font-size:10px;line-height:1.15;letter-spacing:.14em;color:var(--accent);
  border:1px solid var(--accent);padding:5px 3px;writing-mode:vertical-rl;
  transform:rotate(-2deg);opacity:.72;user-select:none;flex:none}
h1{font-family:var(--serif);font-size:clamp(26px,4.4vw,44px);line-height:1.28;letter-spacing:.02em;font-weight:600;margin:18px 0 12px}
h2{font-family:var(--serif);font-size:clamp(21px,2.6vw,26px);font-weight:600;margin:10px 0 6px;letter-spacing:.03em}
h3{font-family:var(--serif);font-size:17px;font-weight:600;margin:0 0 6px}
.lead{color:var(--ink-soft);max-width:660px;margin:0 0 34px}
/* 叙事动线：先读了什么 → 翻到一句原文 → 留下一句自己的话 */
.story-path{display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px;margin:-10px 0 30px;
  font-family:var(--serif);font-size:13px;color:var(--ink-soft)}
.story-path .story-link{display:inline-flex;align-items:center;min-height:44px;padding:0 2px;border:0;border-bottom:.5px solid var(--accent);background:none;font-family:var(--serif);font-size:13px;color:var(--ink);cursor:pointer}
.story-path .story-link:hover{color:var(--accent)}
.story-path .story-link:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.story-path .sep{font-family:var(--mono);color:var(--ink-faint);font-size:11px}
.num{font-family:var(--mono);font-variant-numeric:tabular-nums}
.rule{height:.5px;background:var(--line);margin:34px 0}
.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:0;border-top:.5px solid var(--line-strong);border-bottom:.5px solid var(--line-strong)}
.metrics-3{grid-template-columns:repeat(3,minmax(0,1fr))}
.metric{padding:22px 16px 20px 0;border-right:.5px solid var(--line);min-width:0}
.metric:last-child{border-right:0}
.metric .k{font-size:11px;color:var(--ink-faint);letter-spacing:.08em}
.metric .v{font-family:var(--mono);font-size:clamp(19px,2.8vw,30px);letter-spacing:-.02em;margin:6px 0 2px;
  overflow-wrap:anywhere;line-height:1.25}
.metric .u{font-size:11px;color:var(--ink-soft);line-height:1.5}
.panel-head{display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;gap:6px 14px;margin-bottom:18px}
.panel-head .note{font-size:11px;color:var(--ink-faint);font-family:var(--mono);min-width:0;overflow-wrap:anywhere}
/* 页脚数据说明：审计口径下沉，不占开场呼吸感 */
.data-note{margin-top:18px;border-top:.5px solid var(--line);padding-top:14px}
.data-note summary{min-height:44px;display:flex;align-items:center;cursor:pointer;color:var(--ink-soft);font-family:var(--mono);font-size:10px;letter-spacing:.06em}
.data-note summary:hover{color:var(--accent)}
.data-note p{margin:0 0 8px;max-width:900px;line-height:1.9}
.grid-2{display:grid;grid-template-columns:1.35fr 1fr;gap:48px}
.calendar{display:grid;grid-template-columns:repeat(7,1fr);gap:5px}
.cal-h{font-family:var(--mono);font-size:10px;color:var(--ink-faint);text-align:center;padding-bottom:4px}
.cal-cell{aspect-ratio:1;min-height:40px;border:.5px solid var(--line);display:flex;
  flex-direction:column;justify-content:space-between;padding:4px 5px;background:var(--paper-2)}
button.cal-cell{appearance:none;-webkit-appearance:none;font:inherit;color:inherit;cursor:pointer;
  text-align:left;transition:box-shadow .18s,border-color .18s}
button.cal-cell:hover{border-color:var(--accent)}
button.cal-cell[aria-pressed="true"]{box-shadow:inset 0 0 0 2px var(--accent);border-color:var(--accent)}
button.cal-cell:disabled{cursor:default;opacity:.5}
.cal-cell.blank{border:0;background:transparent}
.cal-cell .d{font-family:var(--mono);font-size:10px;color:var(--ink-faint)}
.cal-cell .m{font-family:var(--mono);font-size:9px;color:var(--ink-faint)}
.cal-detail{min-height:24px;margin-top:10px;font-family:var(--serif);font-size:13px;color:var(--ink-soft)}
.cal-detail strong{font-family:var(--mono);font-weight:500;color:var(--accent);font-size:12px}
.l0{background:var(--paper-2)}.l1{background:#eae5d9}.l2{background:#d9cfbb}.l3{background:#c6b394}.l4{background:var(--accent);color:#fff}
.l4 .d,.l4 .m{color:rgba(255,255,255,.85)}
.legend{display:flex;gap:14px;align-items:center;margin-top:12px;font-family:var(--mono);font-size:10px;color:var(--ink-faint)}
.legend i{display:inline-block;width:10px;height:10px;border:.5px solid var(--line);margin-right:4px;vertical-align:-1px}
.bar-row{margin-bottom:16px}
/* 看板柱条可点：整行 44px 热区，点了跳到书架并应用对应筛选 */
.bar-btn{display:block;width:100%;background:none;border:0;padding:0;min-height:44px;font:inherit;
  color:inherit;text-align:left;cursor:pointer}
.bar-btn .bar-top{transition:color .2s}
.bar-btn:hover .bar-top,.bar-btn:hover .r{color:var(--accent)}
.bar-btn:hover .bar-fill{background:var(--accent)}
.bar-top{display:flex;justify-content:space-between;font-size:12px;margin-bottom:5px}
.bar-top .r{font-family:var(--mono);color:var(--ink-soft);font-size:11px}
.bar-track{height:5px;background:rgba(32,30,26,.07);position:relative}
.bar-fill{height:100%;background:var(--ink);position:relative}
.bar-fill.accent{background:var(--accent)}
.ticks{display:flex;gap:3px;align-items:center}
.tick{width:7px;height:12px;border:.5px solid var(--line-strong);background:transparent}
.tick.on{background:var(--ink)}
.tick.on.high{background:var(--accent)}
.toolbar{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:22px 0 26px;
  border-top:.5px solid var(--line);border-bottom:.5px solid var(--line);padding:14px 0}
input,select{background:var(--paper-2);border:.5px solid var(--line-strong);color:var(--ink);
  padding:7px 10px;min-height:44px;font-family:var(--sans);font-size:12px;outline:none;border-radius:0}
input:focus,select:focus{border-color:var(--accent)}
input[type=search]{min-width:180px;flex:0 1 220px}
#e-book{flex:0 1 232px;max-width:260px;min-width:0}
.cards{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1px;background:var(--line)}
.card{background:var(--paper-2);display:flex;min-width:0}
/* 整张卡是一个按钮：远离 30×13px 的小链接，44px 以上热区 + 键盘可达，点开书页抽屉 */
.card-open{display:flex;flex-direction:column;width:100%;min-height:158px;padding:18px 18px 16px;
  background:transparent;border:0;font:inherit;color:inherit;text-align:left;cursor:pointer;transition:background .2s}
.card-open:hover{background:rgba(140,59,44,.04)}
.card-open:hover .title{color:var(--accent)}
.card-open:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.card .top{display:flex;justify-content:space-between;font-family:var(--mono);font-size:10px;color:var(--ink-faint);margin-bottom:8px}
.card .title{font-family:var(--serif);font-size:15px;line-height:1.45;margin-bottom:4px;transition:color .2s}
.card .meta{font-size:11px;color:var(--ink-soft);margin-bottom:12px}
.card .foot{margin-top:auto;display:flex;justify-content:space-between;align-items:center;gap:8px;font-family:var(--mono);font-size:10px;color:var(--ink-faint)}
/* 摘录纸页：右侧竖排引文，左侧坐标与读者批注 */
.excerpts{display:grid;grid-template-columns:1fr;gap:0}
.excerpt{display:grid;grid-template-columns:minmax(170px,1fr) auto;
  grid-template-rows:auto 1fr auto;column-gap:36px;
  padding:28px 10px 24px 0;border-top:.5px solid var(--line-strong);
  background:linear-gradient(180deg,rgba(255,253,248,.45),transparent 72%)}
.excerpt .coord{grid-column:1;grid-row:1;display:flex;flex-direction:column;gap:3px;align-items:flex-start;
  font-family:var(--mono);font-size:10px;color:var(--ink-faint)}
.excerpt blockquote{grid-column:2;grid-row:1 / span 3;
  writing-mode:vertical-rl;text-orientation:mixed;font-feature-settings:"vert" 1,"vrt2" 1;
  font-family:var(--serif);font-size:17px;line-height:2.2;letter-spacing:.1em;
  margin:0;padding:6px 14px;max-height:360px;min-height:210px;overflow:auto;
  border-right:.5px solid var(--line-strong);border-left:.5px solid var(--line);
  background:rgba(255,253,247,.55);scrollbar-width:thin;scrollbar-color:var(--line-strong) transparent}
.excerpt blockquote::first-letter{color:var(--accent)}
.excerpt .src-row{grid-column:1;grid-row:2;align-self:end;display:flex;align-items:center;
  justify-content:space-between;gap:4px 10px;flex-wrap:wrap;margin:18px 0 8px}
/* 摘录出处可点：打开这本书的书页抽屉；旁边是「分享这一句」深链 */
.src-btn{display:inline-flex;align-items:center;min-height:44px;border:0;background:none;padding:0;
  font:inherit;font-size:12px;line-height:1.5;color:var(--ink-soft);text-align:left;cursor:pointer;transition:color .2s}
.src-btn:hover{color:var(--accent)}
.ex-share-btn{display:inline-flex;align-items:center;min-height:44px;border:0;background:none;padding:0 2px;
  font-family:var(--mono);font-size:10px;color:var(--ink-faint);cursor:pointer;border-bottom:.5px solid transparent;
  transition:color .2s,border-color .2s}
.ex-share-btn:hover{color:var(--accent);border-bottom-color:var(--accent)}
.visitor-line{grid-column:1;grid-row:3;border-top:.5px dashed var(--line-strong);padding-top:8px;font-size:11px;color:var(--ink-faint);
  display:flex;justify-content:space-between;gap:10px}
.visitor-line textarea{flex:1;background:transparent;border:0;resize:vertical;min-height:26px;font-size:11px;
  font-family:var(--sans);color:var(--ink);outline:none;padding:0}
/* 来访者可切换为横排阅读 */
body.layout-h .excerpt{grid-template-columns:1fr;grid-template-rows:auto auto auto auto}
body.layout-h .excerpt blockquote{grid-column:1;grid-row:2;writing-mode:horizontal-tb;max-height:none;min-height:0;
  border:0;background:none;padding:0;margin:14px 0;font-size:16px;line-height:2;letter-spacing:.02em}
body.layout-h .excerpt .src-row{grid-column:1;grid-row:3;margin:0 0 10px}
body.layout-h .visitor-line{grid-column:1;grid-row:4}
#month-featured .excerpt blockquote{max-height:260px;min-height:170px;font-size:16px}
.btn{background:transparent;border:.5px solid var(--line-strong);color:var(--ink);padding:9px 18px;
  min-height:44px;font-size:12px;cursor:pointer;font-family:var(--sans);transition:all .2s}
.btn:hover{border-color:var(--accent);color:var(--accent)}
.btn:focus-visible,.act:focus-visible,.sec-toggle:focus-visible,nav a:focus-visible,summary:focus-visible,
input:focus-visible,select:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
/* P2：统一焦点框 + 按钮按下态（只动 transform，不触发重排） */
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.btn:active,.act:active,.sec-toggle:active,.dl-btn:active,.year-chip:active,.link-btn:active,
.retry-btn:active,.p-again:active,.top-open:active,.cal-cell:not(.blank):active,.bar-btn:active,
.src-btn:active,.ex-share-btn:active,.slip .del:active{transform:translateY(1px)}
.card-open:active{background:rgba(140,59,44,.07)}
.center{text-align:center;margin-top:28px}
.monthly-layout{display:grid;grid-template-columns:1fr 1fr;gap:48px}
.top-list{list-style:none;padding:0;margin:0}
.top-list li{display:flex;justify-content:space-between;padding:9px 0;border-bottom:.5px solid var(--line);font-size:13px}
.top-list .n{font-family:var(--mono);font-size:11px;color:var(--ink-soft)}
/* TOP5 可点：打开书页抽屉 */
.top-open{display:flex;justify-content:space-between;align-items:center;gap:10px;width:100%;min-height:44px;
  background:none;border:0;padding:0;font:inherit;color:inherit;text-align:left;cursor:pointer;transition:color .2s}
.top-open:hover{color:var(--accent)}
.top-open:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.note-box{background:var(--accent-soft);border-left:2px solid var(--accent);padding:20px 22px;margin:26px 0}
.note-box .eyebrow{color:var(--accent)}
.note-box p{font-family:var(--serif);font-size:15px;line-height:2;margin:10px 0 0}
.blank-area{border:.5px solid var(--line);background:rgba(255,253,248,.5);padding:18px 20px;margin-top:18px;
  box-shadow:inset 0 0 24px rgba(214,201,178,.16)}
.blank-area textarea{width:100%;min-height:120px;background-image:repeating-linear-gradient(transparent,transparent 29px,var(--line) 29px,var(--line) 30px);
  border:0;resize:vertical;font-family:var(--serif);font-size:14px;line-height:30px;color:var(--ink);outline:none}
.btn-toggle{padding:6px 12px;font-size:11px}
.btn-primary{background:var(--accent);color:#fff;border:.5px solid var(--accent)}
.btn-primary:hover{background:#7a3024;color:#fff;border-color:#7a3024}
.trace-link{color:var(--accent);text-decoration:none;border-bottom:.5px solid var(--accent)}
.trace-link:hover{opacity:.8}
/* 03 在读催读台：书脊 + 纸页 + 翻页动效 + 小纸条 */
.reading-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:24px 28px}
.book-page{display:grid;grid-template-columns:44px 1fr;background:rgba(255,253,248,.56);
  border:.5px solid var(--line-strong);box-shadow:2px 3px 0 rgba(38,34,28,.05),inset 0 0 28px rgba(214,201,178,.14);
  position:relative;min-height:214px;perspective:1200px}
.book-spine{border-right:.5px solid var(--line-strong);background:linear-gradient(90deg,rgba(38,34,28,.07),rgba(255,253,248,.35));
  display:flex;align-items:center;justify-content:center;padding:10px 0;position:relative}
.book-spine::after{content:"";position:absolute;top:14px;bottom:14px;right:4px;border-right:.5px dashed var(--line)}
.spine-title{writing-mode:vertical-rl;font-family:var(--serif);font-size:12px;letter-spacing:.14em;
  color:var(--ink-soft);max-height:168px;overflow:hidden;white-space:nowrap}
.book-leaf{padding:18px 20px 16px;position:relative;overflow:hidden;transform-origin:left center}
.book-leaf.flipping{animation:leaf-turn .72s cubic-bezier(.22,.61,.36,1)}
@keyframes leaf-turn{0%{transform:rotateY(0);opacity:1}48%{transform:rotateY(-84deg);opacity:.55}100%{transform:rotateY(0);opacity:1}}
.book-meta{font-family:var(--mono);font-size:10px;color:var(--ink-faint);display:flex;justify-content:space-between;margin-bottom:8px}
.book-title{font-family:var(--serif);font-size:16px;line-height:1.5;margin:0 0 4px}
.book-title-btn{background:none;border:0;padding:0;font:inherit;color:inherit;text-align:left;
  cursor:pointer;min-height:44px;display:inline-flex;align-items:center;transition:color .2s}
.book-title-btn:hover{color:var(--accent)}
.book-author{font-size:11px;color:var(--ink-soft);margin-bottom:12px}
.book-progress{display:flex;align-items:center;gap:10px;margin-bottom:12px}
.book-progress .ticks{flex:1}
.book-progress .pct{font-family:var(--mono);font-size:11px;color:var(--accent)}
.book-actions{display:flex;flex-wrap:wrap;gap:7px;margin-top:12px}
.act{font-size:11px;padding:6px 12px;min-height:44px;border:.5px solid var(--line-strong);background:transparent;color:var(--ink);
  cursor:pointer;transition:all .2s;font-family:var(--sans)}
.act:hover{border-color:var(--accent);color:var(--accent);background:var(--accent-soft)}
.act.primary{border-color:var(--accent);color:var(--accent)}
.flip-msg{font-family:var(--serif);font-size:12px;color:var(--accent);margin-top:8px;min-height:20px}
.flip-count{font-family:var(--mono);font-size:10px;color:var(--ink-faint);margin-top:2px}
/* 夹在书里的纸条 */
.slip{background:#f6e9c9;border:.5px solid rgba(140,110,60,.35);padding:10px 12px;margin-top:10px;
  box-shadow:1px 2px 0 rgba(38,34,28,.07);position:relative;transform:rotate(-.5deg)}
.slip:nth-child(even){transform:rotate(.6deg)}
.slip::before{content:"";position:absolute;top:-5px;left:50%;transform:translateX(-50%);
  width:34px;height:10px;background:rgba(140,59,44,.14);border:.5px solid rgba(140,59,44,.2)}
.slip .txt{font-family:var(--serif);font-size:13px;line-height:1.8;white-space:pre-wrap;word-break:break-word}
.slip .foot{display:flex;justify-content:space-between;font-family:var(--mono);font-size:9px;color:#8a7c62;margin-top:6px}
.slip .del{border:0;background:none;color:#8a7c62;cursor:pointer;font-size:10px;padding:10px 0;min-height:44px}
.slip-form{margin-top:10px;display:none}
.slip-form.open{display:block}
.slip-form textarea{width:100%;min-height:62px;background:#f9efd6;border:.5px solid rgba(140,110,60,.4);
  font-family:var(--serif);font-size:13px;line-height:1.7;padding:8px 10px;color:var(--ink);outline:none;resize:vertical}
.slip-form .row{display:flex;gap:8px;justify-content:flex-end;margin-top:6px}
/* 弹层统一走原生 <dialog>：焦点圈定、Esc 关闭、背景锁定由浏览器负责 */
html.dialog-open{overflow:hidden}
dialog{border:0;color:var(--ink)}
dialog.modal,dialog.note-dialog{position:fixed;inset:0;margin:0;padding:24px;width:100vw;height:100vh;
  max-width:100vw;max-height:100vh;background:transparent;overflow:auto}
dialog.modal::backdrop,dialog.note-dialog::backdrop{background:rgba(32,28,22,.58);backdrop-filter:blur(3px)}
dialog.modal[open],dialog.note-dialog[open]{display:flex;align-items:center;justify-content:center}
.modal-in{background:var(--paper-2);border:.5px solid var(--line-strong);max-width:960px;width:100%;
  max-height:92vh;display:grid;grid-template-columns:1fr 340px;overflow:hidden;box-shadow:0 18px 60px rgba(24,20,14,.28)}
.modal-head{grid-column:1 / -1;display:flex;justify-content:space-between;align-items:center;
  padding:14px 20px;border-bottom:.5px solid var(--line-strong);font-family:var(--serif);font-size:15px}
.modal-head button{border:0;background:none;font-size:20px;cursor:pointer;color:var(--ink-soft);line-height:1;
  min-width:44px;min-height:44px}
.modal-head button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.modal-pick{padding:16px 18px;overflow:auto;max-height:calc(92vh - 56px)}
.modal-pick .hint{font-size:11px;color:var(--ink-faint);margin-bottom:12px}
/* 摘录选项是真正的 <button>：键盘可达、有 aria-pressed 选中态、有焦点框 */
.pick-item{display:block;width:100%;text-align:left;background:transparent;border:0;
  border-top:.5px solid var(--line);padding:11px 8px;cursor:pointer;transition:background .15s;font:inherit;color:inherit}
.pick-item:hover,.pick-item.sel,.pick-item[aria-pressed="true"]{background:var(--accent-soft)}
.pick-item:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.pick-item .p-txt{font-family:var(--serif);font-size:13px;line-height:1.7;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.pick-item .p-meta{display:block;font-family:var(--mono);font-size:10px;color:var(--ink-faint);margin-top:5px}
.modal-preview{padding:18px;border-left:.5px solid var(--line);display:flex;flex-direction:column;align-items:center;gap:14px;overflow:auto}
#ex-canvas{display:none}
/* 预览用 <img>：手机才能长按保存，也能交给系统分享 */
#ex-preview{display:block;width:100%;max-width:280px;height:auto;aspect-ratio:3/4;
  border:.5px solid var(--line-strong);box-shadow:2px 4px 14px rgba(38,34,28,.14);background:var(--paper)}
#ex-preview[hidden]{display:none}
.preview-actions{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;align-items:center}
.dl-btn{background:var(--accent);color:#fff;border:0;padding:10px 18px;min-height:44px;font-size:12px;cursor:pointer;font-family:var(--sans)}
.dl-btn:hover{opacity:.9}
.dl-btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.dl-tip{font-family:var(--mono);font-size:10px;color:var(--ink-faint);text-align:center;line-height:1.7}
/* 书页抽屉：从右侧滑出 */
dialog.drawer{position:fixed;inset:0 0 0 auto;margin:0;padding:0;width:min(460px,100%);max-width:100%;
  height:100%;height:100dvh;max-height:100%;background:var(--paper-2);border-left:.5px solid var(--line-strong);
  box-shadow:-14px 0 44px rgba(24,20,14,.16);overflow:hidden}
dialog.drawer::backdrop{background:rgba(32,28,22,.38);backdrop-filter:blur(2px)}
dialog.drawer[open]{display:flex;flex-direction:column;animation:drawer-in .3s cubic-bezier(.32,.72,0,1)}
@keyframes drawer-in{from{transform:translateX(26px);opacity:.4}to{transform:none;opacity:1}}
.drawer-head{display:flex;align-items:center;justify-content:space-between;padding:10px 12px 8px 22px;
  border-bottom:.5px solid var(--line-strong);background:rgba(255,253,248,.6);flex:none}
.drawer-close{border:0;background:none;font-size:22px;line-height:1;min-width:44px;min-height:44px;cursor:pointer;color:var(--ink-soft)}
.drawer-close:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.drawer-body{padding:18px 22px 34px;overflow:auto;flex:1;overscroll-behavior:contain;min-width:0}
.bd-title{font-family:var(--serif);font-size:22px;line-height:1.4;margin:0 0 6px;overflow-wrap:anywhere}
.bd-author{font-size:12px;color:var(--ink-soft);margin-bottom:14px;line-height:1.7}
.bd-progress{display:flex;align-items:center;gap:10px;margin-bottom:14px}
.bd-progress .ticks{flex:0 0 auto}
.bd-progress .pct{font-family:var(--mono);font-size:12px;color:var(--accent);margin-left:auto}
.bd-facts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1px;margin:0 0 16px;
  background:var(--line);border:.5px solid var(--line)}
.bd-facts div{background:var(--paper-2);padding:9px 11px;min-width:0}
.bd-facts dt{font-size:10px;color:var(--ink-faint);font-family:var(--mono);letter-spacing:.06em;margin:0}
.bd-facts dd{margin:2px 0 0;font-size:12px;font-family:var(--mono);overflow-wrap:anywhere}
.bd-actions{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:8px}
a.btn{display:inline-flex;align-items:center;justify-content:center;text-decoration:none}
.bd-status{font-size:11px;color:var(--ink-soft);min-height:20px;margin-bottom:10px;line-height:1.7;overflow-wrap:anywhere}
.bd-subhead{display:flex;justify-content:space-between;align-items:center;gap:10px;
  border-top:.5px solid var(--line-strong);padding-top:8px;margin-top:10px;
  font-family:var(--mono);font-size:10px;color:var(--ink-faint);letter-spacing:.06em}
.bd-more{border:0;background:none;padding:0;min-height:44px;font-family:var(--mono);font-size:10px;color:var(--accent);cursor:pointer}
.bd-more:hover{text-decoration:underline}
.bd-ex{border-top:.5px solid var(--line);padding:14px 0}
.bd-ex .p-meta{font-family:var(--mono);font-size:10px;color:var(--ink-faint);margin-bottom:5px}
.bd-ex blockquote{margin:0;font-family:var(--serif);font-size:14px;line-height:1.95;white-space:pre-wrap;word-break:break-word}
.bd-empty{padding:22px 0;text-align:center;color:var(--ink-faint);font-family:var(--serif);font-size:13px}
/* 站内留言弹层 */
.note-in{background:var(--paper-2);border:.5px solid var(--line-strong);max-width:600px;width:100%;
  max-height:92vh;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 18px 60px rgba(24,20,14,.28)}
.note-body{padding:16px 20px 20px;overflow:auto}
.note-body .hint{font-size:12px;color:var(--ink-soft);margin:0 0 12px;line-height:1.85}
.note-body label{display:block;font-size:11px;color:var(--ink-faint);margin-bottom:6px}
#note-text{width:100%;min-height:110px;resize:vertical;background:#f9f5ec;border:.5px solid var(--line-strong);
  padding:10px 12px;font-family:var(--serif);font-size:14px;line-height:1.9;color:var(--ink)}
#note-text:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
.note-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:12px}
.note-status{font-size:11px;color:var(--ink-soft);min-height:20px;line-height:1.7;margin-top:8px}
.note-preview{margin-top:10px;border-top:.5px solid var(--line);padding-top:6px}
.note-preview summary{min-height:44px;display:flex;align-items:center;cursor:pointer;font-family:var(--mono);font-size:10px;color:var(--ink-soft)}
#note-preview-text{margin:0;max-height:200px;overflow:auto;white-space:pre-wrap;font-family:var(--mono);font-size:10px;
  line-height:1.8;color:var(--ink-soft);background:rgba(255,253,248,.6);border:.5px solid var(--line);padding:10px}
.link-btn{background:none;border:0;padding:0;font:inherit;color:var(--accent);cursor:pointer;
  border-bottom:.5px solid var(--accent);min-height:44px;display:inline-flex;align-items:center}
.link-btn:hover{opacity:.8}
.link-btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.blank-area .save{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-top:6px;font-family:var(--mono);font-size:10px;color:var(--ink-faint)}
footer{padding:40px 0 60px;font-family:var(--mono);font-size:10px;color:var(--ink-faint);letter-spacing:.06em}
/* 顶部阅读进度：一条 2px 朱砂细线，只做提示不抢内容 */
#read-progress{position:fixed;top:0;left:0;right:0;height:2px;transform-origin:0 50%;transform:scaleX(0);
  background:var(--accent);opacity:.72;z-index:40;pointer-events:none;will-change:transform}
/* 摘录流年份书脊：以年度标签代替下拉框，像翻旧刊的卷期 */
.year-shelf{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:-10px 0 24px}
.year-chip{min-height:44px;padding:0 13px;border:.5px solid var(--line-strong);background:rgba(255,253,248,.5);
  color:var(--ink-soft);font-family:var(--mono);font-size:11px;letter-spacing:.04em;cursor:pointer;
  transition:background .2s,border-color .2s,color .2s}
.year-chip:hover{border-color:var(--accent);color:var(--accent)}
.year-chip[aria-pressed="true"]{background:var(--accent);border-color:var(--accent);color:#fff}
.year-chip:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
/* 按需加载：装订中的占位与失败重试 */
.ex-loading{display:flex;align-items:center;justify-content:center;gap:12px;flex-wrap:wrap;
  padding:42px 12px;border-top:.5px solid var(--line-strong);font-family:var(--serif);font-size:14px;color:var(--ink-soft)}
.ex-loading .dots{display:inline-flex;gap:5px}
.ex-loading .dots i{width:4px;height:4px;border-radius:50%;background:var(--accent);opacity:.35;
  animation:ink-breathe 1.2s ease-in-out infinite}
.ex-loading .dots i:nth-child(2){animation-delay:.18s}
.ex-loading .dots i:nth-child(3){animation-delay:.36s}
@keyframes ink-breathe{0%,100%{opacity:.25;transform:translateY(0)}50%{opacity:.85;transform:translateY(-2px)}}
.ex-loading .retry-btn{min-height:44px;padding:0 14px}
.act[disabled]{opacity:.55;cursor:progress}
/* 克制的滚动揭示（仅支持的浏览器生效，reduced-motion 直接跳过） */
@supports (animation-timeline: view()){
  @media (prefers-reduced-motion: no-preference){
    #shelf .card,#reading .book-page,#excerpts .excerpt,#month-featured .excerpt{
      animation:reveal-in linear both;animation-timeline:view();animation-range:entry 0% entry 14%}
  }
}
@keyframes reveal-in{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
.empty{padding:40px;text-align:center;color:var(--ink-faint);font-family:var(--serif)}
.empty .link-btn{margin-left:8px}
.list-end{display:block;padding:26px 0 4px;text-align:center;font-family:var(--mono);font-size:10px;color:var(--ink-faint);letter-spacing:.06em}
/* 回到顶部：右下角小方印，滚动一屏后出现 */
#to-top{position:fixed;right:18px;bottom:20px;z-index:35;width:46px;height:46px;display:flex;align-items:center;justify-content:center;
  border:.5px solid var(--line-strong);border-radius:50%;background:rgba(250,247,240,.9);color:var(--ink-soft);
  font-family:var(--serif);font-size:13px;cursor:pointer;opacity:0;visibility:hidden;transform:translateY(6px);
  transition:opacity .25s,transform .25s,visibility .25s,border-color .2s,color .2s;
  backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);box-shadow:0 4px 16px rgba(24,20,14,.08)}
#to-top.show{opacity:1;visibility:visible;transform:none}
#to-top:hover{border-color:var(--accent);color:var(--accent)}
/* 统一的轻提示（纸条撤销 / 链接复制 / 筛选跳转） */
#toast{position:fixed;left:50%;bottom:24px;z-index:70;max-width:min(520px,calc(100vw - 32px));
  display:flex;align-items:center;gap:12px;padding:8px 14px;min-height:44px;
  background:rgba(38,34,28,.92);color:#f6f1e6;font-size:12px;line-height:1.6;
  border:.5px solid rgba(246,241,230,.18);box-shadow:0 8px 28px rgba(24,20,14,.22);
  transform:translate(-50%,10px);opacity:0;visibility:hidden;transition:opacity .22s,transform .22s,visibility .22s}
#toast.show{opacity:1;visibility:visible;transform:translate(-50%,0)}
#toast .toast-action{background:none;border:0;padding:0 2px;min-height:32px;font:inherit;color:#f0c9a8;
  border-bottom:.5px solid #f0c9a8;cursor:pointer;flex:none}
#toast .toast-action:focus-visible{outline:2px solid #f0c9a8;outline-offset:2px}
@media(max-width:900px){body::before{display:none}.wrap{padding:0 24px}.grid-2,.monthly-layout{grid-template-columns:1fr;gap:32px}
  .cards{grid-template-columns:repeat(2,minmax(0,1fr))}.excerpts{grid-template-columns:1fr}
  .metrics,.metrics-3{grid-template-columns:repeat(2,minmax(0,1fr))}
  .metric:nth-child(2){border-right:0}
  .metric .v{font-size:clamp(18px,4.6vw,26px)}h1{font-size:clamp(28px,5vw,32px)}
  nav{gap:4px 14px;font-size:12px}.reading-grid{grid-template-columns:minmax(0,1fr)}
  .modal-in{grid-template-columns:minmax(0,1fr)}.modal-preview{border-left:0;border-top:.5px solid var(--line)}
  input[type=search]{flex:1 1 160px;min-width:0}}
@media(max-width:560px){.wrap{padding:0 18px}section{padding:34px 0}
  .cards{grid-template-columns:minmax(0,1fr)}
  /* 手机端吸顶头压成一行：品牌 + 可横向滑动的章节导航，不再占 13% 屏幕 */
  .head-in{height:auto;padding:4px 0;flex-direction:row;align-items:center;justify-content:space-between;gap:10px;flex-wrap:nowrap}
  .brand{font-size:15px;flex:none;white-space:nowrap;line-height:1.25}
  .brand small{display:none}
  nav{gap:2px 14px;font-size:12px;flex-wrap:nowrap;overflow-x:auto;min-width:0;scrollbar-width:none;
    -webkit-overflow-scrolling:touch;padding-bottom:1px}
  nav::-webkit-scrollbar{display:none}
  nav a{flex:none;white-space:nowrap}
  nav a.active,nav a:hover{border-bottom-width:1px}
  .seal{display:none}
  #to-top{right:12px;bottom:14px;width:44px;height:44px}
  #toast{left:12px;right:12px;bottom:68px;max-width:none;transform:translate(0,10px)}
  #toast.show{transform:translate(0,0)}
  .metrics,.metrics-3{grid-template-columns:repeat(2,minmax(0,1fr))}
  .metrics-3 .metric:last-child{grid-column:1 / -1;border-right:0;border-top:.5px solid var(--line)}
  .metric{padding:14px 10px 14px 0}.metric .v{font-size:clamp(17px,5vw,22px)}
  .btn,.sec-toggle,.dl-btn{padding-left:12px;padding-right:12px}
  .trace-panel{padding:18px 14px}
  .excerpt{grid-template-columns:minmax(0,1fr);grid-template-rows:auto auto auto auto}
  .excerpt blockquote{grid-column:1;grid-row:2;writing-mode:horizontal-tb;max-height:none;min-height:0;
    border:0;background:none;padding:0;margin:14px 0;font-size:16px;letter-spacing:.02em;line-height:2}
  .excerpt .src-row{grid-column:1;grid-row:3;margin:12px 0 12px}
  .visitor-line{grid-column:1;grid-row:4}
  .book-page{grid-template-columns:34px minmax(0,1fr)}.book-leaf{padding:14px 12px}
  .modal-in{max-height:94vh}.modal-pick,.modal-preview{max-height:none}
  .cal-cell{min-height:44px;padding:3px 4px}
  dialog.modal,dialog.note-dialog{padding:12px}.note-in{max-height:94vh}
  dialog.drawer{width:100%;border-left:0}.drawer-body{padding:16px 16px 30px}}
"""


JS = r"""
const D = window.__READING_DATA__;
const $ = (s) => document.querySelector(s);

/* ---------- 通用：减少动态 / 防抖 / 输入法合成 / 轻提示 ---------- */
const prefersReduced = () => !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
const scrollBehavior = () => prefersReduced() ? 'auto' : 'smooth';
function debounce(fn, ms){
  let t = 0;
  return (...args)=>{ clearTimeout(t); t = setTimeout(()=>fn(...args), ms); };
}
let imeComposing = false;
document.addEventListener('compositionstart', ()=>{ imeComposing = true; }, true);
document.addEventListener('compositionend', ()=>{ imeComposing = false; }, true);
function bindSearch(sel, fn){
  const el = $(sel); if(!el) return;
  const run = debounce(()=>fn(el.value), 220);
  el.addEventListener('input', e=>{ if(e.isComposing || imeComposing) return; run(el.value); });
  el.addEventListener('compositionend', ()=>run(el.value));
}
let toastTimer = 0;
function hideToast(){ const box = $('#toast'); if(box) box.classList.remove('show'); }
function showToast(text, actionLabel, actionFn){
  const box = $('#toast'); if(!box) return;
  box.innerHTML = '';
  const span = document.createElement('span'); span.textContent = text; box.appendChild(span);
  if(actionLabel && typeof actionFn === 'function'){
    const btn = document.createElement('button');
    btn.type = 'button'; btn.className = 'toast-action'; btn.textContent = actionLabel;
    btn.addEventListener('click', ()=>{ hideToast(); actionFn(); });
    box.appendChild(btn);
  }
  box.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(hideToast, actionLabel ? 6500 : 3200);
}

/* ---------- 原生 <dialog>：焦点圈定、Esc 关闭、背景锁定交给浏览器 ---------- */
function showDialog(d){
  if(!d) return;
  document.documentElement.classList.add('dialog-open');
  if(typeof d.showModal === 'function'){ if(!d.open) d.showModal(); }
  else d.setAttribute('open', '');
}
function closeDialog(d){
  if(!d) return;
  if(typeof d.close === 'function'){ if(d.open) d.close(); }
  else d.removeAttribute('open');
}

/* ---------- 摘录库按需加载：首屏只带元数据/书目/月度，2559 条摘录滚动到附近或触发互动时再取回 ---------- */
const EX_COLS = ['id','bookId','book','chapter','chapterResolved','text','date'];
let exByBook = {};
let exReady = !!(D.excerpts && D.excerpts.length);
let exPromise = null, exError = '';
function indexExcerpts(list){
  exByBook = {};
  for(const x of list){ (exByBook[x.bookId] ||= []).push(x); }
}
if(exReady) indexExcerpts(D.excerpts);
function normalizeExcerpts(payload){
  const cols = payload && payload.cols || [], rows = payload && payload.rows || [];
  const pos = {};
  cols.forEach((c,i)=>{ pos[c] = i; });
  return rows.map(r=>{
    const o = {};
    for(const c of EX_COLS){ const i = pos[c]; o[c] = i === undefined ? '' : r[i]; }
    o.chapterResolved = !!o.chapterResolved;
    return o;
  });
}
function loadExcerpts(){
  if(exReady) return Promise.resolve(D.excerpts);
  if(exPromise) return exPromise;
  exError = '';
  exPromise = fetch(D.excerptsUrl)
    .then(r=>{ if(!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(j=>{
      const list = normalizeExcerpts(j);
      D.excerpts = list; indexExcerpts(list); exReady = true;
      document.body.dataset.exLoaded = '1';
      return list;
    })
    .catch(err=>{
      exPromise = null;
      exError = '摘录库暂时没取回来，可能是网络不稳或网站正在更新。';
      throw err;
    });
  return exPromise;
}
function ensureExcerptsThen(fn){
  if(exReady){ fn(); return; }
  loadExcerpts().then(fn).catch(()=>renderExcerpts());
}
function loadingMarkup(msg){
  const retry = exError ? '<button class="btn btn-toggle retry-btn" type="button" data-act="retry-excerpts">重新取回</button>' : '';
  const dots = exError ? '' : '<span class="dots" aria-hidden="true"><i></i><i></i><i></i></span>';
  return `<div class="ex-loading" role="status" aria-live="polite">${dots}<span>${esc(exError || msg)}</span>${retry}</div>`;
}
function initLazyExcerpts(){
  const targets = ['#reading-view','#excerpt-view'].map(s=>$(s)).filter(Boolean);
  const trigger = ()=>{ loadExcerpts().then(()=>renderExcerpts()).catch(()=>renderExcerpts()); };
  if('IntersectionObserver' in window){
    const io = new IntersectionObserver(entries=>{
      if(entries.some(en=>en.isIntersecting)){ io.disconnect(); trigger(); }
    }, {rootMargin:'600px 0px'});
    targets.forEach(t=>io.observe(t));
  }else{
    const idle = window.requestIdleCallback || (fn=>setTimeout(fn, 2500));
    idle(trigger);
  }
}

/* ---------- 章节收起 / 展开（渐进增强，HIG：清晰层级 + 能动性） ---------- */
const COLLAPSE_KEY = 'meian-collapsed-v1';
const TRACE_KEY = 'meian-trace-v1';
function initCollapsible(){
  let saved = {};
  try{ saved = JSON.parse(localStorage.getItem(COLLAPSE_KEY)) || {}; }catch(e){}
  document.querySelectorAll('main section').forEach(sec=>{
    const bar = sec.querySelector('.sec-bar'); if(!bar) return;
    const body = document.createElement('div'); body.className = 'sec-body'; body.id = 'body-' + sec.id;
    [...sec.childNodes].forEach(n=>{ if(n !== bar) body.appendChild(n); });
    sec.appendChild(body);
    const btn = bar.querySelector('.sec-toggle'), lbl = btn.querySelector('.lbl');
    const apply = (c)=>{
      sec.classList.toggle('collapsed', c);
      body.hidden = c;
      btn.setAttribute('aria-expanded', c ? 'false' : 'true');
      lbl.textContent = c ? '展开' : '收起';
      saved[sec.id] = c;
      try{ localStorage.setItem(COLLAPSE_KEY, JSON.stringify(saved)); }catch(e){}
    };
    apply(sec.id in saved ? saved[sec.id] : sec.dataset.defaultCollapsed === '1');
    btn.addEventListener('click', ()=>apply(!sec.classList.contains('collapsed')));
    sec._setCollapsed = apply;
  });
  document.querySelectorAll('header nav a, footer a[href^="#"]').forEach(a=>{
    a.addEventListener('click', ()=>{
      const target = document.querySelector(a.getAttribute('href'));
      if(target && target._setCollapsed) target._setCollapsed(false);
    });
  });
}

/* ---------- 导航当前位置：滚动监听 + 点击即时反馈 ---------- */
function initNavActive(){
  const links = [...document.querySelectorAll('header nav a[href^="#"]')];
  const sections = links.map(a=>document.querySelector(a.getAttribute('href'))).filter(Boolean);
  const mark = (id)=>{
    links.forEach(a=>{
      const on = a.getAttribute('href') === '#' + id;
      a.classList.toggle('active', on);
      if(on) a.setAttribute('aria-current', 'location'); else a.removeAttribute('aria-current');
    });
  };
  if(!sections.length) return;
  let ticking = false;
  const update = ()=>{
    ticking = false;
    const line = window.scrollY + Math.max(120, window.innerHeight * 0.28);
    let cur = sections[0];
    for(const s of sections){ if(s.offsetTop <= line) cur = s; }
    if(window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4) cur = sections[sections.length-1];
    mark(cur.id);
  };
  window.addEventListener('scroll', ()=>{ if(!ticking){ ticking = true; requestAnimationFrame(update); } }, {passive:true});
  window.addEventListener('resize', update, {passive:true});
  links.forEach(a=>a.addEventListener('click', ()=>mark(a.getAttribute('href').slice(1))));
  update();
}

/* ---------- 顶部阅读进度线（只动 transform，不触发布局） ---------- */
function initProgress(){
  const bar = $('#read-progress'); if(!bar) return;
  let raf = 0;
  const update = ()=>{
    raf = 0;
    const h = document.documentElement.scrollHeight - window.innerHeight;
    const p = h > 0 ? Math.min(1, Math.max(0, window.scrollY / h)) : 0;
    bar.style.transform = `scaleX(${p.toFixed(4)})`;
  };
  const onScroll = ()=>{ if(!raf) raf = requestAnimationFrame(update); };
  window.addEventListener('scroll', onScroll, {passive:true});
  window.addEventListener('resize', onScroll, {passive:true});
  update();
}

/* ---------- 回到顶部：滚过一屏后出现 ---------- */
function initToTop(){
  const btn = $('#to-top'); if(!btn) return;
  let raf = 0;
  const update = ()=>{ raf = 0; btn.classList.toggle('show', window.scrollY > Math.max(600, window.innerHeight * 0.9)); };
  window.addEventListener('scroll', ()=>{ if(!raf) raf = requestAnimationFrame(update); }, {passive:true});
  window.addEventListener('resize', update, {passive:true});
  btn.addEventListener('click', ()=>{
    window.scrollTo({top:0, behavior: scrollBehavior()});
    const brand = $('header .brand');
    if(brand && typeof brand.focus === 'function') brand.focus({preventScroll:true});
  });
  update();
}

/* ---------- 访客痕迹：本地汇总 + 可选回传（未配置端点不假称已上传） ---------- */
const LS = {
  get(k,def){ try{ return JSON.parse(localStorage.getItem(k)) ?? def; }catch(e){ return def; } },
  set(k,v){ try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){} }
};
const TYPE_LABEL = {flip:'翻了一页', slip:'夹了纸条', take:'带走一句', margin:'写下批注', note:'给站主留言'};
function pushTrace(type, bookId, extra){
  const rec = Object.assign({t:new Date().toISOString(), type, bookId:bookId||'',
    book:(D.catalog.find(b=>b.id===bookId)||{}).title||''}, extra||{});
  const list = LS.get(TRACE_KEY, []); list.push(rec);
  LS.set(TRACE_KEY, list.slice(-300));
  renderTracePanel();
  if(D.traceEndpoint){
    fetch(D.traceEndpoint, {method:'POST',
      headers:{'Content-Type':'application/json','Accept':'application/json'},
      body:JSON.stringify(rec)}).catch(()=>{});
  }
}
function renderTracePanel(){
  const list = LS.get(TRACE_KEY, []);
  $('#trace-status').textContent = D.traceEndpoint
    ? '自动回传已开启：互动将实时发送至站主登记的接收端点。'
    : '互动先记在本机；点「给站主留一句」会先打开留言框，写好后再复制并打开飞书表单，粘贴提交即可。';
  const cnt = {};
  for(const r of list) cnt[r.type] = (cnt[r.type]||0)+1;
  $('#trace-summary').innerHTML = [
    ['翻页次数', cnt.flip||0], ['夹入纸条', cnt.slip||0], ['带走摘录', cnt.take||0], ['给站主留言', cnt.note||0]
  ].map(([k,v])=>`<div class="metric"><div class="k">${k}</div><div class="v">${v}</div><div class="u">本机记录</div></div>`).join('');
  $('#trace-list').innerHTML = list.slice(-20).reverse().map(r=>
    `<li>${esc(r.t.replace('T',' ').slice(0,19))} · ${esc(TYPE_LABEL[r.type]||r.type)}${r.book?' · 《'+esc(r.book)+'》':''}${r.text?' · '+esc(String(r.text).slice(0,60)):''}</li>`
  ).join('') || '<li>还没有访客互动记录</li>';
}
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtMin = (sec) => {
  if (sec == null) return '—';
  const m = Math.round(sec/60);
  return m >= 60 ? `${Math.floor(m/60)}h${m%60}m` : `${m}m`;
};

/* ---------- 观测台 ---------- */
function renderDashboard(){
  const M = D.meta, Y = D.monthly;
  $('#m-shelf').textContent = M.shelfTotal;
  $('#m-duration').textContent = M.totalDuration;
  $('#m-days').textContent = Y.readDays;
  $('#m-excerpts').textContent = M.totalExcerpts;
  $('#m-sub').textContent = '从微信读书同步来的阅读痕迹：读过的书、划过的线、停下来的时刻，都摆在这里。';

  // 日历矩阵
  const first = Y.days[0].date;
  const [y,mo] = first.split('-').map(Number);
  const offset = new Date(y, mo-1, 1).getDay(); // 周日起
  const heads = ['日','一','二','三','四','五','六'];
  let cal = heads.map(h=>`<div class="cal-h">${h}</div>`).join('');
  for(let i=0;i<offset;i++) cal += '<div class="cal-cell blank"></div>';
  for(const d of Y.days){
    const s = d.seconds;
    let lv = 'l0';
    if (s === null) lv = '';
    else if (s === 0) lv = 'l0';
    else if (s < 600) lv = 'l1';
    else if (s < 1800) lv = 'l2';
    else if (s < 3600) lv = 'l3';
    else lv = 'l4';
    const label = s === null ? '还没到' : (s > 0 ? `阅读 ${fmtMin(s)}` : '没有阅读记录');
    cal += `<button type="button" class="cal-cell ${lv}" data-date="${d.date}" aria-pressed="false" aria-label="${d.date} ${label}"${s === null ? ' disabled' : ''}><span class="d">${Number(d.date.slice(8))}</span><span class="m">${s>0?fmtMin(s):''}</span></button>`;
  }
  $('#calendar').innerHTML = cal;

  // 本月分类占比（柱条可点：跳到书架按父分类筛选）
  const total = Y.totalReadTime || 1;
  $('#cat-bars').innerHTML = Y.preferCategory.map(c=>`
    <button type="button" class="bar-row bar-btn" data-shelf-cat="${esc(c.title)}" aria-label="在书架中查看「${esc(c.title)}」分类的书">
      <span class="bar-top"><span>${esc(c.title)} <span style="color:var(--ink-faint)">· ${c.count}本</span></span>
      <span class="r">${esc(c.duration)} · ${(c.seconds/total*100).toFixed(1)}%</span></span>
      <span class="bar-track" style="display:block"><span class="bar-fill ${c.title==='文学'?'accent':''}" style="display:block;width:${(c.seconds/total*100).toFixed(1)}%"></span></span>
    </button>`).join('');

  // 书架进度分布（柱条可点：跳到书架按状态筛选）
  const sd = D.stateDist, sc = D.catalog.length;
  const states = ['读完','在读','未读','有声书','收藏入口','未知'];
  $('#state-bars').innerHTML = states.filter(k=>sd[k]).map(k=>`
    <button type="button" class="bar-row bar-btn" data-shelf-state="${esc(k)}" aria-label="在书架中查看「${esc(k)}」的书">
      <span class="bar-top"><span>${k}</span><span class="r">${sd[k]} 条 · ${(sd[k]/sc*100).toFixed(1)}%</span></span>
      <span class="bar-track" style="display:block"><span class="bar-fill" style="display:block;width:${(sd[k]/sc*100).toFixed(1)}%"></span></span>
    </button>`).join('');

  // TOP5（可点开书页抽屉；匹配不到公开书目的条目保持纯文本，不编造入口）
  const byTitle = new Map(D.catalog.map(b=>[b.title, b]));
  $('#top-books').innerHTML = Y.topBooks.map((b,i)=>{
    const label = `<span>${String(i+1).padStart(2,'0')} &nbsp;${esc(b.title)}</span><span class="n">${esc(b.duration)}</span>`;
    const book = byTitle.get(b.title);
    return book
      ? `<li><button type="button" class="top-open" data-book-open="${esc(book.id)}" aria-label="打开《${esc(b.title)}》的书页">${label}</button></li>`
      : `<li>${label}</li>`;
  }).join('');
  $('#month-hero').innerHTML = `${esc(Y.month)} · 有效阅读 ${Y.readDays} 天 · 本月累计 ${esc(Y.totalDuration)} · 日均 ${esc(Y.dayAverageDuration)} · 环比 ${Y.comparePercent>0?'+':''}${Y.comparePercent}%`;
}

/* ---------- 书架索引卡（渐进披露，每次 24 条） ---------- */
const SHELF_STEP = 24;
let shelfState = {q:'', cat:'', st:'', sort:'date', shown: SHELF_STEP};
// 看板分类柱条（如「文学」）是父类，书架的 category 是「文学-古代诗词」；前后缀都算命中
const matchCat = (c, q) => c === q || c.startsWith(q + '-') || c.endsWith('-' + q);
function ensureCatOption(cat){
  const sel = $('#f-cat'); if(!sel || !cat) return;
  if(![...sel.options].some(o=>o.value===cat)) sel.add(new Option(cat + '（全部子类）', cat));
}
function applyShelfFilter(patch, msg){
  const sec = $('#shelf-view'); if(sec && sec._setCollapsed) sec._setCollapsed(false);
  shelfState.q = ''; $('#f-q').value = '';
  shelfState.st = ''; $('#f-st').value = '';
  shelfState.cat = '';
  if(patch.cat){ ensureCatOption(patch.cat); shelfState.cat = patch.cat; $('#f-cat').value = patch.cat; }
  if(patch.state){ shelfState.st = patch.state; $('#f-st').value = patch.state; }
  shelfState.shown = SHELF_STEP;
  renderShelf();
  if(msg) showToast(msg);
  if(sec) sec.scrollIntoView({behavior: scrollBehavior(), block:'start'});
}
function renderShelf(){
  const cats = [...new Set(D.catalog.map(b=>b.category))].sort();
  const catSel = $('#f-cat');
  if(catSel.options.length <= 1) cats.forEach(c=>catSel.add(new Option(c,c)));
  ensureCatOption(shelfState.cat);
  const rows = D.catalog.filter(b=>{
    if(shelfState.q && !(b.title+b.author+b.category).toLowerCase().includes(shelfState.q)) return false;
    if(shelfState.cat && !matchCat(b.category, shelfState.cat)) return false;
    if(shelfState.st && b.state !== shelfState.st) return false;
    return true;
  }).sort((a,b)=>{
    if(shelfState.sort==='progress') return (b.progress??-1)-(a.progress??-1);
    if(shelfState.sort==='excerpts') return b.excerptCount-a.excerptCount;
    if(shelfState.sort==='title') return a.title.localeCompare(b.title,'zh');
    return (b.readDate||'').localeCompare(a.readDate||'');
  });
  $('#shelf-count').textContent = `显示 ${Math.min(shelfState.shown, rows.length)} / ${rows.length} 条（共 ${D.catalog.length} 条）`;
  $('#shelf').innerHTML = rows.length ? rows.slice(0, shelfState.shown).map((b,i)=>{
    let ticks = '';
    if(b.progress !== null){
      const on = Math.round(b.progress/10);
      for(let k=0;k<10;k++) ticks += `<span class="tick ${k<on?'on':''} ${b.progress===100?'high':''}"></span>`;
    } else ticks = '<span style="font-size:10px">—</span>';
    return `<article class="card"><button type="button" class="card-open" data-book-open="${esc(b.id)}" aria-label="打开《${esc(b.title)}》的书页抽屉">
      <span class="top"><span>NO.${String(i+1).padStart(3,'0')}</span><span>${esc(b.type)}${b.visibility==='public'?'':' · 私密'}</span></span>
      <span class="title">${esc(b.title)}</span><span class="meta">${esc(b.author||'—')} · ${esc(b.category)}</span>
      <span class="foot"><span class="ticks">${ticks}</span><span>${b.progress!==null?b.progress+'%':''} ${b.excerptCount?('· '+b.excerptCount+'摘'):''}</span></span>
      <span class="foot" style="margin-top:8px"><span>${esc(b.readDate||'')}</span><span>${esc(b.readingDuration)}${b.state==='在读'?' · 可翻一翻':''}</span></span>
    </button></article>`;
  }).join('') : '<div class="empty">没有匹配的条目 <button type="button" class="link-btn" data-reset="shelf">清除筛选条件</button></div>';
  const more = rows.length > shelfState.shown;
  $('#s-more').style.display = more ? '' : 'none';
  if(more) $('#s-more').textContent = `继续展开书架（余 ${rows.length - shelfState.shown} 条）`;
  $('#s-end').hidden = more || !rows.length;
  $('#s-end').textContent = rows.length ? `已全部显示 · 共 ${rows.length} 条` : '';
}

/* ---------- 摘录流（摘录按需加载，加载后渲染） ---------- */
let exState = {q:'', book:'', year:'', shown: 24};
function renderYearChips(){
  const box = $('#e-year');
  if(!box || box.dataset.ready === '1') return;
  const years = [...new Set(D.excerpts.map(x=>x.date.slice(0,4)).filter(Boolean))].sort().reverse();
  const counts = D.yearCounts || {};
  box.innerHTML = [`<button type="button" class="year-chip" data-year="" aria-pressed="${exState.year ? 'false' : 'true'}">全部</button>`]
    .concat(years.map(y=>`<button type="button" class="year-chip" data-year="${esc(y)}" aria-pressed="${exState.year === y ? 'true' : 'false'}">${esc(y)} · ${counts[y] || 0}</button>`))
    .join('');
  box.dataset.ready = '1';
}
function renderExcerpts(){
  if(!exReady){
    $('#e-count').textContent = exError ? '未取回' : '按需加载';
    $('#excerpts').innerHTML = loadingMarkup('摘录库正在装订，翻到这一栏时再取回…');
    $('#e-more').style.display = 'none';
    return;
  }
  const books = [...new Set(D.excerpts.map(x=>x.book))].sort();
  // 169 本书不再塞进巨型下拉：用可输入的搜索框 + datalist，输入或选中书名即筛选
  const dl = $('#e-book-list');
  if(dl && dl.dataset.ready !== '1'){
    dl.innerHTML = books.map(b=>`<option value="${esc(b)}"></option>`).join('');
    dl.dataset.ready = '1';
  }
  renderYearChips();
  const rows = D.excerpts.filter(x=>{
    if(exState.q && !x.text.toLowerCase().includes(exState.q) && !x.book.toLowerCase().includes(exState.q)) return false;
    if(exState.book && !x.book.toLowerCase().includes(exState.book.toLowerCase())) return false;
    if(exState.year && !x.date.startsWith(exState.year)) return false;
    return true;
  });
  $('#e-count').textContent = `显示 ${Math.min(exState.shown, rows.length)} / ${rows.length} 条`;
  $('#excerpts').innerHTML = rows.length ? rows.slice(0,exState.shown).map(x=>`
    <article class="excerpt"><div class="coord"><span>${esc(x.date||'日期未返回')}</span><span>${esc(x.chapter)}</span></div>
      <blockquote>${esc(x.text)}</blockquote>
      <div class="src-row">
        <button type="button" class="src-btn" data-book-open="${esc(x.bookId)}" aria-label="打开《${esc(x.book)}》的书页抽屉">——《${esc(x.book)}》</button>
        <button type="button" class="ex-share-btn" data-share-ex="${esc(x.id)}" aria-label="把这一句的链接发给朋友">分享这一句 ↗</button>
      </div>
      <div class="visitor-line"><span>读到这里，你想起什么</span><textarea data-note="${esc(x.id)}" aria-label="对这条摘录写下批注" placeholder="留一行自己的批注（仅保存在本机浏览器）"></textarea></div>
    </article>`).join('')
    : '<div class="empty">没有匹配的摘录 <button type="button" class="link-btn" data-reset="excerpts">清除筛选条件</button></div>';
  const more = rows.length > exState.shown;
  $('#e-more').style.display = more ? '' : 'none';
  $('#e-end').hidden = more || !rows.length;
  $('#e-end').textContent = rows.length ? `已全部显示 · 共 ${rows.length} 条` : '';
  restoreNotes('#excerpts');
}

/* ---------- 月度专栏 ---------- */
function renderMonthly(){
  const Y = D.monthly;
  const share = Y.preferCategory.reduce((a,b)=>a+b.seconds,0);
  const topCats = Y.preferCategory.slice(0,3).map(c=>c.title).join('、');
  const longest = Y.topBooks[0] ? Y.topBooks[0].title : '';
  const obs = `这个月的阅读几乎是一场关于${topCats}的连续散步：${esc(Y.readBooks)}、${esc(Y.finishedBooks)}，有效阅读 ${Y.readDays} 天，本月累计 ${esc(Y.totalDuration)}，日均 ${esc(Y.dayAverageDuration)}，比上一期多了 ${Y.comparePercent}%。投入最久的是《${esc(longest)}》，书架上「读完」的条目仍是少数——许多书停在半途，像未拆完的信。数字能说明节奏，却解释不了为什么在某个夜晚读得格外久；这一部分，留给写下批注的人自己补全。`;
  $('#month-observation').innerHTML = `<p>${obs}</p>`;
  $('#month-featured').innerHTML = Y.featuredExcerpts.map(x=>`
    <article class="excerpt"><div class="coord"><span>${esc(x.date)}</span><span>${esc(x.chapter)}</span></div>
      <blockquote>${esc(x.text)}</blockquote>
      <div class="src-row">
        <button type="button" class="src-btn" data-book-open="${esc(x.bookId)}" aria-label="打开《${esc(x.book)}》的书页抽屉">——《${esc(x.book)}》</button>
        <button type="button" class="ex-share-btn" data-share-ex="${esc(x.id)}" aria-label="把这一句的链接发给朋友">分享这一句 ↗</button>
      </div></article>`).join('');
}

/* ---------- 访客批注 localStorage ---------- */
function restoreNotes(scope){
  document.querySelectorAll(`${scope} textarea[data-note]`).forEach(t=>{
    t.value = localStorage.getItem('weread-visitor-' + t.dataset.note) || '';
  });
}
const persistField = debounce((key, value)=>{ try{ localStorage.setItem(key, value); }catch(e){} }, 280);
document.addEventListener('input', e=>{
  if(e.isComposing) return;
  if(e.target.matches('textarea[data-note]')) persistField('weread-visitor-'+e.target.dataset.note, e.target.value);
  else if(e.target.id === 'my-reading') persistField('weread-monthly-'+D.monthly.month, e.target.value);
});
document.addEventListener('change', e=>{
  if(e.target.matches('textarea[data-note]')){
    const v = e.target.value.trim();
    if(v) pushTrace('margin', '', {excerptId:e.target.dataset.note, text:v.slice(0,140)});
  }
});

/* ---------- 事件绑定（搜索防抖 220ms，中文输入法拼字阶段不重渲染） ---------- */
bindSearch('#f-q', v=>{ shelfState.q=v.trim().toLowerCase(); shelfState.shown=SHELF_STEP; renderShelf(); });
$('#f-cat').addEventListener('change', e=>{ shelfState.cat=e.target.value; shelfState.shown=SHELF_STEP; renderShelf(); });
$('#f-st').addEventListener('change', e=>{ shelfState.st=e.target.value; shelfState.shown=SHELF_STEP; renderShelf(); });
$('#f-sort').addEventListener('change', e=>{ shelfState.sort=e.target.value; shelfState.shown=SHELF_STEP; renderShelf(); });
$('#s-more').addEventListener('click', ()=>{ shelfState.shown += SHELF_STEP; renderShelf(); });
bindSearch('#e-q', v=>{ exState.q=v.trim().toLowerCase(); exState.shown=24; ensureExcerptsThen(renderExcerpts); });
bindSearch('#e-book', v=>{ exState.book=v.trim(); exState.shown=24; ensureExcerptsThen(renderExcerpts); });
$('#e-year').addEventListener('click', e=>{
  const chip = e.target.closest('.year-chip'); if(!chip) return;
  exState.year = chip.dataset.year || ''; exState.shown = 24;
  ensureExcerptsThen(()=>{
    $('#e-year').querySelectorAll('.year-chip').forEach(c=>c.setAttribute('aria-pressed', c === chip ? 'true' : 'false'));
    renderExcerpts();
  });
});
$('#e-more').addEventListener('click', ()=>{ exState.shown += 24; ensureExcerptsThen(renderExcerpts); });
const modeBtn = $('#e-mode');
if(localStorage.getItem('weread-layout') === 'horizontal'){
  document.body.classList.add('layout-h'); modeBtn.textContent = '切换竖排';
  modeBtn.setAttribute('aria-pressed', 'true');
}
modeBtn.addEventListener('click', ()=>{
  const isH = document.body.classList.toggle('layout-h');
  localStorage.setItem('weread-layout', isH ? 'horizontal' : 'vertical');
  modeBtn.textContent = isH ? '切换竖排' : '切换横排';
  modeBtn.setAttribute('aria-pressed', isH ? 'true' : 'false');
});
const myBox = $('#my-reading');
myBox.value = localStorage.getItem('weread-monthly-'+D.monthly.month) || '';

/* ---------- 03 在读催读台：翻页 / 小纸条 / 摘录图片 ---------- */
const readingBooks = D.catalog.filter(b=>b.state==='在读')
  .sort((a,b)=>(b.readDate||'').localeCompare(a.readDate||''));
let rState = {q:'', shown:12};
const getFlip = (id)=>LS.get('weread-flip-'+id, {count:0});
const getSlips = (id)=>LS.get('weread-slips-'+id, []);

function ticksOf(p){
  let s='';
  if(p!==null && p!==undefined){ const on=Math.round(p/10); for(let k=0;k<10;k++) s+=`<span class="tick ${k<on?'on':''} ${p===100?'high':''}"></span>`; }
  return s || '<span style="font-size:10px">—</span>';
}
function renderReading(){
  const rows = readingBooks.filter(b=>!rState.q || (b.title+b.author+b.category).toLowerCase().includes(rState.q));
  const list = rows.slice(0, rState.shown);
  $('#reading-count').textContent = `正在读 ${readingBooks.length} 本 · 其中 ${readingBooks.filter(b=>b.excerptCount>0).length} 本留有摘录`;
  $('#reading').innerHTML = list.length ? list.map(b=>{
    const flip = getFlip(b.id), slips = getSlips(b.id), cnt = b.excerptCount || 0;
    return `<article class="book-page" id="r-${esc(b.id)}">
      <div class="book-spine"><span class="spine-title">${esc(b.title)}</span></div>
      <div class="book-leaf" data-book="${esc(b.id)}">
        <div class="book-meta"><span>READING · ${esc(b.readDate||'')}</span><span>${cnt} 条摘录</span></div>
        <h3 class="book-title"><button type="button" class="book-title-btn" data-book-open="${esc(b.id)}" aria-label="打开《${esc(b.title)}》的书页抽屉">${esc(b.title)}</button></h3><div class="book-author">${esc(b.author||'—')} · ${esc(b.category)}</div>
        <div class="book-progress"><div class="ticks">${ticksOf(b.progress)}</div><span class="pct">${b.progress}%</span></div>
        <div class="book-actions">
          <button class="act primary" data-act="flip" data-id="${esc(b.id)}">翻一翻</button>
          <button class="act" data-act="slip" data-id="${esc(b.id)}">夹张小纸条${slips.length?' ('+slips.length+')':''}</button>
          ${cnt?`<button class="act" data-act="take" data-id="${esc(b.id)}">带走一句</button>`:''}
        </div>
        <div class="flip-msg" id="fm-${esc(b.id)}"></div>
        <div class="flip-count" id="fc-${esc(b.id)}">${flip.count?`你在本机已翻开 ${flip.count} 次`:''}</div>
        <div class="flip-passage" id="fp-${esc(b.id)}" hidden></div>
        <div class="slip-form" id="sf-${esc(b.id)}">
          <textarea placeholder="写一句关于这本书的话，夹进书页里…"></textarea>
          <div class="row"><button class="act" data-act="slip-cancel" data-id="${esc(b.id)}">收起</button>
            <button class="act primary" data-act="slip-save" data-id="${esc(b.id)}">夹进去</button></div>
        </div>
        <div class="slips" id="sl-${esc(b.id)}">${slips.map(s=>`<div class="slip"><div class="txt">${esc(s.text)}</div>
          <div class="foot"><span>访客纸条 · ${esc(s.date)}${s.time?' '+esc(s.time):''}</span>
          <button class="del" data-act="slip-del" data-id="${esc(b.id)}" data-sid="${esc(s.id)}">取下</button></div></div>`).join('')}</div>
      </div></article>`;
  }).join('') : '<div class="empty">没有匹配的在读条目 <button type="button" class="link-btn" data-reset="reading">清除搜索</button></div>';
  const more = rows.length > rState.shown;
  $('#r-more').style.display = more ? '' : 'none';
  if(more) $('#r-more').textContent = `展开全部在读（${rows.length} 本）`;
  $('#r-end').hidden = more || !rows.length;
  $('#r-end').textContent = rows.length ? `已全部显示 · 共 ${rows.length} 本` : '';
}

const flipWords = ['替你翻过一页，该接着读了','这一页停在这里，等你回来','来访者替你翻到了下一页','书香还在，拿起它吧'];
function randomPassage(id, avoidText){
  const list = (exByBook[id]||[]).filter(x=>x.text && x.text.trim());
  if(!list.length) return null;
  const short = list.filter(x=>x.text.length <= 160);
  const pool = short.length ? short : list;
  let pick = pool[Math.floor(Math.random()*pool.length)];
  if(pool.length > 1 && pick.text === avoidText){
    pick = pool[(pool.indexOf(pick) + 1 + Math.floor(Math.random()*(pool.length-1))) % pool.length];
  }
  return pick;
}
async function flipBook(id, auto){
  if(!exReady){
    const waiting = $('#fm-'+id);
    if(waiting) waiting.textContent = '正在翻页，摘录还没取回…';
    try{ await loadExcerpts(); }
    catch(e){ if(waiting) waiting.textContent = '摘录暂时取不到，请检查网络后再点一次'; return; }
  }
  const f = getFlip(id);
  // 从书架/抽屉「去在读台」触发的自动翻页只作展示，不计入访客翻页数（避免虚高）
  const counted = !auto;
  if(counted){ f.count += 1; f.last = new Date().toISOString(); LS.set('weread-flip-'+id, f); }
  const shownCount = f.count || 0;
  const book = D.catalog.find(b=>b.id===id);
  const leaf = document.querySelector(`.book-leaf[data-book="${id}"]`);
  if(leaf && !auto){
    leaf.classList.remove('flipping'); void leaf.offsetWidth; leaf.classList.add('flipping');
    setTimeout(()=>leaf.classList.remove('flipping'), 760);
  }
  const panel = $('#fp-'+id), msg = $('#fm-'+id), fc = $('#fc-'+id);
  const ex = randomPassage(id, panel ? panel.dataset.text : '');
  if(panel){
    if(ex){
      const txt = ex.text.length > 220 ? ex.text.slice(0,218)+'…' : ex.text;
      panel.dataset.text = ex.text;
      panel.innerHTML = `<div class="p-coord"><span>翻到的一段 · ${esc(ex.chapter || '章节位置未返回')}</span><span>${esc(ex.date||'')}</span></div>
        <blockquote class="p-quote">${esc(txt)}</blockquote>
        <div class="p-foot"><span>《${esc(book?book.title:'')}》 · 停在 ${book?book.progress:''}%</span>
        <button class="p-again" type="button" data-act="flip" data-id="${esc(id)}">再翻一页 ↻</button></div>`;
    }else{
      panel.dataset.text = '';
      panel.innerHTML = `<div class="p-coord"><span>翻到的一段</span><span>暂无摘录</span></div>
        <div class="p-quote" style="color:var(--ink-faint);font-size:13px">这本书还没有留下摘录，翻到的是一页空白。<br>${esc(flipWords[f.count % flipWords.length])} · 停在 ${book?book.progress:''}%</div>`;
    }
    panel.hidden = false;
  }
  if(msg) msg.textContent = counted ? `${flipWords[shownCount % flipWords.length]} · 第 ${shownCount} 次被翻开` : '替你翻到一页，慢慢读';
  if(fc) fc.textContent = shownCount ? `你在本机已翻开 ${shownCount} 次` : '';
  if(counted) pushTrace('flip', id, {count:shownCount});
}
$('#reading').addEventListener('click', e=>{
  const btn = e.target.closest('button[data-act]');
  if(!btn) return;
  const act = btn.dataset.act, id = btn.dataset.id;
  if(act==='flip'){ flipBook(id, false);
  }else if(act==='slip'){
    const form = $('#sf-'+id); if(form) form.classList.toggle('open');
  }else if(act==='slip-cancel'){
    const form = $('#sf-'+id); if(form){ form.classList.remove('open'); form.querySelector('textarea').value=''; }
  }else if(act==='slip-save'){
    const form = $('#sf-'+id), ta = form.querySelector('textarea'), txt = ta.value.trim();
    if(!txt){
      const empty = $('#fm-'+id); if(empty) empty.textContent = '还没有写字，纸条夹不进去。';
      ta.focus(); return;
    }
    const slips = getSlips(id), now = new Date();
    slips.push({id: String(Date.now()), text: txt, date: now.toISOString().slice(0,10),
      time: now.toTimeString().slice(0,5)});
    LS.set('weread-slips-'+id, slips); pushTrace('slip', id, {text:txt.slice(0,140)}); renderReading();
    const smsg = $('#fm-'+id);
    if(smsg) smsg.textContent = '纸条已夹好 · 想让站主看到，点「给站主留一句」';
    showToast('纸条已夹进书页。');
  }else if(act==='slip-del'){
    const slips = getSlips(id), idx = slips.findIndex(s=>s.id===btn.dataset.sid);
    if(idx < 0) return;
    const removed = slips[idx];
    LS.set('weread-slips-'+id, slips.slice(0, idx).concat(slips.slice(idx + 1)));
    renderReading();
    showToast('纸条已取下。', '撤销', ()=>{
      const cur = getSlips(id);
      if(cur.some(s=>s.id===removed.id)) return;
      cur.splice(Math.min(idx, cur.length), 0, removed);
      LS.set('weread-slips-'+id, cur); renderReading();
    });
  }else if(act==='take'){
    openExModal(id);
  }
});
$('#excerpts').addEventListener('click', e=>{
  if(!e.target.closest('[data-act="retry-excerpts"]')) return;
  renderExcerpts();
  loadExcerpts().then(()=>renderExcerpts()).catch(()=>renderExcerpts());
});
$('#excerpts').addEventListener('change', e=>{
  if(e.target.tagName === 'TEXTAREA'){
    const txt = e.target.value.trim();
    if(txt) pushTrace('margin', '', {text:txt.slice(0,140)});
  }
});
bindSearch('#r-q', v=>{ rState.q=v.trim().toLowerCase(); rState.shown=12; renderReading(); });
$('#r-more').addEventListener('click', ()=>{ rState.shown = readingBooks.length; renderReading(); });

/* 摘录书卷图片：竖排 Canvas 绘制；预览是 <img>（手机可长按保存 / 系统分享），下载走同一份 PNG blob */
let modalBook = null, selectedEx = null, exBlob = null, exShareFile = null;
function fitLine(g, str, maxW){
  let s = str, size = 26;
  g.font = `${size}px "Songti SC","Noto Serif SC",serif`;
  while(g.measureText(s).width > maxW && size > 15){ size -= 1; g.font = `${size}px "Songti SC","Noto Serif SC",serif`; }
  while(g.measureText(s).width > maxW && s.length > 6){ s = s.slice(0,-2) + '…'; }
  return s;
}
function safeFileName(s){ return String(s || '阅读').replace(/[\\/:*?"<>|]/g, '').slice(0, 24) || '阅读'; }
function drawCard(x){
  const c = $('#ex-canvas'), g = c.getContext('2d'), W=1080, H=1440;
  g.fillStyle='#f4efe5'; g.fillRect(0,0,W,H);
  for(let i=0;i<1100;i++){ const px=(i*7919)%W, py=(i*104729)%H;
    g.fillStyle='rgba(120,105,80,0.045)'; g.fillRect(px,py,1.5,1.5); }
  g.strokeStyle='rgba(38,34,28,.32)'; g.lineWidth=1.5; g.strokeRect(36,36,W-72,H-72);
  g.strokeStyle='rgba(38,34,28,.12)'; g.lineWidth=1; g.strokeRect(48,48,W-96,H-96);
  // 朱砂小印
  g.save(); g.translate(W-132,92); g.rotate(-0.05);
  g.strokeStyle='#8c3b2c'; g.lineWidth=2; g.strokeRect(0,0,54,152);
  g.fillStyle='#8c3b2c'; g.font='24px "Songti SC",serif'; g.textAlign='center'; g.textBaseline='middle';
  ['梅','庵','读','记'].forEach((ch,i)=>g.fillText(ch,27,30+i*35));
  g.restore();
  // 竖排引文（右起左行）
  const text = String(x.text||'').trim();
  const maxCols=9, top=150, bottom=1140, rightX=W-175;
  const len = text.length;
  const fs = len<=60 ? 34 : len<=120 ? 30 : len<=180 ? 26 : len<=260 ? 22 : 20;
  const colGap = fs*1.88, charStep = fs*1.42, perCol = Math.max(8, Math.floor((bottom-top)/charStep));
  g.fillStyle='#26221c'; g.font=`${fs}px "Songti SC","Noto Serif SC",serif`; g.textAlign='center'; g.textBaseline='middle';
  let ci=0, ri=0, cut=false;
  for(const ch of text){
    if(ch==='\n'){ ri=0; ci++; continue; }
    if(ci>=maxCols){ cut=true; break; }
    const px=rightX-ci*colGap, py=top+ri*charStep+fs/2;
    const punct='，。、；：！？）】》」』'.includes(ch);
    g.fillText(ch, punct?px+fs*0.34:px, punct?py-fs*0.28:py);
    ri++; if(ri>=perCol){ ri=0; ci++; }
  }
  // 底部出处
  g.strokeStyle='rgba(38,34,28,.25)'; g.lineWidth=1;
  g.beginPath(); g.moveTo(92,1205); g.lineTo(W-92,1205); g.stroke();
  g.textAlign='left'; g.textBaseline='alphabetic'; g.fillStyle='#5d564b';
  g.fillText(fitLine(g, '——《'+x.book+'》', W-200), 92, 1265);
  g.fillStyle='#938b7d'; g.font='20px ui-monospace,monospace';
  g.fillText(fitLine(g, `${x.chapter} · ${x.date||''}`, W-200), 92, 1310);
  g.fillStyle='#8c3b2c'; g.font='17px ui-monospace,monospace';
  g.fillText('梅庵读记 · 摘录书卷' + (cut?' · 节选':''), 92, 1356);
}
function renderPreviewFromCanvas(){
  const c = $('#ex-canvas'), img = $('#ex-preview'), sb = $('#ex-share');
  if(!img) return;
  const name = `梅庵读记-摘录-${safeFileName(selectedEx && selectedEx.book)}.png`;
  const apply = (dataUrl, blob)=>{
    exBlob = blob || null; exShareFile = null;
    // 用 data: URL 而不是 blob: URL：iOS Safari / 微信内置浏览器里长按保存更可靠
    img.src = dataUrl;
    img.hidden = false;
    if(blob){ try{ exShareFile = new File([blob], name, {type:'image/png'}); }catch(e){ exShareFile = null; } }
    let canShare = false;
    if(sb){
      try{ canShare = !!(exShareFile && navigator.share && navigator.canShare && navigator.canShare({files:[exShareFile]})); }catch(e){ canShare = false; }
      sb.hidden = !canShare;
    }
  };
  if(c.toBlob){
    const dataUrl = c.toDataURL('image/png');
    c.toBlob(b=>{ apply(dataUrl, b); }, 'image/png');
  }else{
    try{ apply(c.toDataURL('image/png')); }catch(e){}
  }
}
function selectEx(x, idx){
  selectedEx = x;
  document.querySelectorAll('#ex-pick-list .pick-item').forEach((el,i)=>{
    const on = i === idx;
    el.classList.toggle('sel', on);
    el.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
  drawCard(x); renderPreviewFromCanvas();
}
async function openExModal(bookId, focusExId){
  if(!exReady){
    const msg = $('#fm-'+bookId) || $('#bd-status');
    if(msg) msg.textContent = '正在取回摘录…';
    try{ await loadExcerpts(); }
    catch(e){ if(msg) msg.textContent = '摘录暂时取不到，请检查网络后再点一次'; return; }
  }
  modalBook = bookId;
  const book = D.catalog.find(b=>b.id===bookId), list = exByBook[bookId] || [];
  $('#ex-modal-title').textContent = `带走一句 · 《${book?book.title:''}》`;
  $('#ex-pick-list').innerHTML = list.length ? list.map((x,i)=>`<button type="button" class="pick-item" data-ex="${i}" aria-pressed="false" aria-label="选择第 ${i+1} 条摘录">
    <span class="p-txt">${esc(x.text)}</span><span class="p-meta">${esc(x.date)} · ${esc(x.chapter)}</span></button>`).join('')
    : '<div class="bd-empty">这本书还没有摘录。</div>';
  $('#ex-preview').hidden = true; $('#ex-share').hidden = true;
  showDialog($('#ex-modal'));
  pushTrace('take', bookId);
  if(list.length){
    let index = 0;
    if(focusExId){ const i = list.findIndex(x=>x.id===focusExId); if(i >= 0) index = i; }
    selectEx(list[index], index);
    requestAnimationFrame(()=>{ const item = document.querySelectorAll('#ex-pick-list .pick-item')[index]; if(item) item.focus(); });
  }
}
function pickFromEvent(e){
  const item = e.target.closest('.pick-item'); if(!item) return;
  const list = exByBook[modalBook] || [];
  selectEx(list[Number(item.dataset.ex)], Number(item.dataset.ex));
}
$('#ex-pick-list').addEventListener('click', pickFromEvent);
$('#ex-download').addEventListener('click', ()=>{
  if(!selectedEx) return;
  const name = `摘录-${safeFileName(selectedEx.book)}.png`;
  const save = (blob)=>{
    const url = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(()=>URL.revokeObjectURL(url), 1500);
  };
  if(exBlob) save(exBlob);
  else $('#ex-canvas').toBlob(b=>{ if(b) save(b); }, 'image/png');
});
$('#ex-share').addEventListener('click', async ()=>{
  if(!exShareFile || !navigator.share) return;
  try{ await navigator.share({files:[exShareFile], title:'梅庵读记 · 摘录', text:`——《${selectedEx?selectedEx.book:''}》`}); }catch(e){}
});

/* ---------- 摘录深链与分享：#ex=<id> 可把单独一句发给朋友 ---------- */
function excerptById(id){ return (D.excerpts || []).find(x=>x.id === id) || null; }
function excerptLink(id){ return location.origin + location.pathname + '#ex=' + encodeURIComponent(id); }
async function shareExcerpt(id){
  const ex = excerptById(id); if(!ex) return;
  const url = excerptLink(id);
  const text = `《${ex.book}》· ${String(ex.text).slice(0, 80)}`;
  if(navigator.share){
    try{ await navigator.share({title:'梅庵读记 · 摘录', text, url}); showToast('已调起系统分享。'); return; }
    catch(err){ if(err && err.name === 'AbortError') return; }
  }
  const ok = await copyText(url);
  showToast(ok ? '这一句的链接已复制，发到微信即可直达。' : '自动复制受限，可手动复制这一句的链接：' + url);
}
$('#ex-link').addEventListener('click', async ()=>{
  if(!selectedEx) return;
  const url = excerptLink(selectedEx.id);
  const ok = await copyText(url);
  showToast(ok ? '这一句的链接已复制。' : '自动复制受限，可手动复制这一句的链接：' + url);
});

/* ---------- 书页抽屉：点书架卡 / TOP5 / 摘录出处 / 在读书名打开 ---------- */
let drawerBookId = null;
function bookLink(id){ return location.origin + location.pathname + '#book=' + encodeURIComponent(id); }
function renderBookDrawer(){
  const b = D.catalog.find(x=>x.id===drawerBookId); if(!b) return;
  const box = $('#bd-body'); if(!box) return;
  const reading = b.state === '在读';
  const list = (exByBook[b.id] || []).slice().sort((a,c)=>(c.date||'').localeCompare(a.date||''));
  let exHtml;
  if(!exReady){
    exHtml = loadingMarkup('正在取回这本书的摘录…');
  }else if(list.length){
    exHtml = list.slice(0, 30).map(x=>`<article class="bd-ex"><div class="p-meta">${esc(x.date||'日期未返回')} · ${esc(x.chapter)}</div><blockquote>${esc(x.text)}</blockquote></article>`).join('')
      + (list.length > 30 ? `<div class="bd-empty">还有 ${list.length - 30} 条，可到摘录流里看全部</div>` : '');
  }else{
    exHtml = '<div class="bd-empty">这本书还没有留下摘录。</div>';
  }
  box.innerHTML = `
    <h2 class="bd-title" id="bd-title">${esc(b.title)}</h2>
    <div class="bd-author">${esc(b.author||'作者未返回')} · ${esc(b.category)} · ${esc(b.type)}${b.visibility==='public'?'':' · 私密'}</div>
    ${b.progress!==null?`<div class="bd-progress"><div class="ticks">${ticksOf(b.progress)}</div><span class="pct">${b.progress}%</span></div>`:''}
    <dl class="bd-facts">
      <div><dt>状态</dt><dd>${esc(b.state)}</dd></div>
      <div><dt>进度</dt><dd>${b.progress!==null?b.progress+'%':'—'}</dd></div>
      <div><dt>累计阅读</dt><dd>${esc(b.readingDuration)}</dd></div>
      <div><dt>最近阅读</dt><dd>${esc(b.readDate||'—')}</dd></div>
      <div><dt>摘录</dt><dd>${b.excerptCount} 条</dd></div>
      <div><dt>${b.finishDate?'读完':'开始'}</dt><dd>${esc(b.finishDate||b.startDate||'—')}</dd></div>
    </dl>
    <div class="bd-actions">
      ${reading?'<button class="btn btn-primary btn-toggle" type="button" data-bd-act="flip">翻一翻</button>':''}
      ${b.excerptCount?'<button class="btn btn-toggle" type="button" data-bd-act="take">带走一句</button>':''}
      ${reading?'<button class="btn btn-toggle" type="button" data-bd-act="goto">去在读台</button>':''}
      <button class="btn btn-toggle" type="button" data-bd-act="copy">复制本书链接</button>
      ${b.link?`<a class="btn btn-toggle" href="${esc(b.link)}" target="_blank" rel="noopener">微信读书 ↗</a>`:''}
    </div>
    <div class="bd-status" id="bd-status" role="status" aria-live="polite"></div>
    <div class="flip-passage" id="bd-passage" hidden></div>
    <div class="bd-subhead"><span>本书摘录 · ${b.excerptCount} 条</span>
      ${b.excerptCount?'<button class="bd-more" type="button" data-bd-act="filter">在摘录流里看 →</button>':''}</div>
    ${exHtml}`;
}
function openBookDrawer(id){
  const b = D.catalog.find(x=>x.id===id); if(!b) return;
  drawerBookId = id;
  renderBookDrawer();
  showDialog($('#book-drawer'));
  if(!exReady){
    loadExcerpts().then(()=>{ if(drawerBookId===id && $('#book-drawer').open) renderBookDrawer(); })
      .catch(()=>{ if(drawerBookId===id && $('#book-drawer').open) renderBookDrawer(); });
  }
}
async function drawerFlip(id){
  const box = $('#bd-passage'); if(!box) return;
  const b = D.catalog.find(x=>x.id===id);
  if(!exReady){
    box.hidden = false; box.innerHTML = loadingMarkup('正在取回摘录…');
    try{ await loadExcerpts(); }
    catch(e){ box.innerHTML = '<div class="bd-empty">摘录暂时取不到，请稍后再试。</div>'; return; }
    if(drawerBookId !== id) return;
  }
  const f = getFlip(id); f.count += 1; f.last = new Date().toISOString(); LS.set('weread-flip-'+id, f);
  const ex = randomPassage(id, box.dataset.text || '');
  box.hidden = false;
  if(ex){
    box.dataset.text = ex.text;
    const txt = ex.text.length > 220 ? ex.text.slice(0, 218) + '…' : ex.text;
    box.innerHTML = `<div class="p-coord"><span>翻到的一段 · ${esc(ex.chapter || '章节位置未返回')}</span><span>${esc(ex.date||'')}</span></div>
      <blockquote class="p-quote">${esc(txt)}</blockquote>
      <div class="p-foot"><span>第 ${f.count} 次被翻开 · 停在 ${b?b.progress:''}%</span>
      <button class="p-again" type="button" data-bd-act="flip">再翻一页 ↻</button></div>`;
  }else{
    box.dataset.text = '';
    box.innerHTML = `<div class="p-coord"><span>翻到的一段</span><span>暂无摘录</span></div>
      <div class="p-quote" style="color:var(--ink-faint);font-size:13px">这本书还没有留下摘录，翻到的是一页空白。${esc(flipWords[f.count % flipWords.length])} · 停在 ${b?b.progress:''}%</div>`;
  }
  pushTrace('flip', id, {count:f.count});
  const fc = $('#fc-'+id); if(fc) fc.textContent = `你在本机已翻开 ${f.count} 次`;
  const st = $('#bd-status'); if(st) st.textContent = `第 ${f.count} 次翻开 · ${flipWords[f.count % flipWords.length]}`;
}
function filterExcerptsToBook(b){
  closeDialog($('#book-drawer'));
  const sec = $('#excerpt-view'); if(sec && sec._setCollapsed) sec._setCollapsed(false);
  exState.book = b.title; exState.year = ''; exState.q = ''; exState.shown = 24;
  $('#e-q').value = ''; $('#e-book').value = b.title;
  ensureExcerptsThen(()=>{
    $('#e-year').querySelectorAll('.year-chip').forEach(c=>c.setAttribute('aria-pressed', c.dataset.year === '' ? 'true' : 'false'));
    renderExcerpts();
    if(sec) sec.scrollIntoView({behavior: scrollBehavior(), block:'start'});
  });
}
async function drawerCopy(id){
  const ok = await copyText(bookLink(id));
  const st = $('#bd-status');
  if(st) st.textContent = ok ? '本书链接已复制，发到微信即可直达这一页。' : '自动复制受限，可手动复制：' + bookLink(id);
}
$('#book-drawer').addEventListener('click', e=>{
  const btn = e.target.closest('[data-bd-act]'); if(!btn) return;
  const id = drawerBookId, b = D.catalog.find(x=>x.id===id);
  const act = btn.dataset.bdAct;
  if(act === 'flip') drawerFlip(id);
  else if(act === 'take') openExModal(id);
  else if(act === 'goto'){ closeDialog($('#book-drawer')); requestAnimationFrame(()=>gotoReading(id)); }
  else if(act === 'copy') drawerCopy(id);
  else if(act === 'filter' && b) filterExcerptsToBook(b);
});
function gotoReading(id){
  const sec = $('#reading-view'); if(sec && sec._setCollapsed) sec._setCollapsed(false);
  rState.q = ''; $('#r-q').value = ''; rState.shown = readingBooks.length;
  renderReading();
  const el = document.getElementById('r-'+id);
  if(!el){ const st = $('#bd-status'); if(st) st.textContent = '这本书目前不在在读列表里。'; return; }
  el.scrollIntoView({behavior: scrollBehavior(), block:'center'});
  el.classList.remove('focus-highlight'); void el.offsetWidth; el.classList.add('focus-highlight');
  setTimeout(()=>el.classList.remove('focus-highlight'), 1600);
  flipBook(id, true);
}
async function openFromHash(){
  const h = location.hash;
  const bm = h.match(/^#book=(.+)$/);
  if(bm){
    let id; try{ id = decodeURIComponent(bm[1]); }catch(e){ return false; }
    if(!D.catalog.some(b=>b.id===id)) return false;
    openBookDrawer(id);
    return true;
  }
  const em = h.match(/^#ex=(.+)$/);
  if(em){
    let id; try{ id = decodeURIComponent(em[1]); }catch(e){ return false; }
    if(!exReady){ try{ await loadExcerpts(); }catch(e){ return false; } }
    const ex = excerptById(id); if(!ex) return false;
    openExModal(ex.bookId, id);
    return true;
  }
  return false;
}
window.addEventListener('hashchange', openFromHash);

/* ---------- 留言与痕迹：剪贴板如实反馈，不未完成就报成功 ---------- */
function traceSummaryText(){
  const list = LS.get(TRACE_KEY, []);
  const cnt = {}; for(const r of list) cnt[r.type] = (cnt[r.type]||0)+1;
  const lines = [
    '【梅庵读记 · 访客痕迹】',
    `互动汇总：翻页 ${cnt.flip||0} 次 / 纸条 ${cnt.slip||0} 张 / 带走摘录 ${cnt.take||0} 次 / 批注 ${cnt.margin||0} 条 / 留言 ${cnt.note||0} 条`,
    `时间范围：${list.length ? list[0].t.replace('T',' ').slice(0,19)+' ~ '+list[list.length-1].t.replace('T',' ').slice(0,19) : '暂无'}`,
    '明细：'
  ];
  for(const r of list.slice(-30)){
    lines.push(`- ${r.t.replace('T',' ').slice(0,19)} | ${TYPE_LABEL[r.type]||r.type}${r.book?' | 《'+r.book+'》':''}${r.text ? ' | '+String(r.text).slice(0,160) : ''}`);
  }
  return lines.join('\n');
}
async function copyText(txt){
  if(navigator.clipboard && window.isSecureContext){
    try{ await navigator.clipboard.writeText(txt); return true; }catch(e){}
  }
  try{
    const ta = document.createElement('textarea');
    ta.value = txt; ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
    const host = document.querySelector('dialog[open]') || document.body;
    host.appendChild(ta); ta.select(); ta.setSelectionRange(0, txt.length);
    const ok = document.execCommand('copy'); ta.remove(); return ok;
  }catch(e){ return false; }
}
$('#trace-export').addEventListener('click', ()=>{
  const blob = new Blob([JSON.stringify(LS.get(TRACE_KEY, []), null, 2)], {type:'application/json'});
  const url = URL.createObjectURL(blob), a = document.createElement('a');
  a.href = url; a.download = `梅庵读记-访客痕迹-${new Date().toISOString().slice(0,10)}.json`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(()=>URL.revokeObjectURL(url), 1500);
});
$('#trace-copy').addEventListener('click', async ()=>{
  const ok = await copyText(traceSummaryText());
  $('#trace-status').textContent = ok
    ? '已复制可读的痕迹汇总文本，可直接粘贴到飞书表单或聊天窗口。'
    : '浏览器限制了剪贴板写入：请改用「导出 JSON」，或在「给站主留一句」里手动复制预览文本。';
});

/* ---------- 站内留言弹层：先写，再「复制并打开飞书表单」 ---------- */
const NOTE_DRAFT_KEY = 'weread-note-draft';
function noteDraft(){
  const msg = ($('#note-text').value || '').trim();
  const reading = (localStorage.getItem('weread-monthly-'+D.monthly.month) || '').trim();
  const parts = [];
  if(msg) parts.push('【给站主的留言】', msg, '');
  if(reading) parts.push(`【${D.monthly.month} 的读法】`, reading, '');
  parts.push(traceSummaryText());
  return parts.join('\n');
}
function renderNotePreview(){ const p = $('#note-preview-text'); if(p) p.textContent = noteDraft(); }
function openNoteDialog(){
  // 上一步的「你的读法」可能还在 280ms 防抖窗口里，打开前先落盘，避免留言里漏掉
  const my = $('#my-reading');
  if(my){ try{ localStorage.setItem('weread-monthly-'+D.monthly.month, my.value); }catch(e){} }
  renderNotePreview();
  showDialog($('#note-dialog'));
  requestAnimationFrame(()=>{ const ta = $('#note-text'); if(ta) ta.focus(); });
}
function initNoteDialog(){
  const ta = $('#note-text');
  ta.value = localStorage.getItem(NOTE_DRAFT_KEY) || '';
  ta.addEventListener('input', ()=>{ try{ localStorage.setItem(NOTE_DRAFT_KEY, ta.value); }catch(e){} renderNotePreview(); });
  $('#note-send').addEventListener('click', async ()=>{
    const txt = noteDraft();
    const opened = D.feishuFormUrl ? window.open(D.feishuFormUrl, '_blank', 'noopener') : null;
    const ok = await copyText(txt);
    const st = $('#note-status');
    if(ok){
      st.textContent = '已复制留言和本机痕迹汇总：在飞书表单「想留点什么？」里粘贴并提交即可。' + (opened ? '' : ' 若表单没有弹出，请点上方「直接打开飞书表单」。');
      const noteText = (ta.value.trim() || '（未留言，仅汇总痕迹）').slice(0, 140);
      const prev = LS.get(TRACE_KEY, []).slice(-1)[0];
      if(!prev || prev.type !== 'note' || prev.text !== noteText) pushTrace('note', '', {text:noteText});
      renderNotePreview();
    }else{
      st.textContent = '浏览器拦住了自动复制：请展开下方预览，手动全选复制，粘贴到飞书表单后再提交。';
    }
  });
  $('#note-copy').addEventListener('click', async ()=>{
    const ok = await copyText(noteDraft());
    $('#note-status').textContent = ok ? '留言内容已复制到剪贴板。' : '自动复制受限，请展开下方预览手动复制。';
  });
}

/* ---------- 看板联动（可点日历 / 柱条跳书架）、空状态重置、摘录分享 ---------- */
function initBoardActions(){
  $('#calendar').addEventListener('click', e=>{
    const cell = e.target.closest('button.cal-cell[data-date]'); if(!cell) return;
    const on = cell.getAttribute('aria-pressed') !== 'true';
    document.querySelectorAll('#calendar button.cal-cell').forEach(c=>c.setAttribute('aria-pressed', (c === cell && on) ? 'true' : 'false'));
    const box = $('#cal-detail'); if(!box) return;
    if(!on){ box.textContent = '点某一天，看看那天读了多久。'; return; }
    const day = (D.monthly.days || []).find(d=>d.date === cell.dataset.date);
    if(!day){ box.textContent = ''; return; }
    const [yy,mm,dd] = day.date.split('-').map(Number);
    const week = '日一二三四五六'[new Date(yy, mm-1, dd).getDay()];
    const s = day.seconds;
    box.innerHTML = s === null
      ? `<span>${mm} 月 ${dd} 日 · 周${week} · 还没到</span>`
      : s > 0
        ? `<span>${mm} 月 ${dd} 日 · 周${week} · 阅读 </span><strong>${fmtMin(s)}</strong><span>（${Math.round(s/60)} 分钟）</span>`
        : `<span>${mm} 月 ${dd} 日 · 周${week} · 没有阅读记录</span>`;
  });
  document.addEventListener('click', e=>{
    const bar = e.target.closest('.bar-btn');
    if(bar){
      if(bar.dataset.shelfCat) applyShelfFilter({cat: bar.dataset.shelfCat}, `已按「${bar.dataset.shelfCat}」筛选书架。`);
      else if(bar.dataset.shelfState) applyShelfFilter({state: bar.dataset.shelfState}, `已筛选「${bar.dataset.shelfState}」的书。`);
      return;
    }
    const share = e.target.closest('[data-share-ex]');
    if(share){ e.preventDefault(); shareExcerpt(share.dataset.shareEx); return; }
    const reset = e.target.closest('[data-reset]');
    if(reset){
      const kind = reset.dataset.reset;
      if(kind === 'shelf'){
        shelfState.q = ''; shelfState.cat = ''; shelfState.st = ''; shelfState.shown = SHELF_STEP;
        $('#f-q').value = ''; $('#f-cat').value = ''; $('#f-st').value = '';
        renderShelf();
      }else if(kind === 'excerpts'){
        exState.q = ''; exState.book = ''; exState.year = ''; exState.shown = 24;
        $('#e-q').value = ''; $('#e-book').value = '';
        $('#e-year').querySelectorAll('.year-chip').forEach(c=>c.setAttribute('aria-pressed', c.dataset.year === '' ? 'true' : 'false'));
        ensureExcerptsThen(renderExcerpts);
      }else if(kind === 'reading'){
        rState.q = ''; rState.shown = 12; $('#r-q').value = '';
        renderReading();
      }
    }
  });
}

/* ---------- 弹层通用行为：背景点击关闭、关闭按钮、留言入口、深链 ---------- */
function initDialogs(){
  document.querySelectorAll('dialog').forEach(d=>{
    d.addEventListener('close', ()=>{
      if(!document.querySelector('dialog[open]')) document.documentElement.classList.remove('dialog-open');
      if(d.id === 'book-drawer'){
        drawerBookId = null;
        if(location.hash.startsWith('#book=')) history.replaceState(null, '', location.pathname + location.search);
      }
      if(d.id === 'ex-modal' && location.hash.startsWith('#ex=')){
        history.replaceState(null, '', location.pathname + location.search);
      }
    });
    d.addEventListener('click', e=>{ if(e.target === d) closeDialog(d); });
  });
  document.addEventListener('click', e=>{
    const closer = e.target.closest('[data-close-dialog]');
    if(closer) closeDialog(closer.closest('dialog'));
    const opener = e.target.closest('[data-open-note]');
    if(opener){ e.preventDefault(); openNoteDialog(); }
  });
  document.addEventListener('click', e=>{
    const btn = e.target.closest('[data-book-open]');
    if(btn){ e.preventDefault(); openBookDrawer(btn.dataset.bookOpen); }
  });
}

initCollapsible(); initNavActive(); initProgress(); initToTop(); initDialogs(); initBoardActions();
renderDashboard(); renderShelf(); renderExcerpts(); renderMonthly(); renderReading();
renderTracePanel(); initNoteDialog();
initLazyExcerpts();
openFromHash();
"""


def build_html(data: dict) -> str:
    # 首屏只内嵌元数据、书目、月度与 6 条精选；2559 条摘录走 excerptsUrl 按需加载
    public = {k: v for k, v in data.items() if k != "excerpts"}
    payload = json.dumps(public, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    y = data["monthly"]
    cmp_sign = "+" if y["comparePercent"] > 0 else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>梅庵读记 · 阅读观测台</title>
<meta name="description" content="梅庵读记：从微信读书同步的阅读数据看板、书目索引与摘录流">
<style>{CSS}</style>
</head>
<body>
<div id="read-progress" aria-hidden="true"></div>
<header><div class="wrap head-in">
  <a class="brand" href="#dashboard" aria-label="梅庵读记 · 回到顶部观测台">梅庵读记<small>MEIAN READING NOTES / {html.escape(y['month'])}</small></a>
  <nav aria-label="章节导航">
    <a href="#dashboard">观测台</a><a href="#shelf-view">书架索引</a><a href="#reading-view">在读催读</a>
    <a href="#excerpt-view">摘录流</a><a href="#monthly-view">月度专栏</a><a href="#graph-view">图谱联动</a>
  </nav>
</div></header>

<main class="wrap">
<section id="dashboard" aria-label="01 观测台 · 数据看板">
  <div class="sec-bar"><div style="display:flex;align-items:center;gap:14px">
      <span class="seal" aria-hidden="true">梅庵读记</span><div class="eyebrow">01 / OBSERVATORY · 数据看板</div></div>
    <button class="sec-toggle" type="button" aria-expanded="true" aria-controls="body-dashboard"><span class="chev" aria-hidden="true"></span><span class="lbl">收起</span></button></div>
  <h1>读过的痕迹，<br>留给自己，也留给来访者。</h1>
  <p class="lead" id="m-sub"></p>
  <div class="story-path" aria-label="阅读路径">
    <a class="story-link" href="#shelf-view">先看读了什么</a><span class="sep" aria-hidden="true">→</span>
    <a class="story-link" href="#excerpt-view">翻到一句原文</a><span class="sep" aria-hidden="true">→</span>
    <button class="story-link" type="button" data-open-note>留下一句自己的话</button>
  </div>
  <div class="metrics">
    <div class="metric"><div class="k">书架条目</div><div class="v" id="m-shelf"></div><div class="u">电子书 · 有声书 · 收藏</div></div>
    <div class="metric"><div class="k">历史累计阅读</div><div class="v" id="m-duration"></div><div class="u">公开书目 · 全部时间累计</div></div>
    <div class="metric"><div class="k">本月有效天数</div><div class="v" id="m-days"></div><div class="u">{html.escape(y['month'])} · 日均 {html.escape(y['dayAverageDuration'])}</div></div>
    <div class="metric"><div class="k">摘录总数</div><div class="v" id="m-excerpts"></div><div class="u">原文 · 章节坐标 · 日期</div></div>
  </div>
  <div class="rule"></div>
  <div class="grid-2">
    <div>
      <div class="panel-head"><h3>{html.escape(y['month'])} 阅读节奏</h3><span class="note" id="month-hero"></span></div>
      <div class="calendar" id="calendar"></div>
      <div class="cal-detail" id="cal-detail" role="status" aria-live="polite">点某一天，看看那天读了多久。</div>
      <div class="legend"><span>时长</span><span><i class="l0"></i>0</span><span><i class="l1"></i>&lt;10m</span><span><i class="l2"></i>&lt;30m</span><span><i class="l3"></i>&lt;60m</span><span><i class="l4"></i>≥60m</span></div>
    </div>
    <div>
      <div class="panel-head"><h3>本月时长分布</h3><span class="note">{html.escape(y['preferCategoryWord'])}</span></div>
      <div id="cat-bars"></div>
      <div class="panel-head" style="margin-top:30px"><h3>书架状态分布</h3><span class="note">{data['meta']['shelfTotal']} 条</span></div>
      <div id="state-bars"></div>
      <div class="panel-head" style="margin-top:30px"><h3>本月读得最久</h3><span class="note">TOP 5</span></div>
      <ul class="top-list" id="top-books"></ul>
    </div>
  </div>
</section>

<section id="shelf-view" aria-label="02 书目索引卡">
  <div class="sec-bar"><div class="eyebrow">02 / INDEX CARDS · 书目索引卡</div>
    <button class="sec-toggle" type="button" aria-expanded="true" aria-controls="body-shelf-view"><span class="chev" aria-hidden="true"></span><span class="lbl">收起</span></button></div>
  <h2>书架</h2>
  <p class="lead">按分类、状态或摘录数检索；每张卡的十格刻度对应进度百分比。先翻二十余张，其余慢慢展开。</p>
  <div class="toolbar">
    <input type="search" id="f-q" placeholder="搜书名 / 作者 / 分类" aria-label="搜索书架">
    <select id="f-cat" aria-label="按分类筛选"><option value="">全部分类</option></select>
    <select id="f-st" aria-label="按状态筛选"><option value="">全部状态</option><option>读完</option><option>在读</option><option>未读</option><option>有声书</option><option>收藏入口</option><option>未知</option></select>
    <select id="f-sort" aria-label="书架排序"><option value="date">按最近阅读</option><option value="progress">按进度</option><option value="excerpts">按摘录数</option><option value="title">按书名</option></select>
    <span class="num" role="status" aria-live="polite" style="margin-left:auto;font-size:11px;color:var(--ink-faint)" id="shelf-count"></span>
  </div>
  <div class="cards" id="shelf"></div>
  <div class="center"><button class="btn" id="s-more" type="button">继续展开书架</button><span class="list-end" id="s-end" hidden></span></div>
</section>

<section id="reading-view" aria-label="03 在读催读台">
  <div class="sec-bar"><div class="eyebrow">03 / READING NOW · 在读催读台</div>
    <button class="sec-toggle" type="button" aria-expanded="true" aria-controls="body-reading-view"><span class="chev" aria-hidden="true"></span><span class="lbl">收起</span></button></div>
  <h2>还没读完的书，来访者可以翻一翻</h2>
  <p class="lead">翻一页，随机展开书里的一段原文；夹一张小纸条，或挑一句摘录做成书卷图片带走。想让站主看到，点「给站主留一句」即可。</p>
  <div class="toolbar">
    <span class="num" role="status" aria-live="polite" style="font-size:11px;color:var(--ink-faint)" id="reading-count"></span>
    <input type="search" id="r-q" placeholder="搜在读书名 / 作者" aria-label="搜索在读条目" style="margin-left:auto">
    <button class="btn btn-primary btn-toggle" id="r-feishu" type="button" data-open-note>给站主留一句 ↗</button>
  </div>
  <div class="reading-grid" id="reading"></div>
  <div class="center"><button class="btn" id="r-more" type="button">展开全部在读</button><span class="list-end" id="r-end" hidden></span></div>
</section>

<section id="excerpt-view" aria-label="04 摘录流">
  <div class="sec-bar"><div class="eyebrow">04 / MANUSCRIPT · 摘录流</div>
    <button class="sec-toggle" type="button" aria-expanded="true" aria-controls="body-excerpt-view"><span class="chev" aria-hidden="true"></span><span class="lbl">收起</span></button></div>
  <h2>划线与坐标</h2>
  <p class="lead">只保留原文、章节位置与日期，不替你解释。每张卡片下方那道虚线，是留给来访者的一行批注。</p>
  <div class="toolbar">
    <input type="search" id="e-q" placeholder="搜摘录原文 / 书名" aria-label="搜索摘录">
    <input type="search" id="e-book" list="e-book-list" placeholder="按书名筛选" aria-label="按书目筛选" autocomplete="off"><datalist id="e-book-list"></datalist>
    <span class="num" role="status" aria-live="polite" style="margin-left:auto;font-size:11px;color:var(--ink-faint)" id="e-count"></span>
    <button class="btn btn-toggle" id="e-mode" type="button" aria-pressed="false">切换横排</button>
    <button class="btn btn-primary btn-toggle" id="e-feishu" type="button" data-open-note>给站主留一句 ↗</button>
  </div>
  <div class="year-shelf" id="e-year" role="group" aria-label="按年份筛选"></div>
  <div class="excerpts" id="excerpts"></div>
  <div class="center"><button class="btn" id="e-more" type="button">继续展开</button><span class="list-end" id="e-end" hidden></span></div>
</section>

<section id="monthly-view" aria-label="05 月度专栏">
  <div class="sec-bar"><div class="eyebrow">05 / MONTHLY COLUMN · {html.escape(y['month'])}</div>
    <button class="sec-toggle" type="button" aria-expanded="true" aria-controls="body-monthly-view"><span class="chev" aria-hidden="true"></span><span class="lbl">收起</span></button></div>
  <h2>当月阅读情况与分析</h2>
  <p class="lead">{html.escape(y['month'])} 的节奏与摘录精选；数字来自当月接口，主题观察由助手起草、待作者审定，不替读者下结论。</p>
  <div class="monthly-layout">
    <div>
      <div class="panel-head"><h3>本月读数</h3><span class="note">{html.escape(y['month'])}</span></div>
      <ul class="top-list">
        <li><span>有效阅读</span><span class="n">{y['readDays']} 天 · 本月累计 {html.escape(y['totalDuration'])}</span></li>
        <li><span>日均时长</span><span class="n">{html.escape(y['dayAverageDuration'])} · 环比 {cmp_sign}{y['comparePercent']}%</span></li>
        <li><span>读过 / 读完</span><span class="n">{html.escape(y['readBooks'])} / {html.escape(y['finishedBooks'])}</span></li>
        <li><span>新增笔记</span><span class="n">{y['notesCount']} 条</span></li>
        <li><span>阅读字数</span><span class="n">{y['wordCount']:,} 字</span></li>
        <li><span>偏好分类</span><span class="n">{html.escape(y['preferCategoryWord'])}</span></li>
      </ul>
      <div class="note-box"><div class="eyebrow">主题观察 · AI 初稿 / 待作者审定</div><div id="month-observation"></div></div>
      <div class="blank-area"><div class="eyebrow" style="margin-bottom:8px">你的读法 · 留给来访者</div>
        <textarea id="my-reading" aria-label="写下你的阅读感受" placeholder="这一个月，哪一句与你相遇？"></textarea>
        <div class="save"><span>自动保存在本机 · 接受美学，阐释权交还读者</span>
          <button class="link-btn" type="button" data-open-note>连同留言发给站主 ↗</button></div></div>
    </div>
    <div>
      <div class="panel-head"><h3>当月摘录精选</h3><span class="note">FROM {html.escape(y['month'])}</span></div>
      <div id="month-featured"></div>
    </div>
  </div>
</section>

<section id="graph-view" data-default-collapsed="1" aria-label="06 图谱联动">
  <div class="sec-bar"><div class="eyebrow">06 / KNOWLEDGE GRAPH · 图谱联动</div>
    <button class="sec-toggle" type="button" aria-expanded="false" aria-controls="body-graph-view"><span class="chev" aria-hidden="true"></span><span class="lbl">展开</span></button></div>
  <h2>从阅读到基础知识图谱</h2>
  <p class="lead">标签体系尚未整理，此处暂不展示主题节点；待与「01 AI时代的基础知识图谱学习」确定标签口径后再挂接，不预填未经整理的标签。</p>
  <div class="metrics metrics-3">
    <div class="metric"><div class="k">可联动书目</div><div class="v">{data['meta']['shelfTotal']}</div><div class="u">来自书单台账</div></div>
    <div class="metric"><div class="k">可联动摘录</div><div class="v">{data['meta']['totalExcerpts']}</div><div class="u">来自摘录库</div></div>
    <div class="metric"><div class="k">标签体系</div><div class="v">待建</div><div class="u">飞书底座字段已就绪</div></div>
  </div>
</section>

<section id="trace-view" data-default-collapsed="1" aria-label="07 访客痕迹">
  <div class="sec-bar"><div class="eyebrow">07 / VISITOR TRACE · 访客痕迹（站主）</div>
    <button class="sec-toggle" type="button" aria-expanded="false" aria-controls="body-trace-view"><span class="chev" aria-hidden="true"></span><span class="lbl">展开</span></button></div>
  <div class="trace-panel">
    <h2>来访者留下的痕迹</h2>
    <p class="lead" style="margin-bottom:12px">翻页、纸条、带走摘录会先记在本机浏览器；点「给站主留一句」会先打开站内留言框，写好后再复制并打开飞书表单，粘贴提交后写入站主的访客痕迹表。</p>
    <div class="num" id="trace-status" style="font-size:11px;color:var(--ink-soft);margin-bottom:14px"></div>
    <div class="metrics" id="trace-summary"></div>
    <ul class="trace-list" id="trace-list"></ul>
    <div class="row">
      <button class="btn btn-primary" id="trace-feishu" type="button" data-open-note>给站主留一句 ↗</button>
      <button class="btn btn-toggle" id="trace-export" type="button">导出 JSON</button>
      <button class="btn btn-toggle" id="trace-copy" type="button">复制汇总文本</button>
      <a class="trace-link" style="font-size:11px;display:inline-flex;align-items:center;min-height:44px" href="{FEISHU_FORM_URL}" target="_blank" rel="noopener">直接打开飞书表单</a>
      <span class="num" style="font-size:10px;color:var(--ink-faint);margin-left:auto">不采集身份信息 · 不含阅读统计</span>
    </div>
  </div>
</section>
</main>

<dialog class="modal" id="ex-modal" aria-labelledby="ex-modal-title">
  <div class="modal-in">
    <div class="modal-head"><span id="ex-modal-title">带走一句</span><button id="ex-close" type="button" data-close-dialog aria-label="关闭">×</button></div>
    <div class="modal-pick">
      <div class="hint">挑一条摘录，生成竖排书卷图片（PNG）。手机可长按图片保存，或点「分享」直接发给朋友。</div>
      <div id="ex-pick-list" role="group" aria-label="可选摘录"></div>
    </div>
    <div class="modal-preview">
      <canvas id="ex-canvas" width="1080" height="1440" aria-hidden="true"></canvas>
      <img id="ex-preview" alt="摘录书卷图片预览" hidden>
      <div class="preview-actions">
        <button class="dl-btn" id="ex-download" type="button">下载图片（PNG）</button>
        <button class="btn btn-toggle" id="ex-share" type="button" hidden>分享</button>
        <button class="btn btn-toggle" id="ex-link" type="button">复制这一句的链接</button>
      </div>
      <div class="dl-tip">手机长按上方图片可保存到相册<br>或点「分享」直接发给朋友</div>
    </div>
  </div>
</dialog>

<dialog class="drawer" id="book-drawer" aria-labelledby="bd-title">
  <div class="drawer-head">
    <div class="eyebrow">BOOK PAGE · 书页</div>
    <button class="drawer-close" id="bd-close" type="button" data-close-dialog aria-label="关闭书页">×</button>
  </div>
  <div class="drawer-body" id="bd-body"></div>
</dialog>

<dialog class="note-dialog" id="note-dialog" aria-labelledby="note-title">
  <div class="note-in">
    <div class="modal-head"><span id="note-title">给站主留一句</span><button type="button" data-close-dialog aria-label="关闭">×</button></div>
    <div class="note-body">
      <p class="hint">写下想说的话，点「复制留言并打开飞书表单」：留言和你在本机的痕迹汇总会自动复制，到飞书表单里粘贴提交即可。不采集身份信息。</p>
      <label for="note-text">留言</label>
      <textarea id="note-text" placeholder="比如：在《…》哪一页停住了；想推荐站主读什么；或者只是路过打个招呼。"></textarea>
      <div class="note-actions">
        <button class="btn btn-primary" id="note-send" type="button">复制留言并打开飞书表单 ↗</button>
        <button class="btn btn-toggle" id="note-copy" type="button">只复制留言</button>
        <a class="trace-link" style="font-size:11px;display:inline-flex;align-items:center;min-height:44px" href="{FEISHU_FORM_URL}" target="_blank" rel="noopener">直接打开飞书表单 ↗</a>
      </div>
      <div class="note-status" id="note-status" role="status" aria-live="polite"></div>
      <details class="note-preview"><summary>将提交的内容预览（可手动复制）</summary><pre id="note-preview-text"></pre></details>
    </div>
  </div>
</dialog>
<footer><div class="wrap">
  <div>梅庵读记 · 唯一数据源来自微信读书同步 · 生成时间 {html.escape(data['meta']['generatedAt'])}　<a href="#trace-view">访客痕迹</a>　<button class="link-btn" type="button" data-open-note>给站主留一句 ↗</button></div>
  <details class="data-note"><summary>数据说明与口径（点击展开）</summary>
    <p>截至 {html.escape(data['meta']['generatedAt'])} 同步：{data['meta']['chapterResolved']}/{data['meta']['totalExcerpts']} 条公开摘录带章节坐标；公开范围已排除 {data['meta']['excludedBooks']} 本个人导入文档及其 {data['meta']['excludedExcerpts']} 条摘录。</p>
    <p>时长口径分两处：「历史累计阅读」为公开书目单本时长之和（全部时间）；「本月累计」为微信读书月报接口的原始汇总，无法按单本剥离导入文档的当日时长。书架、在读台、摘录流与本月 TOP5 均已排除个人导入文档。访客翻页、纸条与批注仅存本机浏览器，主动提交飞书表单才会发送给站主。</p>
    <p>摘录库共 {data['meta']['totalExcerpts']} 条，按需加载：首屏只带概览、书目与当月精选，滚到在读台或摘录流（或点开互动）时再取回全文；取回后由浏览器缓存，下次不必重下。</p>
  </details>
</div></footer>
<button type="button" id="to-top" aria-label="回到顶部">↑</button>
<div id="toast" role="status" aria-live="polite"></div>
<script>window.__READING_DATA__ = {payload};</script>
<script>{JS}</script>
</body>
</html>
"""


def verify_dom_ids(page: str) -> None:
    """构建期前置拦截：DOM id / 锚点 / aria-controls / 响应式与可访问性护栏。

    把「渲染时静默中断」「手机端横向溢出」「触控热区退化」拦在构建阶段，
    而不是等发布上线后再靠肉眼或截图发现。
    """
    scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
    if not scripts:
        raise RuntimeError("页面缺少前端脚本")
    script = scripts[-1]
    # JS 动态生成的 id（body-<section id>）按对应 section 校验
    defined = set(re.findall(r'id="([^"]+)"', page))
    section_ids = set(re.findall(r'<section id="([^"]+)"', page))
    defined |= {'body-' + sid for sid in section_ids}
    # 书页抽屉由 JS 渲染进 #bd-body 的动态 id
    defined |= {'bd-title', 'bd-status', 'bd-passage'}
    used = set(re.findall(r"\$\('#([A-Za-z0-9_-]+)'\)", script))
    used |= set(re.findall(r"getElementById\('([A-Za-z0-9_-]+)'\)", script))
    used |= set(re.findall(r'aria-controls="([^"]+)"', page))
    used |= set(re.findall(r'href="#([A-Za-z0-9_-]+)"', page))
    missing = sorted(used - defined)
    if missing:
        raise RuntimeError(f"脚本或链接引用了不存在的 DOM id: {missing}")

    style = re.search(r"<style>(.*?)</style>", page, re.S)
    css = style.group(1) if style else ""
    for token, why in [
        ("minmax(0,1fr)", "网格列必须允许收缩，防止大数字撑破 390px 视口"),
        ("clamp(", "大号指标字号需随视口收缩"),
        ("min-height:44px", "交互控件需满足 44px 触控热区"),
        ("overflow-x:clip", "横向溢出兜底"),
    ]:
        if token not in css:
            raise RuntimeError(f"CSS 防回归护栏缺失 {token!r}：{why}")
    if re.search(r"\.metrics[^{]*\{[^}]*repeat\(\d+,1fr\)", css):
        raise RuntimeError("metrics 不得使用 repeat(N,1fr)，必须 minmax(0,1fr)")
    if re.search(r'class="metrics[^"]*"[^>]*style="[^"]*repeat\(\d+,1fr\)', page):
        raise RuntimeError("页面存在内联 repeat(N,1fr) 指标网格")

    aria_count = len(re.findall(r"\baria-[a-z-]+=", page))
    if aria_count < 30:
        raise RuntimeError(f"可访问性属性过少（{aria_count}），请补齐 aria-label / aria-controls")
    if re.search(r"(?<!本月)累计 \$\{esc\(Y\.totalDuration\)\}", script) or \
       re.search(r"(?<!本月)累计 \{html\.escape\(y\['totalDuration'\]\)\}", page):
        raise RuntimeError("时长口径回归：本月读数必须带「本月累计」时间定语")

    # 交互与可访问性护栏：原生 dialog、整卡热区、图片预览与分享、留言闭环
    for token, why in [
        ('<dialog class="modal" id="ex-modal"', "带走一句弹层必须使用原生 <dialog>（焦点圈定 / Esc / 背景锁定）"),
        ('<dialog class="drawer" id="book-drawer"', "缺少书页抽屉 <dialog>"),
        ('<dialog class="note-dialog" id="note-dialog"', "缺少站内留言 <dialog>"),
        ('id="ex-preview"', "摘录预览必须是 <img>，手机才能长按保存与系统分享"),
        ('data-book-open', "书架卡 / TOP5 / 摘录出处缺少打开书页抽屉的入口"),
        ('async function copyText(', "剪贴板写入必须异步等待真实结果，禁止未完成就报成功"),
        ('data-open-note', "缺少统一的站内留言入口"),
        ('navigator.canShare', "缺少系统分享能力的可用性判断"),
    ]:
        if token not in page:
            raise RuntimeError(f"交互护栏缺失 {token!r}：{why}")
    if re.search(r'<div class="modal"', page):
        raise RuntimeError("页面仍有手写 div 弹层，必须改用原生 <dialog>")
    if 'jump-link' in page:
        raise RuntimeError("书架卡仍残留 30×13px 的小号「去催读」链接（应整卡可点并打开书页抽屉）")
    if 'sendToFeishu' in script:
        raise RuntimeError("留言不应再直接跳飞书，应经站内留言弹层")
    if re.search(r"modal[^\n]*classList\.(add|remove)\('open'\)", script):
        raise RuntimeError("弹层开关不得再手动切 .open class，应通过 showModal()/close() 完成")

    # P1 / P2 护栏：看板联动、可点日历、书目搜索、深链分享、撤销、防抖、回顶、可访问性
    for token, why in [
        ('id="to-top"', "缺少回到顶部入口"),
        ('id="toast"', "缺少统一轻提示区域（纸条撤销 / 复制反馈）"),
        ('id="cal-detail"', "缺少日期点选后的明细行"),
        ('id="e-book-list"', "缺少书目筛选的 datalist"),
        ('list="e-book-list"', "书目筛选必须是可输入的搜索框 + datalist，不能再退回 169 项巨型下拉"),
        ('id="ex-link"', "带走一句缺少「复制这一句的链接」"),
        ('id="s-end"', "书架缺少「已全部显示」提示位"),
        ('id="e-end"', "摘录流缺少「已全部显示」提示位"),
        ('id="r-end"', "在读台缺少「已全部显示」提示位"),
        ('async function shareExcerpt(', "缺少摘录深链分享实现"),
        ('data-share-ex', "摘录卡缺少分享这一句的入口"),
        ('function excerptLink(', "缺少 #ex= 摘录深链生成"),
        ('function openFromHash(', "缺少 #book= / #ex= 深链解析"),
        ('initBoardActions', "缺少看板联动 / 空状态重置初始化"),
        ('const matchCat =', "看板父分类柱条无法匹配书架子分类"),
        ('compositionstart', "搜索输入未处理中文输入法合成"),
        ('debounce(', "搜索与本地保存未做防抖"),
        ('function showToast(', "缺少统一轻提示实现"),
        ('initToTop', "缺少回到顶部按钮初始化"),
        ('data-reset="shelf"', "书架空状态缺少清除筛选出口"),
        ('data-reset="excerpts"', "摘录流空状态缺少清除筛选出口"),
        ('data-reset="reading"', "在读台空状态缺少清除搜索出口"),
        ('scrollBehavior', "JS 滚动未统一尊重 reduced-motion"),
    ]:
        if token not in page and token not in script:
            raise RuntimeError(f"P1/P2 护栏缺失 {token!r}：{why}")
    for token, why in [
        (":focus-visible{outline:", "缺少统一 :focus-visible 焦点框"),
        (".btn:active", "缺少按钮按下态 :active"),
        (".bar-btn", "缺少可点柱条样式"),
        (".cal-detail", "缺少日历明细行样式"),
        (".list-end", "缺少「已全部显示」样式"),
        ("#to-top", "缺少回到顶部按钮样式"),
        ("#toast{", "缺少轻提示样式"),
        (".ex-share-btn", "缺少摘录分享按钮样式"),
    ]:
        if token not in css:
            raise RuntimeError(f"P1/P2 样式护栏缺失 {token!r}：{why}")
    if re.search(r'<select id="e-book"', page):
        raise RuntimeError("摘录流书目筛选退回了巨型下拉框")
    if "force-cache" in script:
        raise RuntimeError("excerpts 资产地址已带 ?v= 指纹，不得再 force-cache（会拿旧版摘录配新页面）")
    if "来访者已替你翻了" in page or "来访者已替你翻了" in script:
        raise RuntimeError("翻页数文案仍把本机记录说成「来访者」，且自动翻页不该计入")
    if len(re.findall(r'aria-live="polite"', page)) < 4:
        raise RuntimeError("列表计数与提示缺少 aria-live 播报")
    if not re.search(r'"excerptsUrl":"assets/excerpts\.json\?v=[0-9a-f]{8}"', page):
        raise RuntimeError("按需资产地址必须带 ?v=<内容指纹>，否则发版后可能命中旧缓存")

    # 按需加载护栏：防止首屏重新塞回整个摘录库（历史上是 992KB 单文件）
    m = re.search(r"window\.__READING_DATA__ = (\{.*?\});\s*</script>", page, re.S)
    if not m:
        raise RuntimeError("页面缺少内嵌首屏数据")
    payload_text = m.group(1)
    if re.search(r'"excerpts"\s*:', payload_text):
        raise RuntimeError("首屏 payload 不得内嵌 excerpts 数组，必须走 excerptsUrl 按需加载")
    if '"excerptsUrl"' not in payload_text:
        raise RuntimeError("首屏 payload 缺少 excerptsUrl")
    payload_bytes = len(payload_text.encode("utf-8"))
    if payload_bytes > FIRST_SCREEN_BUDGET:
        raise RuntimeError(
            f"首屏内嵌数据 {payload_bytes} B 超过预算 {FIRST_SCREEN_BUDGET} B，请把大字段移到按需资产")
    for token, why in [
        ("initLazyExcerpts", "缺少摘录按需加载触发器"),
        ("EX_COLS", "缺少摘录资产列名映射（防止数组列序漂移）"),
        ("data-act=\"retry-excerpts\"", "缺少加载失败后的重试入口"),
    ]:
        if token not in script and token not in page:
            raise RuntimeError(f"按需加载护栏缺失 {token!r}：{why}")


def write_excerpts_asset(data: dict) -> dict:
    """把公开摘录写成独立 JSON（列名 + 行数组），由前端按需 fetch。

    不把 generatedAt 写进变化字段之外的东西，保证同一批数据重复构建产物字节一致。
    """
    rows = [[x["id"], x["bookId"], x["book"], x["chapter"],
             1 if x["chapterResolved"] else 0, x["text"], x["date"]]
            for x in data["excerpts"]]
    # 内容指纹：摘录地址带上 ?v=<hash>，发版后浏览器不会拿旧缓存配新页面
    body = json.dumps({"cols": EXCERPTS_COLS, "rows": rows}, ensure_ascii=False, separators=(",", ":"))
    version = hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]
    asset = {
        "v": 1,
        "version": version,
        "generatedAt": data["meta"]["generatedAt"],
        "count": len(rows),
        "cols": EXCERPTS_COLS,
        "rows": rows,
    }
    EXCERPTS_OUT.parent.mkdir(parents=True, exist_ok=True)
    EXCERPTS_OUT.write_text(
        json.dumps(asset, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return asset


def verify_excerpt_asset(data: dict, asset: dict) -> None:
    """外置摘录资产的口径与隐私校验，防止出现首屏与外置两份不一致。"""
    cols, rows = asset["cols"], asset["rows"]
    if not re.fullmatch(r"[0-9a-f]{8}", str(asset.get("version", ""))):
        raise RuntimeError(f"摘录资产缺少内容指纹 version: {asset.get('version')!r}")
    if cols != EXCERPTS_COLS:
        raise RuntimeError(f"摘录资产列名不一致: {cols}")
    if asset["count"] != len(rows) or len(rows) != data["meta"]["totalExcerpts"]:
        raise RuntimeError(
            f"摘录资产条数不一致: count={asset['count']} rows={len(rows)} meta={data['meta']['totalExcerpts']}")
    idx = {c: i for i, c in enumerate(cols)}
    if any(str(r[idx["bookId"]]).startswith("CB_") for r in rows):
        raise RuntimeError("摘录资产混入了个人导入书（CB_ 前缀），违反公开范围约束")
    resolved = sum(int(r[idx["chapterResolved"]]) for r in rows)
    if resolved != data["meta"]["chapterResolved"]:
        raise RuntimeError(f"章节坐标计数不一致: asset={resolved} meta={data['meta']['chapterResolved']}")


def main() -> None:
    data = build_payload()
    asset = write_excerpts_asset(data)
    verify_excerpt_asset(data, asset)
    # 先写摘录资产拿到内容指纹，再把带 ?v= 的地址写进首屏
    data["excerptsUrl"] = f"{EXCERPTS_URL}?v={asset['version']}"
    page = build_html(data)
    verify_dom_ids(page)
    OUT.write_text(page, encoding="utf-8")
    print(json.dumps({
        "output": str(OUT),
        "bytes": OUT.stat().st_size,
        "catalog": len(data["catalog"]),
        "excerpts": len(data["excerpts"]),
        "excerpts_asset": str(EXCERPTS_OUT),
        "excerpts_asset_bytes": EXCERPTS_OUT.stat().st_size,
        "monthly": data["monthly"]["month"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
