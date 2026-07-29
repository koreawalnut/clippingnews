# -*- coding: utf-8 -*-
"""키워드 추출.

1) 사전 매칭: config/terms.yaml(+terms-custom.yaml)의 표준용어·별칭을
   제목+스니펫에서 탐지 → article_keywords 태깅
   - 한글 포함 별칭: 부분일치 / 영문 별칭: 단어경계 일치(대소문자 무시)
2) 후보 발견: 사전에 없는 빈출 토큰을 status='candidate'로 등록 → 대시보드에서 승인
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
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
연간 반기 상반기 하반기 월간 매년 매월 매주 매일 금년 작년 재작년 연초 연말 월초 월말 상순 중순 하순 봄 여름 가을 겨울 향후 이후 이전 당시 현재 당분간 조만간 기간 시점 무렵
있습니다 제공 특화 안정 마감 절차 피해 온라인 오프라인 평균 확정 무료 유료 방침 입장 상황 상태 필요 가능 여부 중심 관심 계기 차원 부문 분야 측면 형태 정도 이상 이하 미만 초과 각종 다양 관계 목적 결정 판단 추가 제외 포함 반영 축소 증가 감소 급증 급감 확산 완화 지연 조정 회복 둔화
시간 이어 활용 구축 목표 대응 현장 실시 확보 성과 방문 참여 운영 개막 출범 착수 돌입 관측 예정 추정 집계 발생 확산 시행 적용 활성화 본격 잇달 잇따 나서 밝혀 드러 관련해
발행 생태계 위험 리스크 변동성 변동 등락 수익 손실 이익 불확실성 불확실 불안 호조 부진 침체 과열 위기 격차 심리 기조 국면 추세 흐름 판도 행보 관건 변수 요인 여파 파장 조짐 패러다임 화두 대세 열풍 붐 훈풍 한파
광주 대구 인천 대전 울산 세종 경기 강원 충북 충남 전북 전남 경북 경남 제주 수도권 지방 지역 전국 도시 지원금 보조금 상반 하반
the and for with from this that will has have are was were been being new more most over under after before into
how why what when where which your their about could should would than then them they there here just like also
says said amid best top guide free full first last next year week today daily news update online digital global
payments payment banking finance financial money market stock price launch launches report data using use users
time open based vision context show ask make made need needs help still very much many good great real world work coding
paper study studies research results result method methods model models approach propose proposed novel framework
analysis dataset datasets training performance evaluation experiment experiments benchmark toward towards via review
system systems network networks learning deep neural language large scale efficient robust general via case cases
""".split())

_HANGUL_RE = re.compile(r"[가-힣]")
# 한글 토큰 끝의 흔한 조사·서술형 어미 제거용(긴 어미 먼저 — 명사만 남긴다).
# 예: 상장됩니다→상장, 확대했습니다→확대, 스테이블코인이→스테이블코인
_JOSA_RE = re.compile(
    r"(했습니다|됐습니다|합니다|습니다|됩니다|입니다|이라며|라며|이라고|했다|한다|된다|이다"
    r"|은|는|이|가|을|를|의|에서|에|으로|로|와|과|도|만|보다|까지|부터)$")
# 통째로 서술어/문장조각인 토큰(어미로 끝남)은 아예 후보에서 뺀다 — 명사가 아님
_PREDICATE_END = re.compile(r"(습니다|ㅂ니다|됩니다|입니다|십시오|하세요|해요|어요|아요|였다|웠다|졌다)$")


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


# ── 토큰 추출·통계 (후보 발견 + 자동 분류가 공유) ────────────────

def _english_key(tok: str) -> str | None:
    """영어 토큰을 후보로 받을지 판정하고 저장 키를 돌려준다(아니면 None).

    받는 것: 대문자 약어(ADR·HBM·LLM·ETF·GPT-4·K-IFRS) / 내부 대문자·숫자를 가진 고유명(OpenAI·Web3).
    버리는 것: 일상어·학술 상용어 등 평범한 소문자/제목대문자 단어(model, results, Market, Nvidia).
      → 논문·기사에 흔한 일반 영어가 후보로 밀려드는 것을 막는다.
    """
    core = tok.strip(".-")
    if not core or core.lower() in STOPWORDS:
        return None
    # 대문자 약어(숫자·하이픈 허용): ADR·HBM·LLM·ETF·CBDC·GPT-4·K-IFRS·COVID19
    up = core.replace("-", "")
    if up.isupper() and up.isalnum() and any(c.isalpha() for c in up) and 2 <= len(up) <= 8:
        return core
    # 고유명: 소문자를 포함하면서 (첫 글자 외 대문자) 또는 (숫자)를 가진 경우 — OpenAI·Web3·iPhone
    if re.search(r"[a-z]", tok) and (re.search(r"[A-Z]", tok[1:]) or re.search(r"\d", tok)):
        if 2 <= len(core) <= 15:
            return tok
    return None


