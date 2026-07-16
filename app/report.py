# -*- coding: utf-8 -*-
"""주간/기간 리포트 생성 (마크다운 → courseWiki/리포트/, 웹에서도 동일 데이터 표시)."""
from __future__ import annotations

import re
from datetime import timedelta

from . import db
from .keywords import STOPWORDS

REPORT_DIR = db.WIKI_DIR / "리포트"


def _date_axis(days: int) -> list[str]:
    """오늘(KST) 포함 최근 days일의 고정 날짜축 (미래 발행일 오염 방지, 빈 날짜 0 채움용)."""
    today = db.kst_today()
    return [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]


BASE_DAYS = 28      # 급등 기준선: 현재 기간 직전 4주
SMOOTH = 0.002      # 점유율 평활상수 — 기준선 0(신규)일 때 점수 폭주 방지
MIN_MENTIONS = 5    # 급등 후보 최소 언급 수(노이즈 컷)


def _rising_keywords(conn, days: int, limit: int = 8) -> tuple[list[dict], int]:
    """자기 기준선 대비 점유율 급등 키워드.

    절대 증가량 기준은 상시 대형 키워드(코스피 등)가 항상 이기므로,
    '전체 태깅 중 점유율'을 직전 4주 자기 평균과 비교해 수집량 변동을 보정하고
    평소보다 유난히 뜨거운 키워드만 고른다. score=(이번-평소)/(평소+평활).
    반환: (급등 목록, 기준선 총 태깅 수 — 적으면 화면에서 불안정 경고용)."""
    cur_rows = conn.execute(
        """
        SELECT k.id, k.term, k.category, COUNT(*) AS mentions,
               COUNT(DISTINCT a.source_id) AS n_sources
        FROM article_keywords ak
        JOIN keywords k ON k.id=ak.keyword_id AND k.status='active'
        JOIN articles a ON a.id=ak.article_id
        WHERE a.published_at >= datetime('now', ?)
        GROUP BY k.id HAVING mentions >= ?
        """,
        (f"-{days} days", MIN_MENTIONS)).fetchall()
    cur_total = conn.execute(
        """
        SELECT COUNT(*) AS n FROM article_keywords ak
        JOIN keywords k ON k.id=ak.keyword_id AND k.status='active'
        JOIN articles a ON a.id=ak.article_id
        WHERE a.published_at >= datetime('now', ?)
        """,
        (f"-{days} days",)).fetchone()["n"]
    base_rows = conn.execute(
        """
        SELECT k.term, COUNT(*) AS mentions FROM article_keywords ak
        JOIN keywords k ON k.id=ak.keyword_id AND k.status='active'
        JOIN articles a ON a.id=ak.article_id
        WHERE a.published_at >= datetime('now', ?) AND a.published_at < datetime('now', ?)
        GROUP BY k.id
        """,
        (f"-{days + BASE_DAYS} days", f"-{days} days")).fetchall()
    base = {r["term"]: r["mentions"] for r in base_rows}
    base_total = sum(base.values())

    out = []
    for r in cur_rows:
        cur_share = r["mentions"] / cur_total if cur_total else 0
        base_m = base.get(r["term"], 0)
        base_share = base_m / base_total if base_total else 0
        score = (cur_share - base_share) / (base_share + SMOOTH)
        if score <= 0:
            continue
        out.append({
            "id": r["id"], "term": r["term"], "category": r["category"],
            "mentions": r["mentions"], "n_sources": r["n_sources"],
            # 표시용: 기준선 언급을 현재 기간 길이로 환산(단위 맞춤)
            "base_scaled": round(base_m * days / BASE_DAYS),
            "ratio": cur_share / (base_share + SMOOTH),
            "is_new": base_m == 0,
            "score": score,
        })
    out.sort(key=lambda x: -x["score"])
    return out[:limit], base_total


