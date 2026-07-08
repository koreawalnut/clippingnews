# -*- coding: utf-8 -*-
"""강사 후보 자동 발견.

두 가지 경로로 후보를 수집해 expert_candidates(검토 대기열)에 넣는다:
  1) link    — RSS 요약 HTML 속 앵커 중 앵커 텍스트/URL이 프로필성(강사·연사·프로필·speaker…)인 것
  2) mention — 제목·스니펫의 인물 언급 패턴 "(소속) 이름 직함" (성씨 화이트리스트로 오탐 억제)

개인정보 원칙: 공개 기사에 이미 실린 공개 활동 정보(이름·직함·소속)와 URL만 저장.
mailto:/tel: 링크, 이메일·전화 패턴이 포함된 텍스트는 저장하지 않는다.
프로필 URL 확정과 섭외 연락은 사용자가 검토 화면에서 직접 수행한다.
"""
from __future__ import annotations

import re

from . import db

# ── 1) 프로필성 링크 추출 ────────────────────────────────────────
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


# ── 2) 인물 언급 추출 (실무자 + 연락처 언급 필수) ─────────────────
# 흔한 성씨(상위 60여 개) — "카카오 대표" 같은 기관명 오탐을 줄인다
_SURNAMES = set("김이박최정강조윤장임한오서신권황안송전홍유고문양손배백허남심노하곽성차주우"
                "구민진지엄채원천방공현함변염여추도소석선설마길위표명기반라왕금옥육인맹제모탁")
# 섭외 가능한 실무자·전문가 직군만(긴 직함 우선). 대표·원장·총재·행장 등 고위직은 섭외 대상이
# 아니고 연락처 확보도 안 되므로 의도적으로 제외한다.
_ROLES = ("수석연구위원|선임연구위원|책임연구위원|연구위원|수석연구원|책임연구원|선임연구원|연구원|"
          "수석이코노미스트|이코노미스트|부교수|조교수|초빙교수|겸임교수|교수|박사|"
          "팀장|파트장|랩장|실장|센터장|사무관|서기관|과장|차장|매니저|"
          "변호사|회계사|세무사|노무사|애널리스트|전문위원|전문연구원|강사|"
          "CTO|CIO|CISO|CDO|테크리드")
# (소속)? 이름(3자, 성씨 시작) + 공백 + 직함 — 공백 필수(복합어 오분리 방지)
_MENTION_RE = re.compile(rf"(?:([가-힣A-Za-z0-9·]{{2,12}})\s+)?([가-힣]{{3}})\s+({_ROLES})(?![가-힣])")
_AFFIL_STOP = set("지난 이번 오늘 최근 신임 전임 현직 전직 당시 첫 새 각 해당 관련 국내 해외".split())
_REPORTER_RE = re.compile(r"(기자|특파원|앵커|편집국|보도국|뉴스룸)")


def _contact_hints(text: str, start: int, end: int) -> str | None:
    """언급 주변(앞 30자~뒤 140자)에 이메일/전화가 있으면 종류만 반환. 기자 연락처는 제외.
    연락처 값 자체는 어디에도 저장하지 않는다."""
    win = text[max(0, start - 30): min(len(text), end + 140)]
    hints = []
    for pattern, label in ((_EMAIL_RE, "이메일"), (_PHONE_RE, "전화")):
        for m in pattern.finditer(win):
            before = win[max(0, m.start() - 16): m.start()]
            if _REPORTER_RE.search(before):
                continue  # "○○○ 기자 abc@..." 는 기자 연락처
            hints.append(label)
            break
    return ",".join(hints) if hints else None


def extract_mentions(text: str) -> list[tuple[str, str, str]]:
    """(표시명, 연락처힌트, 중복키) 목록 — 실무자 직군 + 주변에 연락처가 언급된 경우만.
    중복키는 이름+직함(소속 제외) — 같은 사람이 소속 표기 차이로 중복 등록되는 것 방지."""
    out = []
    for m in _MENTION_RE.finditer(text or ""):
        affil, name, role = m.group(1), m.group(2), m.group(3)
        if name[0] not in _SURNAMES:
            continue
        hint = _contact_hints(text, m.start(), m.end())
        if not hint:
            continue
        affil = affil.strip() if affil else None
        if affil and (affil in _AFFIL_STOP or len(affil) < 2 or affil.endswith(("에서", "따르면"))):
            affil = None
        display = f"{name} {role}" + (f" ({affil})" if affil else "")
        out.append((display, hint, f"mention:{name}:{role}"))
    return out


# ── 등록 ─────────────────────────────────────────────────────────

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


def process_mentions(conn, article_id: int, text: str, keyword: str | None = None) -> int:
    """실무자 직군 + 연락처 언급이 있는 인물만 후보로 등록(연락처 값은 저장 안 함)."""
    now = db.utcnow()
    added = 0
    for display, hint, key in extract_mentions(text):
        cur = conn.execute(
            """INSERT OR IGNORE INTO expert_candidates(name,kind,dedupe_key,article_id,keyword,contact_hint,found_at)
               VALUES(?,?,?,?,?,?,?)""",
            (display, "mention", key, article_id, keyword, hint, now))
        added += cur.rowcount
    return added