def _extract_tokens(title: str, known: set[str]) -> list[str]:
    """제목에서 후보가 될 만한 토큰(한글 명사구·영어 약어/고유명)만 뽑는다."""
    out = []
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9.\-]{1,15}", title):
        if tok.lower() in known:
            continue
        key = _english_key(tok)
        if key:
            out.append(key)
    for tok in re.findall(r"[가-힣]{2,10}", title):
        if _PREDICATE_END.search(tok):  # '있습니다'류 통짜 서술어는 제외
            continue
        tok = _JOSA_RE.sub("", tok)     # 명사만 남기고 조사·어미 제거
        if _PREDICATE_END.search(tok):  # 어미 제거 후에도 서술어면 제외
            continue
        if not (2 <= len(tok) <= 8) or tok in STOPWORDS or tok.lower() in known:
            continue
        if any(tok in k or k in tok for k in known if _HANGUL_RE.search(k)):  # 별칭 조각 제외
            continue
        out.append(tok)
    return out


def _is_noise(term: str) -> bool:
    """일반어·지명·서술어 등 키워드로 부적절한 토큰인지(기존 후보 정리에 사용)."""
    t = (term or "").strip()
    return t.lower() in STOPWORDS or bool(_PREDICATE_END.search(t))


def _title_stats(conn, days: int, known: set[str]) -> dict[str, dict]:
    """최근 days일 제목을 스캔해 토큰별 통계를 만든다.
    반환: {token: {occ, sources:set, t1:bool, days:set}}"""
    rows = conn.execute(
        """SELECT a.title, a.source_id, s.tier, date(a.published_at, '+9 hours') AS d
           FROM articles a JOIN sources s ON s.id = a.source_id
           WHERE a.published_at >= datetime('now', ?)""", (f"-{days} days",)
    ).fetchall()
    stats: dict[str, dict] = {}
    for r in rows:
        is_t1 = r["tier"] == "T1"
        for tok in set(_extract_tokens(r["title"], known)):  # 한 제목 내 중복은 1회
            st = stats.setdefault(tok, {"occ": 0, "sources": set(), "t1": False, "days": set()})
            st["occ"] += 1
            st["sources"].add(r["source_id"])
            st["days"].add(r["d"])
            if is_t1:
                st["t1"] = True
    return stats


def _score(occ: int, n_sources: int, is_t1: bool, n_days: int) -> float:
    """후보의 '추적 가치' 점수. 소스 다양성을 가장 크게 본다(한 매체 반복 ≠ 이슈)."""
    return round(n_sources * 10 + min(occ, 20) + (15 if is_t1 else 0) + min(n_days, 7) * 3, 1)


def discover_candidates(conn, days: int = 14, min_count: int = 4, top: int = 30) -> list[tuple[str, int]]:
    """최근 제목에서 사전 밖 빈출 토큰을 후보 키워드로 등록(점수·소스수 저장).

    T1(정부·한은) 제목에 등장한 토큰은 임계값을 2회로 완화 — 정부 발표 용어는
    언급 빈도가 낮아도 정책적으로 중요한 경우가 많다(예: 중복상장).
    """
    dictionary = load_dictionary()
    known = _alias_texts(dictionary)
    stats = _title_stats(conn, days, known)
    now = db.utcnow()
    existing = {r["term"] for r in conn.execute("SELECT term FROM keywords").fetchall()}
    # 기준 충족분을 모으고, T1 등장 토큰을 우선 등록
    # (빈출 상위만 훑으면 저빈도·고중요 T1 용어(예: 중복상장)가 검토조차 안 되는 문제 방지)
    eligible = []
    for tok, st in stats.items():
        if tok in existing:
            continue
        need = 2 if st["t1"] else min_count  # T1 등장 토큰은 완화
        if st["occ"] >= need:
            eligible.append((tok, st))
    eligible.sort(key=lambda x: (not x[1]["t1"], -x[1]["occ"]))
    out = []
    for tok, st in eligible[: top * 2]:
        occ, ns, t1, nd = st["occ"], len(st["sources"]), st["t1"], len(st["days"])
        origin = " · 정부발표(T1) 포함" if t1 else ""
        conn.execute(
            "INSERT OR IGNORE INTO keywords(term,category,status,first_seen,note,score,n_sources) "
            "VALUES(?, '후보', 'candidate', ?, ?, ?, ?)",
            (tok, now, f"최근 {days}일 제목에서 {occ}회·소스 {ns}곳{origin}",
             _score(occ, ns, t1, nd), ns),
        )
        out.append((tok, occ))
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