def _category_groups(cats: list, cat_options: list[dict]) -> list[dict]:
    """원본 카테고리별 언급을 categories.yaml 대분류(그룹)로 접어 고정 색 슬롯을 부여.

    슬롯은 그룹의 yaml 등장 순서(1..N)로 고정 → 리포트마다 같은 그룹이 늘 같은 색.
    그룹에 속하지 않은 카테고리는 '기타'(회색, slot=None)로 합산.
    도넛 표시용으로 값 내림차순 정렬하되 '기타'는 항상 맨 뒤."""
    cat_to_slot: dict[str, int] = {}
    by_slot: dict[int, dict] = {}
    for i, opt in enumerate(cat_options, 1):
        by_slot[i] = {"name": opt["group"], "slot": i, "value": 0, "n_kw": 0}
        for c in opt["cats"]:
            cat_to_slot[c] = i
    other = {"name": "기타", "slot": None, "value": 0, "n_kw": 0}
    for c in cats:
        slot = cat_to_slot.get(c["category"])
        tgt = by_slot.get(slot, other)
        tgt["value"] += c["mentions"]
        tgt["n_kw"] += c["n_kw"]
    groups = [g for g in list(by_slot.values()) + [other] if g["value"] > 0]
    groups.sort(key=lambda g: (g["slot"] is None, -g["value"]))
    return groups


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
        {"id": r["id"], "term": t, "category": r["category"], "mentions": r["mentions"],
         "n_sources": r["n_sources"], "prev": prev.get(t, 0),
         "delta": r["mentions"] - prev.get(t, 0)}
        for t, r in cur.items()
    ]
    rising, base_total = _rising_keywords(conn, days)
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
        "SELECT id, term, note FROM keywords WHERE status='candidate' ORDER BY id DESC LIMIT 15"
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

    # ── 차트용 데이터 ──
    dates = _date_axis(days)
    daily_raw = {r["d"]: r["n"] for r in conn.execute(
        "SELECT date(published_at, '+9 hours') d, COUNT(*) n FROM articles "
        "WHERE published_at >= datetime('now', ?) GROUP BY d",
        (f"-{days} days",)).fetchall()}
    daily = [(d, daily_raw.get(d, 0)) for d in dates]

    prev_articles = conn.execute(
        "SELECT COUNT(*) AS n FROM articles WHERE published_at >= datetime('now', ?) "
        "AND published_at < datetime('now', ?)",
        (f"-{days * 2} days", f"-{days} days")).fetchone()["n"]

    cats = conn.execute(
        """
        SELECT k.category, COUNT(*) AS mentions, COUNT(DISTINCT ak.keyword_id) AS n_kw
        FROM article_keywords ak
        JOIN keywords k ON k.id=ak.keyword_id AND k.status='active'
        JOIN articles a ON a.id=ak.article_id
        WHERE a.published_at >= datetime('now', ?)
        GROUP BY k.category ORDER BY mentions DESC
        """,
        (f"-{days} days",)).fetchall()

    # 상위 10개 키워드 × 일별 언급 (히트맵)
    heat_terms = [x["term"] for x in top[:10]]
    heat_rows = []
    if heat_terms:
        ph = ",".join("?" * len(heat_terms))
        kd = conn.execute(
            f"""
            SELECT k.term, date(a.published_at, '+9 hours') d, COUNT(*) n
            FROM article_keywords ak
            JOIN keywords k ON k.id=ak.keyword_id
            JOIN articles a ON a.id=ak.article_id
            WHERE k.term IN ({ph}) AND a.published_at >= datetime('now', ?)
            GROUP BY k.term, d
            """,
            (*heat_terms, f"-{days} days")).fetchall()
        grid = {}
        for r in kd:
            grid.setdefault(r["term"], {})[r["d"]] = r["n"]
        heat_rows = [{"label": x["term"], "kid": x["id"],
                      "values": [grid.get(x["term"], {}).get(d, 0) for d in dates]}
                     for x in top[:10]]

    # 급상승 키워드의 일별 추이 (표 안 미니 스파크라인)
    for x in rising:
        row = next((h for h in heat_rows if h["label"] == x["term"]), None)
        if row:
            x["spark"] = row["values"]
        else:
            kd = {r["d"]: r["n"] for r in conn.execute(
                """SELECT date(a.published_at, '+9 hours') d, COUNT(*) n
                   FROM article_keywords ak
                   JOIN keywords k ON k.id=ak.keyword_id AND k.term=?
                   JOIN articles a ON a.id=ak.article_id
                   WHERE a.published_at >= datetime('now', ?) GROUP BY d""",
                (x["term"], f"-{days} days")).fetchall()}
            x["spark"] = [kd.get(d, 0) for d in dates]

    # ── 신규 등장 ① 기간 내 처음 언급된 활성 키워드 ──
    new_active = conn.execute(
        """
        SELECT k.id, k.term, k.category, COUNT(*) AS mentions,
               COUNT(DISTINCT a.source_id) AS n_sources,
               MIN(date(a.published_at, '+9 hours')) AS first_date
        FROM article_keywords ak
        JOIN keywords k ON k.id=ak.keyword_id AND k.status='active'
        JOIN articles a ON a.id=ak.article_id
        GROUP BY k.id
        HAVING first_date >= date('now', '+9 hours', ?)
        ORDER BY mentions DESC LIMIT 10
        """,
        (f"-{days} days",)).fetchall()

    # ── 신규 등장 ② 주목 후보 키워드 — 최근 등록 후보를 기간 내 제목 출현 수로 순위화 ──
    hot_candidates = []
    recent_cands = conn.execute(
        "SELECT id, term, note FROM keywords WHERE status='candidate' "
        "ORDER BY id DESC LIMIT 100").fetchall()
    for c in recent_cands:
        # 표시 필터: 상용어 사전 등재어와 한글 2글자 후보(일반어·단어 조각 확률 높음)는
        # 리포트에서 제외 — 후보 자체는 남아 있어 키워드 화면에서 계속 검토 가능
        if c["term"].lower() in STOPWORDS or re.fullmatch(r"[가-힣]{2}", c["term"]):
            continue
        like = "%" + c["term"].replace("%", r"\%").replace("_", r"\_") + "%"
        n = conn.execute(
            r"SELECT COUNT(*) AS n FROM articles WHERE title LIKE ? ESCAPE '\' "
            "AND published_at >= datetime('now', ?)",
            (like, f"-{days} days")).fetchone()["n"]
        if n >= 3:
            hot_candidates.append({"id": c["id"], "term": c["term"],
                                   "note": c["note"], "mentions": n})
    hot_candidates.sort(key=lambda x: -x["mentions"])
    hot_candidates = hot_candidates[:10]
    for h in hot_candidates:
        ex = db.articles_for_candidate(conn, h["term"], days=days, limit=1)
        h["example"] = ex[0] if ex else None

    n_official = conn.execute(
        "SELECT COUNT(*) AS n FROM articles a JOIN sources s ON s.id=a.source_id "
        "WHERE s.tier='T1' AND a.published_at >= datetime('now', ?)",
        (f"-{days} days",)).fetchone()["n"]
    laws_upcoming = conn.execute(
        "SELECT COUNT(*) AS n FROM law_events WHERE effective >= date('now', '+9 hours')").fetchone()["n"]
    kw_mentions = sum(c["mentions"] for c in cats)
    cat_groups = _category_groups(cats, db.category_options())

    return {"days": days, "n_articles": n_articles, "top": top, "rising": rising,
            "base_total": base_total, "new_active": new_active,
            "hot_candidates": hot_candidates,
            "official": official, "candidates": candidates, "per_source": per_source,
            "dates": dates, "daily": daily, "prev_articles": prev_articles,
            "cats": cats, "cat_groups": cat_groups, "heat_rows": heat_rows,
            "n_official": n_official,
            "laws_upcoming": laws_upcoming, "kw_mentions": kw_mentions}


def write_report_md(conn, days: int = 7) -> str:
    d = build_report_data(conn, days)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    today = db.kst_today()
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
        "> 전체 수집량 변화를 보정한 점유율 기준 — 직전 4주 자기 평균보다 유난히 뜨거운 키워드",
    ]
    if d["rising"]:
        for x in d["rising"]:
            tag = "신규" if x["is_new"] else f"×{x['ratio']:.1f}"
            L.append(f"- **{x['term']}** 평소 {x['base_scaled']}건 → 이번 {x['mentions']}건 "
                     f"({tag} · 소스 {x['n_sources']}곳)")
    else:
        L.append("- (평소 대비 급등한 키워드 없음)")
    if d["new_active"] or d["hot_candidates"]:
        L += ["", "## 신규 등장 키워드"]
        for x in d["new_active"]:
            L.append(f"- [[{x['term']}]] ({x['category']}) — {x['first_date']} 첫 언급, "
                     f"{x['mentions']}건 · 소스 {x['n_sources']}곳")
        for h in d["hot_candidates"]:
            L.append(f"- {h['term']} (후보) — 기간 내 제목 {h['mentions']}회 출현, 승인 검토 필요")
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
