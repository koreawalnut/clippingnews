# -*- coding: utf-8 -*-
"""courseWiki(Obsidian) 키워드 노트 생성.

- 키워드별 노트: courseWiki/키워드/<용어>.md
- 프런트매터 + 언급 통계 + 최근 기사 링크 + 동시언급 기반 [[연관 키워드]]
- '## 개념 정리' 섹션의 수동 작성 내용(manual 마커 사이)은 재생성 시 보존
"""
from __future__ import annotations

import re
from datetime import date

from . import db

KEYWORD_DIR = db.WIKI_DIR / "키워드"
MANUAL_START = "<!-- manual:start -->"
MANUAL_END = "<!-- manual:end -->"
_INVALID_FN = re.compile(r'[\\/:*?"<>|]')


def safe_name(term: str) -> str:
    return _INVALID_FN.sub("-", term).strip()


def _existing_manual(path) -> str:
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8")
    m = re.search(re.escape(MANUAL_START) + r"(.*?)" + re.escape(MANUAL_END), text, re.S)
    return m.group(1).strip() if m else ""


def write_keyword_note(conn, keyword_id: int) -> str | None:
    kw = conn.execute("SELECT * FROM keywords WHERE id=?", (keyword_id,)).fetchone()
    if not kw:
        return None
    KEYWORD_DIR.mkdir(parents=True, exist_ok=True)
    path = KEYWORD_DIR / f"{safe_name(kw['term'])}.md"

    m30 = conn.execute(
        "SELECT COUNT(*) AS n FROM article_keywords ak JOIN articles a ON a.id=ak.article_id "
        "WHERE ak.keyword_id=? AND a.published_at >= datetime('now','-30 days')",
        (keyword_id,),
    ).fetchone()["n"]
    m7 = conn.execute(
        "SELECT COUNT(*) AS n FROM article_keywords ak JOIN articles a ON a.id=ak.article_id "
        "WHERE ak.keyword_id=? AND a.published_at >= datetime('now','-7 days')",
        (keyword_id,),
    ).fetchone()["n"]
    articles = db.articles_for_keyword(conn, keyword_id, limit=15)
    related = db.related_keywords(conn, keyword_id, days=90, limit=8)
    manual = _existing_manual(path) or "(여기에 개념 정리를 작성하세요 — 재생성해도 이 구간은 보존됩니다)"

    lines = [
        "---",
        f"title: {kw['term']}",
        f"category: {kw['category'] or '미분류'}",
        f"updated: {date.today().isoformat()}",
        f"mentions_7d: {m7}",
        f"mentions_30d: {m30}",
        "tags: [clippingnews]",
        "---",
        "",
        f"# {kw['term']}",
        "",
        "## 개념 정리",
        MANUAL_START,
        manual,
        MANUAL_END,
        "",
    ]
    if kw["concept_md"]:
        model = kw["concept_model"] or "LLM"
        updated = (kw["concept_updated"] or "")[:10]
        lines += [f"## AI 개념 정리 (자동 생성 · {model} · {updated})",
                  kw["concept_md"], ""]
    lines += [
        "## 언급 동향",
        f"- 최근 7일 {m7}건 / 최근 30일 {m30}건 (수집 소스 기준)",
        "",
        "## 최근 기사",
    ]
    for a in articles:
        d = (a["published_at"] or "")[:10]
        lines.append(f"- [{a['title']}]({a['url']}) — {a['source_name']} ({a['tier']}), {d}")
    if not articles:
        lines.append("- (관련 기사 없음)")
    lines += ["", "## 연관 키워드"]
    if related:
        lines.append(" ".join(f"[[{safe_name(r['term'])}]]" for r in related))
    else:
        lines.append("- (동시 언급 데이터 부족)")
    lines += ["", "> 자동 생성: ClippingNews · 원문 저작권은 각 링크의 발행처에 있음", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)


def write_all_notes(conn, days: int = 30, min_mentions: int = 3) -> list[str]:
    """최근 언급이 일정 수 이상인 활성 키워드의 노트를 일괄 생성/갱신."""
    rows = db.top_keywords(conn, days=days, limit=200)
    out = []
    for r in rows:
        if r["mentions"] >= min_mentions:
            p = write_keyword_note(conn, r["id"])
            if p:
                out.append(p)
    print(f"[wiki] 노트 {len(out)}건 생성/갱신 → {KEYWORD_DIR}")
    return out
