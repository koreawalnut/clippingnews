# -*- coding: utf-8 -*-
"""키워드 추출.

1) 사전 매칭: config/terms.yaml(+terms-custom.yaml)의 표준용어·별칭을
   제목+스니펫에서 탐지 → article_keywords 태깅
   - 한글 포함 별칭: 부분일치 / 영문 별칭: 단어경계 일치(대소문자 무시)
2) 후보 발견: 사전에 없는 빈출 토큰을 status='candidate'로 등록 → 대시보드에서 승인
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import yaml

from . import db

CUSTOM_PATH = db.CONFIG_DIR / "terms-custom.yaml"
EXCLUDED_PATH = db.CONFIG_DIR / "terms-excluded.yaml"

# 후보 발견에서 제외할 일반어(뉴스 상용어·지명·조직 일반명 등)
STOPWORDS = set("""
지난해 올해 내년 지난 이번 오늘 내일 어제 최근 관련 대한 통해 위한 위해 대해 따라 따르면 기자 사진 영상 단독 속보 종합 인터뷰 칼럼 사설
발표 출시 공개 개최 진행 예정 계획 추진 확대 강화 지원 협력 체결 선정 모집 안내 발간 개편 개선 도입 시작 종료 연장 검토
정부 국회 대통령 장관 위원장 총재 회장 사장 대표 임원 부장 팀장 국내 해외 글로벌 세계 미국 중국 일본 유럽 한국 서울 부산
시장 산업 기업 회사 그룹 금융 은행 증권 보험 카드 캐피탈 저축은행 지주 계열사 업계 당국 기관 협회 센터 연구원 연구소
서비스 플랫폼 시스템 솔루션 기술 사업 전략 정책 제도 규제 법안 개정 시행 발의 상품 펀드 대출 예금 금리 주가 증시 환율 실적 매출 영업이익
분기 반기 연간 전년 대비 기준 규모 수준 전망 분석 조사 결과 보고서 자료 현황 동향 이슈 논란 우려 기대 성장 하락 상승 급등 급락
억원 조원 달러 포인트 퍼센트 가운데 모두 함께 지속 신규 기존 주요 최대 최초 첫 국민 우리 신한 하나 농협 기업은행
미래 비용 절감 만원 청년 게시판 게임 대상 혁신 디지털 투자 고객 브리핑 논의 방안 마련 강조 공동 최고 최신 세대 시대 미리 우수 혜택 혜성
보도자료 설명회 간담회 개소식 기념사 공모 개시 점검 협약 참석 위원 회의 자문 개정안 입법예고 시행령 보고 부총리 차관 국장 과장 사무관
매수 매도 종목 반등 폭락 개미 개미들 지금 오른 내린 핵심 경쟁 계약 건설 전망치 목표가 상한가 하한가 신고가 저가 고가 프리미엄 미리보기 기대감 승부수
the and for with from this that will has have are was were been being new more most over under after before into
how why what when where which your their about could should would than then them they there here just like also
says said amid best top guide free full first last next year week today daily news update online digital global
payments payment banking finance financial money market stock price launch launches report data using use users
time open based vision context show ask make made need needs help still very much many good great real world work coding
""".split())

_HANGUL_RE = re.compile(r"[가-힣]")
# 한글 토큰 끝의 흔한 조사 제거용
_JOSA_RE = re.compile(r"(은|는|이|가|을|를|의|에|에서|으로|로|와|과|도|만|보다|까지|부터|라며|이라고|했다|한다|된다)$")


def _load_yaml_terms(path: Path) -> list[dict]:
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data.get("terms") or []


def load_excluded() -> set[str]:
    """사용자가 제외한 키워드 집합 (사전 매칭 대상에서 뺀다)."""
    if not EXCLUDED_PATH.exists():
        return set()
    data = yaml.safe_load(EXCLUDED_PATH.read_text(encoding="utf-8")) or {}
    return set(data.get("terms") or [])


def save_excluded(terms: set[str]) -> None:
    EXCLUDED_PATH.write_text(
        "# 사용자가 제외한 키워드 — 사전 매칭에서 빼고 후보로 되돌린다 (웹 키워드 화면에서 관리)\n"
        + yaml.safe_dump({"terms": sorted(terms)}, allow_unicode=True, sort_keys=False),
        encoding="utf-8")


def load_dictionary() -> list[dict]:
    """표준용어 정의 목록: [{term, category, aliases:[...]}]. 제외 목록은 뺀다."""
    excluded = load_excluded()
    terms = _load_yaml_terms(db.CONFIG_DIR / "terms.yaml") + _load_yaml_terms(CUSTOM_PATH)
    seen = {}
    for t in terms:
        key = t["term"]
        if key in excluded:
            continue
        if key in seen:  # custom이 기본 사전을 보강(별칭 추가 + 카테고리 오버라이드)
            seen[key]["aliases"] = list(dict.fromkeys(seen[key].get("aliases", []) + t.get("aliases", [])))
            if t.get("category"):  # 사용자가 분류를 바꾸면 custom 값이 기본 사전을 덮어씀
                seen[key]["category"] = t["category"]
        else:
            seen[key] = {"term": key, "category": t.get("category", "사용자정의"),
                         "aliases": list(t.get("aliases") or [])}
    return list(seen.values())


class Matcher:
    def __init__(self, dictionary: list[dict]):
        self.entries = []
        for t in dictionary:
            korean_pats: list[str] = []
            ascii_res: list[re.Pattern] = []
            for alias in [t["term"], *t["aliases"]]:
                alias = alias.strip()
                if not alias:
                    continue
                if _HANGUL_RE.search(alias):
                    korean_pats.append(alias)
                else:
                    ascii_res.append(re.compile(
                        rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", re.IGNORECASE))
            self.entries.append((t["term"], korean_pats, ascii_res))

    def match(self, text: str) -> list[str]:
        hits = []
        for term, korean_pats, ascii_res in self.entries:
            if any(p in text for p in korean_pats) or any(r.search(text) for r in ascii_res):
                hits.append(term)
        return hits


def ensure_keywords(conn, dictionary: list[dict]) -> dict[str, int]:
    """사전 용어를 keywords 테이블에 등록하고 term→id 매핑 반환."""
    now = db.utcnow()
    for t in dictionary:
        conn.execute(
            "INSERT INTO keywords(term,category,status,first_seen) VALUES(?,?,'active',?) "
            "ON CONFLICT(term) DO UPDATE SET category=excluded.category, status='active'",
            (t["term"], t["category"], now),
        )
    conn.commit()
    return {r["term"]: r["id"] for r in conn.execute("SELECT id,term FROM keywords").fetchall()}


def analyze(conn, reanalyze: bool = False) -> int:
    """미분석 기사에 키워드 태깅. reanalyze=True면 전체 재분석(사전 개정 후 사용)."""
    dictionary = load_dictionary()
    matcher = Matcher(dictionary)
    ids = ensure_keywords(conn, dictionary)
    if reanalyze:
        conn.execute("DELETE FROM article_keywords")
        conn.execute("UPDATE articles SET analyzed=0")
    rows = conn.execute("SELECT id,title,snippet FROM articles WHERE analyzed=0").fetchall()
    tagged = 0
    for a in rows:
        text = f"{a['title']} {a['snippet'] or ''}"
        for term in matcher.match(text):
            conn.execute(
                "INSERT OR IGNORE INTO article_keywords(article_id,keyword_id) VALUES(?,?)",
                (a["id"], ids[term]),
            )
            tagged += 1
        conn.execute("UPDATE articles SET analyzed=1 WHERE id=?", (a["id"],))
    conn.commit()
    from . import experts_auto
    experts_auto.link_keywords(conn)  # 강사 후보에 근거 기사의 키워드 연결(있으면)
    print(f"[analyze] 기사 {len(rows)}건 분석, 태그 {tagged}건 부여")
    return len(rows)


def _alias_texts(dictionary: list[dict]) -> set[str]:
    out = set()
    for t in dictionary:
        for alias in [t["term"], *t["aliases"]]:
            out.add(alias.lower())
    return out


def discover_candidates(conn, days: int = 14, min_count: int = 4, top: int = 30) -> list[tuple[str, int]]:
    """최근 제목에서 사전 밖 빈출 토큰을 후보 키워드로 등록.

    T1(정부·한은) 제목에 등장한 토큰은 임계값을 2회로 완화 — 정부 발표 용어는
    언급 빈도가 낮아도 정책적으로 중요한 경우가 많다(예: 중복상장).
    """
    dictionary = load_dictionary()
    known = _alias_texts(dictionary)
    rows = conn.execute(
        """SELECT a.title, s.tier FROM articles a JOIN sources s ON s.id=a.source_id
           WHERE a.published_at >= datetime('now', ?)""", (f"-{days} days",)
    ).fetchall()
    counter: Counter[str] = Counter()
    t1_tokens: set[str] = set()
    for r in rows:
        title = r["title"]
        is_t1 = r["tier"] == "T1"
        # 영문 토큰: 전부 대문자 약어(3자 이상) 또는 4자 이상 단어만
        for tok in re.findall(r"[A-Za-z][A-Za-z0-9.\-]{2,15}", title):
            low = tok.lower()
            if low in STOPWORDS or low in known:
                continue
            if not (tok.isupper() and len(tok) >= 3) and len(tok) < 4:
                continue
            key = tok if tok.isupper() else low
            counter[key] += 1
            if is_t1:
                t1_tokens.add(key)
        # 한글 토큰(조사 제거 후 2~8자)
        for tok in re.findall(r"[가-힣]{2,10}", title):
            tok = _JOSA_RE.sub("", tok)
            if not (2 <= len(tok) <= 8) or tok in STOPWORDS or tok.lower() in known:
                continue
            # 기존 별칭의 부분문자열이면 제외(예: '스테이블코' 조각)
            if any(tok in k or k in tok for k in known if _HANGUL_RE.search(k)):
                continue
            counter[tok] += 1
            if is_t1:
                t1_tokens.add(tok)
    now = db.utcnow()
    existing = {r["term"] for r in conn.execute("SELECT term FROM keywords").fetchall()}
    # 전체 토큰을 순회해 기준 충족분을 모으고, T1 등장 토큰을 우선 등록
    # (빈출 상위만 훑으면 저빈도·고중요 T1 용어(예: 중복상장)가 검토조차 안 되는 문제 방지)
    eligible = []
    for tok, n in counter.most_common():
        need = 2 if tok in t1_tokens else min_count  # T1 등장 토큰은 완화
        if n >= need and tok not in existing:
            eligible.append((tok, n))
    t1_first = sorted(eligible, key=lambda x: (x[0] not in t1_tokens, -x[1]))
    out = []
    for tok, n in t1_first[: top * 2]:
        origin = " · 정부발표(T1) 포함" if tok in t1_tokens else ""
        conn.execute(
            "INSERT OR IGNORE INTO keywords(term,category,status,first_seen,note) "
            "VALUES(?, '후보', 'candidate', ?, ?)",
            (tok, now, f"최근 {days}일 제목에서 {n}회 출현{origin}"),
        )
        out.append((tok, n))
    conn.commit()
    print(f"[discover] 후보 키워드 {len(out)}건 등록 (최근 {days}일, {min_count}회 이상)")
    return out


def _write_custom(terms: list[dict]) -> None:
    CUSTOM_PATH.write_text(
        yaml.safe_dump({"terms": terms}, allow_unicode=True, sort_keys=False), encoding="utf-8")


def approve_candidate(conn, keyword_id: int, category: str = "사용자정의") -> str | None:
    """후보 키워드를 정식 용어로 승격: terms-custom.yaml에 기록 + 전체 재분석은 호출측에서."""
    row = conn.execute("SELECT * FROM keywords WHERE id=? AND status='candidate'", (keyword_id,)).fetchone()
    if not row:
        return None
    conn.execute("UPDATE keywords SET status='active', category=? WHERE id=?", (category, keyword_id))
    conn.commit()
    # 과거에 제외했던 키워드를 다시 승인하는 경우 제외 목록에서 해제
    excluded = load_excluded()
    if row["term"] in excluded:
        excluded.discard(row["term"])
        save_excluded(excluded)
    terms = _load_yaml_terms(CUSTOM_PATH)
    for t in terms:  # 이미 있으면 카테고리만 갱신
        if t["term"] == row["term"]:
            t["category"] = category
            break
    else:
        terms.append({"term": row["term"], "category": category, "aliases": []})
    _write_custom(terms)
    return row["term"]


def exclude_keyword(conn, keyword_id: int) -> str | None:
    """활성 키워드를 제외 → 사전 매칭에서 빼고 후보 키워드로 되돌린다.
    기존 태깅은 제거(집계에서 사라짐). terms-custom.yaml에 있으면 삭제하고 제외 목록에 등록."""
    row = conn.execute("SELECT * FROM keywords WHERE id=? AND status='active'", (keyword_id,)).fetchone()
    if not row:
        return None
    term = row["term"]
    excluded = load_excluded()
    excluded.add(term)
    save_excluded(excluded)
    _write_custom([t for t in _load_yaml_terms(CUSTOM_PATH) if t["term"] != term])
    conn.execute("DELETE FROM article_keywords WHERE keyword_id=?", (keyword_id,))
    conn.execute("UPDATE keywords SET status='candidate', category='후보', note=? WHERE id=?",
                 ("사용자가 제외 → 후보로 되돌림", keyword_id))
    conn.commit()
    return term


def set_category(conn, keyword_id: int, category: str) -> str | None:
    """활성 키워드의 분류를 변경. 재분석 후에도 유지되도록 terms-custom.yaml에 오버라이드 기록."""
    row = conn.execute("SELECT * FROM keywords WHERE id=? AND status='active'", (keyword_id,)).fetchone()
    if not row:
        return None
    term = row["term"]
    conn.execute("UPDATE keywords SET category=? WHERE id=?", (category, keyword_id))
    conn.commit()
    terms = _load_yaml_terms(CUSTOM_PATH)
    for t in terms:
        if t["term"] == term:
            t["category"] = category
            break
    else:
        terms.append({"term": term, "category": category, "aliases": []})
    _write_custom(terms)
    return term