# ── 후보 자동 분류(triage): 자동 승격 + 자동 보관 ────────────────────

SETTINGS_PATH = db.CONFIG_DIR / "keywords.yaml"

# 승격은 LLM '주제어' 판정으로만 한다(빈도·소스 수만으로 올리면 일반어가 잘못 승격됨).
# 아래 값은 LLM 미사용 시 '아주 약한 후보'를 규칙 보관하는 하한선으로만 쓴다.
PROMOTE_OCC = 6          # 총 출현(제목) 하한
FRESH_DAYS = 3           # 갓 발견된 후보는 자동 보관 보류(성장 기회를 준다)
TRIAGE_WINDOW = 30       # 재평가용 제목 스캔 창(일)
AUTO_CATEGORY = "미분류"  # 자동 승격 키워드 분류(사용자가 나중에 재분류)


def load_settings() -> dict:
    cfg = {}
    if SETTINGS_PATH.exists():
        cfg = yaml.safe_load(SETTINGS_PATH.read_text(encoding="utf-8")) or {}
    return {"auto_triage": cfg.get("auto_triage", True)}


def save_settings(auto_triage: bool) -> None:
    SETTINGS_PATH.write_text(
        "# 후보 키워드 자동 분류 설정 — 웹 '설정' 화면에서 관리\n"
        + yaml.safe_dump({"auto_triage": bool(auto_triage)}, allow_unicode=True, sort_keys=False),
        encoding="utf-8")


