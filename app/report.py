# -*- coding: utf-8 -*-
"""주간/기간 리포트 생성 (마크다운 → courseWiki/리포트/, 웹에서도 동일 데이터 표시)."""
from __future__ import annotations

from datetime import date

from . import db

REPORT_DIR = db.WIKI_DIR / "리포트"


def build_report_data(conn, days: int = 7) -> dict:
    cur = {r["term"]: r for r in db.top_keywords(conn, days=days, limit=15)}
    prev_rows = conn.execute(
        """
        SELECT k.term, COUNT(*) AS mentions
        FROM article_keywords ak
        JOIN keywords k ON k.id=ak.keyword_id AND k.status='active'
        JOIN articles a ON a.id=ak.article_id
        WHERE a.published_at >= datetime('now', ?) AND a.published_at < datetime('now', ?)
        GROUP BY k.id
        """,
        (f"-{days * 2} days", f"-{days} days"),
    ).fetchall()
    prev = {r["term"]: r["mentions"] for r in prev_rows}
    top = [
        {"term": t, "category": r["category"], "mentions": r["mentions"],
         "n_sources": r["n_sources"], "prev": prev.get(t, 0),
         "delta": r["mentions"] - prev.get(t, 0)}
        for t, r in cur.items()
    ]
    rising = sorted([x for x in top if x["delta"] > 0], key=lambda x: -x["delta"])[:5]
    n_articles = conn.execute(
        "SELECT COUNT(*) AS n FROM articles WHERE published_at >= datetime('now', ?)",
        (f"-{days} days",),
    ).fetchone()["n"]
    official = conn.execute(
        """
        SELECT a.title, a.url, a.published_at, s.name AS source_name
        FROM articles a JOIN sources s ON s.id=a.source_id
        WHERE s.tier='T1' AND a.published_at >= datetime('now', ?)
        ORDER BY a.published_at DESC LIMIT 12
        """,
        (f"-{days} days",),
    ).fetchall()
    candidates = conn.execute(
        "SELECT term, note FROM keywords WHERE status='candidate' ORDER BY id DESC LIMIT 15"
    ).fetchall()
    per_source = conn.execute(
        """
        SELECT s.name, s.tier, COUNT(a.id) AS n
        FROM sources s LEFT JOIN articles a
             ON a.source_id=s.id AND a.published_at >= datetime('now', ?)
        WHERE s.active=1 GROUP BY s.id ORDER BY n DESC
        """,
        (f"-{days} days",),
    ).fetchall()
    return {"days": days, "n_articles": n_articles, "top": top, "rising": rising,
            "official": official, "candidates": candidates, "per_source": per_source}


def write_report_md(conn, days: int = 7) -> str:
    d = build_report_data(conn, days)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    today = date.today()
    path = REPORT_DIR / f"{today.strftime('%Y%m%d')}-최근{days}일-트렌드리포트.md"
    L = [
        "---",
        f"title: 트렌드 리포트 (최근 {days}일)",
        f"created: {today.isoformat()}",
        "tags: [clippingnews, 리포트]",
        "---",
        "",
        f"# 금융·AI·IT 트렌드 리포트 — 최근 {days}일",
        f"- 생성일: {today.isoformat()} · 수집 기사 {d['n_articles']}건",
        "",
        "## 급상승 키워드",
    ]
    if d["rising"]:
        L += [f"- **{x['term']}** {x['prev']}→{x['mentions']}건 (+{x['delta']})" for x in d["rising"]]
    else:
        L.append("- (직전 기간 대비 상승 키워드 없음)")
    L += ["", "## 상위 키워드", "", "| 키워드 | 분류 | 언급 | 소스 수 | 직전 대비 |", "|---|---|---|---|---|"]
    for x in d["top"]:
        sign = f"+{x['delta']}" if x["delta"] > 0 else str(x["delta"])
        L.append(f"| [[{x['term']}]] | {x['category']} | {x['mentions']} | {x['n_sources']} | {sign} |")
    L += ["", "## 공식 발표 (T1 소스)"]
    L += [f"- [{o['title']}]({o['url']}) — {o['source_name']}, {(o['published_at'] or '')[:10]}"
          for o in d["official"]] or ["- (없음)"]
    if d["candidates"]:
        L += ["", "## 새로 발견된 후보 키워드 (검토 필요)"]
        L += [f"- {c['term']} — {c['note']}" for c in d["candidates"]]
    L += ["", "> 자동 생성: ClippingNews · 원문 저작권은 각 발행처에 있음", ""]
    path.write_text("\n".join(L), encoding="utf-8")
    print(f"[report] {path}")
    return str(path)