_SCRIPT_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)


def _doc_contact_hint(text: str) -> str | None:
    """문서 전체 기준 연락처 존재 여부(기자 연락처 제외). 값은 반환하지 않는다."""
    hints = []
    for pattern, label in ((_EMAIL_RE, "이메일"), (_PHONE_RE, "전화")):
        for m in pattern.finditer(text):
            before = text[max(0, m.start() - 16): m.start()]
            if _REPORTER_RE.search(before):
                continue
            hints.append(label)
            break
    return ",".join(hints) if hints else None


def scan_t1_page(conn, article_id: int, url: str, keyword: str | None = None) -> int:
    """T1(정부·한은) 보도자료 원문 페이지에서 실무자·전문가 언급 추출.

    - 보도자료는 공공누리 적용 공공저작물이라 원문 파싱에 법적 문제 없음
    - 원문 텍스트는 저장하지 않고 추출 결과(표시명·연락처 힌트)만 저장
    - 보도자료에는 담당자 연락처가 항상 상단에 있으므로 문서 단위로 연락처 존재를 확인
    """
    from . import collector  # 지연 임포트(순환 참조 방지)
    collector._polite_wait(url)
    try:
        import urllib.request
        req = urllib.request.Request(url, headers={"User-Agent": collector.UA, "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read(800_000)
    except Exception:
        return 0  # 원문 스캔 실패는 치명적이지 않음 — 다음 수집에서 재시도 안 함(메타데이터는 이미 확보)
    text = _SCRIPT_RE.sub(" ", raw.decode("utf-8", "replace"))
    text = re.sub(r"\s+", " ", _TAG_RE.sub(" ", text))
    hint = _doc_contact_hint(text)
    if not hint:
        return 0
    now = db.utcnow()
    added = 0
    for m in _MENTION_RE.finditer(text):
        affil, name, role = m.group(1), m.group(2), m.group(3)
        if name[0] not in _SURNAMES:
            continue
        affil = affil.strip() if affil else None
        if affil and (affil in _AFFIL_STOP or len(affil) < 2 or affil.endswith(("에서", "따르면"))):
            affil = None
        display = f"{name} {role}" + (f" ({affil})" if affil else "")
        cur = conn.execute(
            """INSERT OR IGNORE INTO expert_candidates(name,kind,dedupe_key,article_id,keyword,contact_hint,found_at)
               VALUES(?,?,?,?,?,?,?)""",
            (display, "mention", f"mention:{name}:{role}", article_id, keyword, f"{hint}·원문", now))
        added += cur.rowcount
        if added >= 10:  # 명단성 문서 폭주 방지
            break
    return added


def backfill_t1(conn, days: int = 14, limit: int = 60) -> int:
    """최근 T1 기사 원문 페이지 소급 스캔(페이지당 1회 fetch — 시간 소요)."""
    rows = conn.execute(
        """SELECT a.id, a.url,
                  (SELECT k.term FROM article_keywords ak JOIN keywords k ON k.id=ak.keyword_id
                   WHERE ak.article_id=a.id AND k.status='active' LIMIT 1) AS kw
           FROM articles a JOIN sources s ON s.id=a.source_id
           WHERE s.tier='T1' AND a.published_at>=datetime('now', ?)
           ORDER BY a.published_at DESC LIMIT ?""",
        (f"-{days} days", limit)).fetchall()
    total = 0
    for i, a in enumerate(rows, 1):
        total += scan_t1_page(conn, a["id"], a["url"], a["kw"])
        if i % 10 == 0:
            conn.commit()
            print(f"[experts] T1 원문 {i}/{len(rows)} 스캔, 누적 후보 {total}건")
    conn.commit()
    print(f"[experts] T1 원문 스캔 완료: {len(rows)}건 중 후보 {total}건")
    return total


def link_keywords(conn) -> None:
    """키워드 미연결 후보(링크형 등)에 근거 기사의 대표 키워드를 연결."""
    for c in conn.execute("SELECT id,article_id FROM expert_candidates WHERE keyword IS NULL").fetchall():
        kw = _top_keyword(conn, c["article_id"])
        if kw:
            conn.execute("UPDATE expert_candidates SET keyword=? WHERE id=?", (kw, c["id"]))
    conn.commit()


def backfill(conn, days: int = 30) -> int:
    """기존 저장 기사(제목+스니펫 300자)에서 소급 추출. 스니펫이 잘려 연락처가 누락될 수
    있으므로 신규 수집(원문 요약 전체 스캔)보다 발견율이 낮다."""
    rows = conn.execute(
        """SELECT a.id, a.title, a.snippet,
                  (SELECT k.term FROM article_keywords ak JOIN keywords k ON k.id=ak.keyword_id
                   WHERE ak.article_id=a.id AND k.status='active' LIMIT 1) AS kw
           FROM articles a WHERE a.published_at>=datetime('now', ?)""",
        (f"-{days} days",)).fetchall()
    total = 0
    for a in rows:
        total += process_mentions(conn, a["id"], f"{a['title']} {a['snippet'] or ''}", a["kw"])
    conn.commit()
    print(f"[experts] 자동 후보 {total}건 발견 (기사 {len(rows)}건 스캔)")
    return total