def _is_fresh(first_seen: str | None, now: datetime) -> bool:
    if not first_seen:
        return False
    try:
        dt = datetime.strptime(first_seen[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return (now - dt) < timedelta(days=FRESH_DAYS)


def batch_approve(conn, items: list[tuple[int, str, str, str]]) -> list[str]:
    """여러 후보를 한 번에 active로 승격(terms-custom.yaml은 한 번만 기록).
    items: [(keyword_id, term, note, category)] — 분류는 항목별로 지정(없으면 미분류)."""
    if not items:
        return []
    terms = _load_yaml_terms(CUSTOM_PATH)
    idx = {t["term"]: t for t in terms}
    excluded = load_excluded()
    ex_changed = False
    for kid, term, note, category in items:
        cat = category or AUTO_CATEGORY
        conn.execute("UPDATE keywords SET status='active', category=?, note=? WHERE id=?",
                     (cat, note, kid))
        if term in excluded:
            excluded.discard(term)
            ex_changed = True
        if term in idx:
            idx[term]["category"] = cat
        else:
            terms.append({"term": term, "category": cat, "aliases": []})
            idx[term] = terms[-1]
    conn.commit()
    if ex_changed:
        save_excluded(excluded)
    _write_custom(terms)
    return [t for _, t, _, _ in items]


def batch_recategorize(conn, id_term_cats: list[tuple[int, str, str]]) -> int:
    """이미 활성인 키워드의 분류만 바꾼다(미분류 → 실제 분류). terms-custom.yaml도 갱신.
    id_term_cats: [(keyword_id, term, category)]."""
    if not id_term_cats:
        return 0
    terms = _load_yaml_terms(CUSTOM_PATH)
    idx = {t["term"]: t for t in terms}
    for kid, term, cat in id_term_cats:
        conn.execute("UPDATE keywords SET category=? WHERE id=?", (cat, kid))
        if term in idx:
            idx[term]["category"] = cat
        else:
            terms.append({"term": term, "category": cat, "aliases": []})
            idx[term] = terms[-1]
    conn.commit()
    _write_custom(terms)
    return len(id_term_cats)


def batch_demote(conn, id_terms: list[tuple[int, str]], note: str) -> list[str]:
    """활성 키워드를 강등한다: terms-custom.yaml에서 제거 + 제외 목록에 등록 + 태깅 삭제 + status=archived.
    제외 목록에 넣어야 사전(terms.yaml) 용어라도 다음 재분석에서 되살아나지 않는다.
    id_terms: [(keyword_id, term)]."""
    if not id_terms:
        return []
    kill = {term for _, term in id_terms}
    _write_custom([t for t in _load_yaml_terms(CUSTOM_PATH) if t["term"] not in kill])
    save_excluded(load_excluded() | kill)   # 재분석 시 재등장 차단(사전 용어 포함)
    for kid, _term in id_terms:
        conn.execute("DELETE FROM article_keywords WHERE keyword_id=?", (kid,))
        conn.execute("UPDATE keywords SET status='archived', note=? WHERE id=?", (note, kid))
    conn.commit()
    return list(kill)


def _category_names() -> list[str]:
    """categories.yaml의 모든 하위 분류명(그룹 아님) — LLM 분류 선택지."""
    return [c for g in db.category_options() for c in g["cats"]]


def _llm_partition(conn, band: list[dict]) -> tuple[dict[int, str], set[int]]:
    """후보를 LLM으로 판정. 반환: (keep: {id→분류명}, drop_ids).
    LLM이 판정을 빠뜨린 항목은 보수적으로 어느 쪽도 아닌 '검토 유지'로 남긴다."""
    from . import llm
    items = []
    for c in band:
        ex = db.articles_for_candidate(conn, c["term"], limit=1)
        ctx = ex[0]["title"][:50] if ex else ""
        items.append((c["term"], ctx))
    verdicts = llm.classify_keywords(items, _category_names())  # {term: "DROP"|분류명}
    keep: dict[int, str] = {}
    drop: set[int] = set()
    for c in band:
        v = verdicts.get(c["term"])
        if v is None:
            continue
        if v == "DROP":
            drop.add(c["id"])
        else:
            keep[c["id"]] = v  # 분류명(미분류 포함)
    return keep, drop


def triage_candidates(conn, use_llm: bool = True, progress=None) -> dict:
    """후보 키워드를 재평가하고, 자동 승격됐던 활성 키워드도 다시 점검한다.

    승격은 반드시 LLM '주제어' 판정을 거친다 — 빈도·소스 수만으로 올리면 일반어('시간','활용' 등)가
    오히려 점수가 높아 잘못 승격되기 때문이다. 휴리스틱은 순위·자동 보관에만 쓴다.

    후보:  일반어/지명/서술어 → 즉시 보관 · 갓 나온 것(FRESH_DAYS) → 보류
           나머지 → LLM KEEP→승격(분류 지정) / DROP→보관 (LLM 없으면 약한 것만 규칙 보관, 승격 없음)
    활성:  모든 활성 중 일반어/지명/서술어 → 강등(분류·출처 무관, 사전 용어 포함)
           자동 승격분(미분류) 중 나머지 → LLM DROP→강등 / KEEP→분류 지정
           단, 개념 정리(concept_md)가 있는 키워드는 강등하지 않는다(투자된 콘텐츠 보호)
    반환: {reviewed, promoted, archived, demoted, recategorized, kept}. (승격/강등이 있으면 호출측에서 재분석)
    """
    from . import llm
    llm_on = use_llm and bool(llm.load_config()["provider"])
    dictionary = load_dictionary()
    known = _alias_texts(dictionary)
    if progress:
        progress("제목 스캔·점수 계산 중…")
    stats = _title_stats(conn, TRIAGE_WINDOW, known)
    cands = conn.execute(
        "SELECT id, term, first_seen FROM keywords WHERE status='candidate'").fetchall()
    now = datetime.now(timezone.utc).replace(tzinfo=None)  # first_seen(naive UTC)과 비교

    def st_of(term):
        s = stats.get(term, {"occ": 0, "sources": set(), "t1": False, "days": set()})
        return s["occ"], len(s["sources"]), s["t1"], len(s["days"])

    # ── 후보 분류 ──
    band: list[dict] = []          # LLM 판정 대상(비-노이즈, 비-신선)
    noise_ids: list[int] = []
    for c in cands:
        if _is_noise(c["term"]):
            noise_ids.append(c["id"])
            continue
        occ, ns, t1, nd = st_of(c["term"])
        conn.execute("UPDATE keywords SET score=?, n_sources=? WHERE id=?",
                     (_score(occ, ns, t1, nd), ns, c["id"]))
        if _is_fresh(c["first_seen"], now):
            continue  # 신선 후보는 판단 보류
        band.append({"id": c["id"], "term": c["term"], "occ": occ, "ns": ns, "t1": t1})

    promote: list[tuple[int, str, str, str]] = []   # (id, term, note, category)
    archive_ids: list[int] = []
    if band and llm_on:
        if progress:
            progress(f"LLM으로 후보 {len(band)}건 의미·분류 판정 중…")
        keep, drop = _llm_partition(conn, band)   # keep: {id→분류명}
        promote = [(c["id"], c["term"], "자동 승격: LLM 주제어 판정", keep[c["id"]])
                   for c in band if c["id"] in keep]
        archive_ids = [c["id"] for c in band if c["id"] in drop]
    elif band:
        # LLM 미사용: 승격하지 않고, 아주 약한 것(단일 소스·저빈도·비T1)만 보관
        archive_ids = [c["id"] for c in band
                       if c["ns"] <= 1 and c["occ"] < PROMOTE_OCC and not c["t1"]]

    # ── 활성 재점검 ──
    demote: list[tuple[int, str]] = []
    recat: list[tuple[int, str, str]] = []   # (id, term, category)
    active_rows = conn.execute(
        "SELECT id, term, category, concept_md FROM keywords WHERE status='active'").fetchall()
    # 개념 정리(및 그에 딸린 팟캐스트·쇼츠 등)가 있는 키워드는 자동 강등에서 보호한다.
    protected = {a["id"] for a in active_rows if (a["concept_md"] or "").strip()}
    # (1) 모든 활성 중 노이즈(일반어·지명·서술어)는 분류·출처와 무관하게 강등(보호분 제외)
    demoted = {a["id"] for a in active_rows if _is_noise(a["term"]) and a["id"] not in protected}
    demote += [(a["id"], a["term"]) for a in active_rows if a["id"] in demoted]
    # (2) 자동 승격분(미분류) 중 노이즈 아닌 것 → LLM 재판정: DROP 강등 / KEEP 분류 지정
    #     (사람이 분류한 키워드·사전 용어는 LLM으로 함부로 내리지 않는다)
    llm_actives = [{"id": a["id"], "term": a["term"]} for a in active_rows
                   if a["category"] == AUTO_CATEGORY and a["id"] not in demoted]
    if llm_actives and llm_on:
        if progress:
            progress(f"활성 자동분류 {len(llm_actives)}건 재점검·분류 중…")
        keep_a, drop_a = _llm_partition(conn, llm_actives)
        # 개념 정리가 있는 키워드는 LLM이 DROP해도 강등하지 않는다
        demote += [(c["id"], c["term"]) for c in llm_actives
                   if c["id"] in drop_a and c["id"] not in protected]
        recat = [(c["id"], c["term"], keep_a[c["id"]]) for c in llm_actives
                 if c["id"] in keep_a and keep_a[c["id"]] != AUTO_CATEGORY]

    # ── 반영 ──
    if progress:
        progress("승격·분류·보관·강등 반영 중…")
    for kid in noise_ids:
        conn.execute("UPDATE keywords SET status='archived', note=? WHERE id=?",
                     ("자동 보관: 일반어·지명·서술어(키워드 부적합)", kid))
    for kid in archive_ids:
        conn.execute("UPDATE keywords SET status='archived', note=? WHERE id=?",
                     ("자동 보관: 추적 가치 낮음(자동 분류)", kid))
    conn.commit()
    promoted = batch_approve(conn, promote)
    demoted = batch_demote(conn, demote, "자동 강등: 활성 부적합(일반어·비주제어)")
    recategorized = batch_recategorize(conn, recat)
    archived = len(archive_ids) + len(noise_ids)
    result = {"reviewed": len(cands), "promoted": len(promoted), "archived": archived,
              "demoted": len(demoted), "recategorized": recategorized,
              "kept": len(cands) - len(promoted) - archived}
    print(f"[triage] 검토 {result['reviewed']} · 승격 {result['promoted']} · 분류 {recategorized} · "
          f"보관 {result['archived']} · 강등 {result['demoted']} · 유지 {result['kept']}")
    return result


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
