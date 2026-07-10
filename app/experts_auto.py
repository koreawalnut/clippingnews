# -*- coding: utf-8 -*-
"""강사 소싱 지원.

기사에서 이름을 자동 추출하는 방식은 '미디어에 자주 인용되는 유명인' 위주라 실제
섭외 가능한 강사와 모집단이 어긋나 폐기했다. 대신 두 가지로 강사 발굴을 돕는다:

  1) 키워드 기반 '강사 소싱' 검색 딥링크(sourcing_links) — 섭외 가능성이 높은 소스
     (강연·세미나 이력 / 저서 / 링크드인 실무자 / 연구기관 저자 / 유튜브 / 학술)로
     한 번에 이동. 외부 사이트를 서버가 직접 스크래핑하지 않고 사용자가 공개 '링크'만
     확인·등록한다(개인정보·약관 안전).
  2) 수집 시 RSS 요약 HTML 속 프로필성 앵커(강사·연사·프로필 링크)만 후보로 저장.
"""
from __future__ import annotations

import re
import urllib.parse

from . import db

# ── RSS 요약 속 프로필성 링크 추출 ───────────────────────────────
_ANCHOR_RE = re.compile(r'<a\s[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
PROFILE_HINTS = re.compile(
    r"(강사|연사|발표자|교수진|강사진|프로필|약력|인물\s*소개|speaker|profile|faculty|"
    r"biograph|about\s+the\s+author|바로가기)", re.I)
PROFILE_URL_HINTS = re.compile(r"/(people|faculty|professor|speakers?|profiles?|members?|bio)\b", re.I)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"(?:\+82|0\d{1,2})[-.\s]?\d{3,4}[-.\s]?\d{4}")


def extract_profile_links(raw_html: str) -> list[tuple[str, str]]:
    """RSS 요약 HTML에서 (표시텍스트, URL) — 프로필성 앵커만."""
    out = []
    for url, inner in _ANCHOR_RE.findall(raw_html or ""):
        url = url.strip()
        if url.lower().startswith(("mailto:", "tel:", "javascript:")):
            continue  # 연락처 링크는 수집하지 않는다
        if not url.lower().startswith(("http://", "https://")):
            continue
        text = _TAG_RE.sub(" ", inner)
        text = re.sub(r"\s+", " ", text).strip()[:80]
        if _EMAIL_RE.search(text) or _PHONE_RE.search(text):
            continue
        if PROFILE_HINTS.search(text) or PROFILE_URL_HINTS.search(url):
            out.append((text or url[:60], url))
    return out


def _top_keyword(conn, article_id: int) -> str | None:
    row = conn.execute(
        """SELECT k.term FROM article_keywords ak JOIN keywords k ON k.id=ak.keyword_id
           WHERE ak.article_id=? AND k.status='active' ORDER BY k.id LIMIT 1""",
        (article_id,)).fetchone()
    return row["term"] if row else None


def process_links(conn, article_id: int, raw_summary: str) -> int:
    """수집 시점: RSS 요약 HTML에서 프로필성 링크 추출·등록. 반환: 신규 후보 수."""
    now = db.utcnow()
    added = 0
    for text, url in extract_profile_links(raw_summary):
        cur = conn.execute(
            """INSERT OR IGNORE INTO expert_candidates(name,kind,found_url,dedupe_key,article_id,found_at)
               VALUES(?,?,?,?,?,?)""",
            (text, "link", url, f"link:{url}", article_id, now))
        added += cur.rowcount
    return added


def link_keywords(conn) -> None:
    """키워드 미연결 후보에 근거 기사의 대표 키워드를 연결."""
    for c in conn.execute("SELECT id,article_id FROM expert_candidates WHERE keyword IS NULL").fetchall():
        kw = _top_keyword(conn, c["article_id"])
        if kw:
            conn.execute("UPDATE expert_candidates SET keyword=? WHERE id=?", (kw, c["id"]))
    conn.commit()


# ── 키워드 기반 '강사 소싱' 검색 딥링크 ──────────────────────────
_ROLE_HINT = "(애널리스트 OR 교수 OR 연구위원 OR 이코노미스트 OR 전문가 OR 강사)"
# 국내 금융·경제·IT 연구기관(발간물 저자 = 외부강의 활발한 실무·연구 전문가)
_INSTITUTE_SITES = ("site:kif.re.kr OR site:kcmi.re.kr OR site:kdi.re.kr OR site:kiri.or.kr "
                    "OR site:kiep.go.kr OR site:spri.kr")


def _enc(s: str) -> str:
    return urllib.parse.quote(s)


def _g(query: str) -> str:
    return "https://www.google.com/search?q=" + _enc(query)


def sourcing_links(query: str) -> list[dict]:
    """키워드로 '섭외 가능성 높은 강사'를 찾는 검색 딥링크 묶음.
    반환: [{label, url, tip}] — 강연이력·저서·링크드인·연구기관·유튜브·학술 순."""
    q = (query or "").strip()
    if not q:
        return []
    return [
        {"label": "🎓 강연·세미나 이력", "url": _g(f'"{q}" (강사 OR 연사 OR 특강 OR 세미나 OR 강연)'),
         "tip": "이미 강의·연사 경험이 있는 사람 — 섭외 가능성 가장 높음"},
        {"label": "💼 링크드인 인물검색", "url": f"https://www.linkedin.com/search/results/people/?keywords={_enc(q)}",
         "tip": "현업 실무 전문가 프로필(학계 유명인 아님)"},
        {"label": "🔎 링크드인 프로필(구글)", "url": _g(f'site:linkedin.com/in {q} {_ROLE_HINT}'),
         "tip": "공개 링크드인 프로필 링크를 바로 노출"},
        {"label": "📚 저서(교보문고)", "url": f"https://search.kyobobook.co.kr/search?keyword={_enc(q)}",
         "tip": "책을 낸 저자 = 발표·강의에 익숙"},
        {"label": "📚 저서(예스24)", "url": f"https://www.yes24.com/product/search?query={_enc(q)}",
         "tip": "저서 검색"},
        {"label": "🏛 연구기관 저자", "url": _g(f'({q}) ({_INSTITUTE_SITES})'),
         "tip": "금융연구원·자본시장연구원·KDI 등 발간물 저자(외부강의 활발)"},
        {"label": "▶️ 유튜브 강연", "url": f"https://www.youtube.com/results?search_query={_enc(q + ' 강연 특강')}",
         "tip": "강연 영상이 있는 사람 — 강의력 확인 가능"},
        {"label": "🎓 구글 학술", "url": f"https://scholar.google.com/scholar?q={_enc(q)}",
         "tip": "논문 저자(연구자)"},
    ]
