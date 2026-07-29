# -*- coding: utf-8 -*-
"""SQLite 스키마, 소스 레지스트리 동기화, 통계 쿼리.

원칙:
- 기사 본문은 저장하지 않는다(제목·URL·발행일·RSS 제공 스니펫만). — 저작권 리스크 회피
- 강사 후보는 공개 프로필 URL 중심으로만 저장하고 연락처 컬럼을 두지 않는다. — 개인정보 최소화
- 소스 URL 변경·수집 성패는 모두 이력 테이블에 남긴다. — 원본 링크 지속 관리
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "clipping.db"
CONFIG_DIR = ROOT / "config"
WIKI_DIR = ROOT / "courseWiki"

# 시각 정책: 저장은 UTC(utcnow), 화면 표시·일자 집계는 KST(UTC+9) 기준
KST = timezone(timedelta(hours=9))
KST_SQL = "+9 hours"  # SQLite 날짜 함수용 UTC→KST 시프트 (예: date(col, KST_SQL))


def kst_today():
    """KST 기준 오늘 (서버 시간대와 무관하게 일정)."""
    return datetime.now(KST).date()

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    url TEXT NOT NULL,
    homepage TEXT,
    category TEXT,
    tier TEXT,
    lang TEXT DEFAULT 'ko',
    kind TEXT DEFAULT 'rss',      -- rss / fss_bodo (비-RSS API 어댑터)
    active INTEGER DEFAULT 1,
    added_at TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS source_history(
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    event TEXT NOT NULL,          -- added / url_changed / deactivated / reactivated
    detail TEXT,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fetch_log(
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    run_at TEXT NOT NULL,
    status TEXT NOT NULL,         -- ok / http_error / parse_error / error
    http_status INTEGER,
    items_found INTEGER DEFAULT 0,
    items_new INTEGER DEFAULT 0,
    error TEXT
);
CREATE TABLE IF NOT EXISTS articles(
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    url_hash TEXT UNIQUE NOT NULL,
    published_at TEXT,            -- UTC 'YYYY-MM-DD HH:MM:SS' (없으면 수집시각)
    snippet TEXT,                 -- RSS 제공 요약 앞 300자 (본문 저장 금지)
    collected_at TEXT NOT NULL,
    analyzed INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_articles_published ON articles(published_at);
CREATE INDEX IF NOT EXISTS idx_articles_analyzed ON articles(analyzed);
CREATE TABLE IF NOT EXISTS keywords(
    id INTEGER PRIMARY KEY,
    term TEXT UNIQUE NOT NULL,
    category TEXT,
    status TEXT DEFAULT 'active', -- active / candidate / archived
    first_seen TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS article_keywords(
    article_id INTEGER NOT NULL REFERENCES articles(id),
    keyword_id INTEGER NOT NULL REFERENCES keywords(id),
    PRIMARY KEY(article_id, keyword_id)
);
CREATE INDEX IF NOT EXISTS idx_ak_keyword ON article_keywords(keyword_id);
-- 법령 레이더: 최근 제·개정/시행예정 법령과 미국 행정명령 (본문 미저장, 메타+공식 링크만)
CREATE TABLE IF NOT EXISTS law_events(
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    name TEXT NOT NULL,           -- 법령명 / 행정명령 제목
    kind_name TEXT,               -- 법률/대통령령/부령/Executive Order …
    ministry TEXT,                -- 소관부처 (미국은 대통령실)
    revision TEXT,                -- 제정/일부개정/전부개정/타법개정/행정명령
    promulgated TEXT,             -- 공포(서명)일 'YYYY-MM-DD'
    effective TEXT,               -- 시행일 'YYYY-MM-DD' (미정·해당없음 NULL)
    url TEXT NOT NULL,            -- 공식 원문 링크(law.go.kr / federalregister.gov)
    url_hash TEXT UNIQUE NOT NULL,
    collected_at TEXT NOT NULL,
    reason TEXT,                  -- 공식 제개정이유·주요내용(law.go.kr 공포문 요약 / 연방관보 abstract) 캐시
    reason_fetched TEXT,          -- 캐시 시각(실패 시에도 기록해 재시도 폭주 방지)
    impact_md TEXT,               -- LLM 교안 영향 분석(마크다운)
    impact_updated TEXT,
    impact_model TEXT
);
CREATE INDEX IF NOT EXISTS idx_law_effective ON law_events(effective);
CREATE INDEX IF NOT EXISTS idx_law_promulgated ON law_events(promulgated);
-- 법령별 '자사 연수 영향 점검' 키워드 (법령당 복수) — 각 키워드로 KBI 통합검색해
-- 개정 영향을 받는 기존 연수를 찾는다. 전역 키워드 사전과 무관한 단순 문자열 목록.
CREATE TABLE IF NOT EXISTS law_impact_keywords(
    law_id INTEGER NOT NULL REFERENCES law_events(id) ON DELETE CASCADE,
    term TEXT NOT NULL,
    source TEXT DEFAULT 'ai',     -- ai(영향분석 자동) / manual(사용자 추가)
    at TEXT NOT NULL,
    PRIMARY KEY(law_id, term)
);
-- 강사 후보: 연락처(이메일·전화) 컬럼을 의도적으로 두지 않는다
CREATE TABLE IF NOT EXISTS experts(
    id INTEGER PRIMARY KEY,
    display TEXT NOT NULL,        -- 공개 표시명 예: '홍길동 교수(OO대)'
    profile_url TEXT NOT NULL,    -- 공개 프로필/소속기관 페이지 URL
    keyword TEXT,
    source_url TEXT,              -- 근거 기사 URL
    added_at TEXT NOT NULL,
    note TEXT
);
-- 자동 발견 강사 후보(검토 대기열): 공개 기사에서 추출한 공개 활동 정보만.
-- kind='link'  : RSS 요약 안에서 발견된 프로필성 링크(found_url)
-- kind='mention': 제목·스니펫의 인물 언급(이름+직함[+소속]) — 프로필 URL은 검토 시 확정
CREATE TABLE IF NOT EXISTS expert_candidates(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,           -- 표시명(공개 기사 추출)
    kind TEXT NOT NULL,           -- link / mention
    found_url TEXT,               -- kind=link일 때 발견 URL (mailto/tel은 수집 단계에서 차단)
    dedupe_key TEXT UNIQUE NOT NULL,
    article_id INTEGER REFERENCES articles(id),
    keyword TEXT,
    contact_hint TEXT,            -- '이메일'/'전화'/'이메일,전화' — 연락처 값 자체는 저장 금지
    status TEXT DEFAULT 'new',    -- new / promoted / dismissed
    found_at TEXT NOT NULL
);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(expert_candidates)").fetchall()}
    if cols and "contact_hint" not in cols:
        conn.execute("ALTER TABLE expert_candidates ADD COLUMN contact_hint TEXT")
    kcols = {r["name"] for r in conn.execute("PRAGMA table_info(keywords)").fetchall()}
    # AI 개념 정리·퀴즈·팟캐스트 대본·썸네일·쇼츠(생성 AI) 저장 컬럼
    for col in ("concept_md", "concept_updated", "concept_model",
                "quiz_md", "quiz_updated", "quiz_model",
                "podcast_md", "podcast_updated", "podcast_model",
                "thumb_updated", "thumb_model",
                "shorts_brief", "shorts_updated", "shorts_model"):
        if kcols and col not in kcols:
            conn.execute(f"ALTER TABLE keywords ADD COLUMN {col} TEXT")
    # 후보 자동 분류(triage): 추적가치 점수·소스수
    if kcols and "score" not in kcols:
        conn.execute("ALTER TABLE keywords ADD COLUMN score REAL DEFAULT 0")
    if kcols and "n_sources" not in kcols:
        conn.execute("ALTER TABLE keywords ADD COLUMN n_sources INTEGER DEFAULT 0")
    scols = {r["name"] for r in conn.execute("PRAGMA table_info(sources)").fetchall()}
    if scols and "kind" not in scols:
        conn.execute("ALTER TABLE sources ADD COLUMN kind TEXT DEFAULT 'rss'")
    lcols = {r["name"] for r in conn.execute("PRAGMA table_info(law_events)").fetchall()}
    # 제개정이유 캐시 + LLM 교안 영향 분석 저장 컬럼
    for col in ("reason", "reason_fetched", "impact_md", "impact_updated", "impact_model"):
        if lcols and col not in lcols:
            conn.execute(f"ALTER TABLE law_events ADD COLUMN {col} TEXT")
    # 개발 중 잠깐 쓰였던 후보-제안 테이블 정리(운영 배포된 적 없음)
    conn.execute("DROP TABLE IF EXISTS law_keyword_suggestions")


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()


SOURCES_HEADER = """\
# ClippingNews 소스 레지스트리
# 웹 '소스' 화면 또는 이 파일 직접 편집으로 관리 (검증: docs/verification-report.md)
# tier: T1 정부·공공 공식 / T2 언론·전문지 / T3 학술 / T4 커뮤니티(교차검증 필요)
# 변경 사항은 다음 수집(또는 화면 저장) 때 DB에 반영되고 source_history에 이력이 남음

"""


API_KEYS_PATH = CONFIG_DIR / "apikeys.yaml"


def load_api_keys() -> dict:
    """외부 API 인증키 로드 (config/apikeys.yaml — gitignore 대상)."""
    if not API_KEYS_PATH.exists():
        return {}
    return yaml.safe_load(API_KEYS_PATH.read_text(encoding="utf-8")) or {}


def save_api_key(name: str, value: str) -> None:
    keys = load_api_keys()
    keys[name] = value
    API_KEYS_PATH.write_text(
        "# 외부 API 인증키 — 웹 '설정' 화면에서 관리 (공유·커밋 금지)\n"
        + yaml.safe_dump(keys, allow_unicode=True, sort_keys=False),
        encoding="utf-8")


def load_sources_yaml() -> list[dict]:
    cfg = yaml.safe_load((CONFIG_DIR / "sources.yaml").read_text(encoding="utf-8")) or {}
    return cfg.get("sources") or []


def save_sources_yaml(sources: list[dict]) -> None:
    body = yaml.safe_dump({"sources": sources}, allow_unicode=True, sort_keys=False, width=200)
    (CONFIG_DIR / "sources.yaml").write_text(SOURCES_HEADER + body, encoding="utf-8")


def sync_sources(conn: sqlite3.Connection) -> list[str]:
    """config/sources.yaml → sources 테이블 동기화. 변경 이력을 source_history에 기록."""
    events: list[str] = []
    now = utcnow()
    yaml_names = set()
    for s in load_sources_yaml():
        yaml_names.add(s["name"])
        active = 0 if s.get("active") is False else 1
        row = conn.execute("SELECT * FROM sources WHERE name=?", (s["name"],)).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO sources(name,url,homepage,category,tier,lang,kind,active,added_at,note) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (s["name"], s["url"], s.get("homepage"), s.get("category"), s.get("tier"),
                 s.get("lang", "ko"), s.get("kind", "rss"), active, now, s.get("note")),
            )
            conn.execute(
                "INSERT INTO source_history(source_id,event,detail,at) VALUES(?,?,?,?)",
                (cur.lastrowid, "added", s["url"], now),
            )
            events.append(f"소스 추가: {s['name']}")
        else:
            if (row["kind"] or "rss") != s.get("kind", "rss"):
                conn.execute("UPDATE sources SET kind=? WHERE id=?", (s.get("kind", "rss"), row["id"]))
            if row["url"] != s["url"]:
                conn.execute("UPDATE sources SET url=? WHERE id=?", (s["url"], row["id"]))
                conn.execute(
                    "INSERT INTO source_history(source_id,event,detail,at) VALUES(?,?,?,?)",
                    (row["id"], "url_changed", f"{row['url']} -> {s['url']}", now),
                )
                events.append(f"URL 변경: {s['name']}")
            if row["active"] != active:
                conn.execute("UPDATE sources SET active=? WHERE id=?", (active, row["id"]))
                ev = "reactivated" if active else "deactivated"
                conn.execute(
                    "INSERT INTO source_history(source_id,event,detail,at) VALUES(?,?,?,?)",
                    (row["id"], ev, "sources.yaml", now),
                )
                events.append(f"{ev}: {s['name']}")
    # yaml에서 제거된 소스는 비활성화(데이터·이력은 보존)
    for row in conn.execute("SELECT id,name,active FROM sources").fetchall():
        if row["name"] not in yaml_names and row["active"]:
            conn.execute("UPDATE sources SET active=0 WHERE id=?", (row["id"],))
            conn.execute(
                "INSERT INTO source_history(source_id,event,detail,at) VALUES(?,?,?,?)",
                (row["id"], "deactivated", "sources.yaml에서 제거됨", now),
            )
            events.append(f"비활성화: {row['name']}")
    conn.commit()
    return events


# ── 통계 쿼리 (대시보드·리포트 공용) ──────────────────────────────

def top_keywords(conn, days: int = 7, limit: int = 20, status: str = "active"):
    return conn.execute(
        """
        SELECT k.id, k.term, k.category, COUNT(*) AS mentions,
               COUNT(DISTINCT a.source_id) AS n_sources
        FROM article_keywords ak
        JOIN keywords k ON k.id = ak.keyword_id
        JOIN articles a ON a.id = ak.article_id
        WHERE k.status = ? AND a.published_at >= datetime('now', ?)
        GROUP BY k.id ORDER BY mentions DESC LIMIT ?
        """,
        (status, f"-{days} days", limit),
    ).fetchall()


def keyword_daily_series(conn, keyword_id: int, days: int = 30):
    return conn.execute(
        """
        SELECT date(a.published_at, '+9 hours') AS d, COUNT(*) AS n
        FROM article_keywords ak JOIN articles a ON a.id = ak.article_id
        WHERE ak.keyword_id = ? AND a.published_at >= datetime('now', ?)
        GROUP BY d ORDER BY d
        """,
        (keyword_id, f"-{days} days"),
    ).fetchall()


def keywords_weekly_matrix(conn, keyword_ids: list[int], weeks: int = 8):
    """키워드별 주간 언급 수 (트렌드 차트용). 반환: {keyword_id: {week_start: n}}"""
    if not keyword_ids:
        return {}
    ph = ",".join("?" * len(keyword_ids))
    rows = conn.execute(
        f"""
        SELECT ak.keyword_id AS kid,
               date(a.published_at, '+9 hours', 'weekday 0', '-6 days') AS wk,
               COUNT(*) AS n
        FROM article_keywords ak JOIN articles a ON a.id = ak.article_id
        WHERE ak.keyword_id IN ({ph}) AND a.published_at >= datetime('now', ?)
        GROUP BY kid, wk ORDER BY wk
        """,
        (*keyword_ids, f"-{weeks * 7} days"),
    ).fetchall()
    out: dict[int, dict[str, int]] = {}
    for r in rows:
        out.setdefault(r["kid"], {})[r["wk"]] = r["n"]
    return out


def keywords_with_counts(conn, days: int = 30):
    """활성 키워드 + 최근 언급 수(7일/기간). 카테고리 뷰용."""
    return conn.execute(
        """
        SELECT k.id, k.term, k.category,
               (SELECT COUNT(*) FROM article_keywords ak JOIN articles a ON a.id=ak.article_id
                WHERE ak.keyword_id=k.id AND a.published_at>=datetime('now','-7 days')) AS m7,
               (SELECT COUNT(*) FROM article_keywords ak JOIN articles a ON a.id=ak.article_id
                WHERE ak.keyword_id=k.id AND a.published_at>=datetime('now', ?)) AS mN
        FROM keywords k WHERE k.status='active'
        ORDER BY mN DESC, k.term
        """,
        (f"-{days} days",),
    ).fetchall()


def group_keywords_by_category(conn, days: int = 30):
    """config/categories.yaml 기반으로 그룹→카테고리→키워드 3단 구조 생성.
    반환: [{name, desc, total, categories: [{name, total, keywords: [row...]}]}]"""
    cfg = yaml.safe_load((CONFIG_DIR / "categories.yaml").read_text(encoding="utf-8")) or {}
    groups_def = cfg.get("groups") or []
    # 카테고리 → 그룹 매핑
    cat_to_group = {}
    for g in groups_def:
        for m in g.get("members", []):
            cat_to_group[m] = g["name"]

    rows = keywords_with_counts(conn, days=days)
    by_cat: dict[str, list] = {}
    for r in rows:
        by_cat.setdefault(r["category"] or "미분류", []).append(r)

    out = []
    used_cats = set()
    for g in groups_def:
        cats = []
        for cat in g.get("members", []):
            kws = by_cat.get(cat, [])
            used_cats.add(cat)
            cats.append({"name": cat, "keywords": kws,
                         "total": sum(k["mN"] for k in kws)})
        cats = [c for c in cats if c["keywords"]] or cats  # 빈 카테고리도 표시
        out.append({"name": g["name"], "desc": g.get("desc", ""),
                    "categories": cats,
                    "total": sum(c["total"] for c in cats)})
    # 그룹에 속하지 않은 카테고리 → '기타'
    other = [{"name": cat, "keywords": kws, "total": sum(k["mN"] for k in kws)}
             for cat, kws in by_cat.items() if cat not in used_cats]
    if other:
        out.append({"name": "기타", "desc": "그룹 미지정 카테고리",
                    "categories": sorted(other, key=lambda c: -c["total"]),
                    "total": sum(c["total"] for c in other)})
    return out


def _like_escape(q: str) -> str:
    r"""LIKE 부분일치 패턴 생성 (%·_ 이스케이프, ESCAPE '\' 와 함께 사용)."""
    return "%" + q.replace("%", r"\%").replace("_", r"\_") + "%"


def active_keywords_count(conn, q: str = "") -> int:
    sql = "SELECT COUNT(*) c FROM keywords WHERE status='active'"
    args: list = []
    if q:
        sql += r" AND term LIKE ? ESCAPE '\'"
        args.append(_like_escape(q))
    return conn.execute(sql, args).fetchone()["c"]


def active_keywords_page(conn, limit: int = 50, offset: int = 0, q: str = ""):
    """활성 키워드 목록(30일 언급 순) 한 페이지. 단일 패스 집계 — 상관 서브쿼리보다 빠름.
    q가 있으면 용어 부분일치로 좁힌다 (정렬은 동일하게 언급 순 유지)."""
    where, args = "k.status='active'", []
    if q:
        where += r" AND k.term LIKE ? ESCAPE '\'"
        args.append(_like_escape(q))
    return conn.execute(
        f"""SELECT k.id, k.term, k.category,
             SUM(CASE WHEN a.published_at >= datetime('now','-7 days') THEN 1 ELSE 0 END) AS m7,
             COUNT(a.id) AS m30
           FROM keywords k
           LEFT JOIN article_keywords ak ON ak.keyword_id = k.id
           LEFT JOIN articles a ON a.id = ak.article_id AND a.published_at >= datetime('now','-30 days')
           WHERE {where}
           GROUP BY k.id ORDER BY m30 DESC, k.term
           LIMIT ? OFFSET ?""",
        (*args, limit, offset),
    ).fetchall()


def candidates_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) c FROM keywords WHERE status='candidate'").fetchone()["c"]


def candidates_page(conn, limit: int = 30, offset: int = 0):
    """후보 키워드 한 페이지 + 각 후보의 근거 기사(현재 페이지 분만 조회 → 로드 시간 절감).
    추적가치 점수(score) 높은 순으로 정렬 — 의미 있는 후보가 먼저 검토되게 한다."""
    rows = conn.execute(
        "SELECT id, term, note, score, n_sources FROM keywords WHERE status='candidate' "
        "ORDER BY score DESC, id DESC LIMIT ? OFFSET ?",
        (limit, offset),
    ).fetchall()
    return [{"id": c["id"], "term": c["term"], "note": c["note"],
             "score": c["score"], "n_sources": c["n_sources"],
             "examples": articles_for_candidate(conn, c["term"])} for c in rows]


def articles_for_candidate(conn, term: str, days: int = 21, limit: int = 3):
    """후보 키워드가 등장한 최근 기사(제목 부분일치). 포함 여부·분류 판단용 근거 링크.
    후보는 아직 태깅되지 않으므로 title LIKE로 찾고 T1(공식)·최신 우선."""
    like = "%" + term.replace("%", r"\%").replace("_", r"\_") + "%"
    return conn.execute(
        r"""SELECT a.title, a.url, a.published_at, s.name AS source_name, s.tier
        FROM articles a JOIN sources s ON s.id = a.source_id
        WHERE a.title LIKE ? ESCAPE '\' AND a.published_at >= datetime('now', ?)
        ORDER BY (s.tier='T1') DESC, a.published_at DESC LIMIT ?""",
        (like, f"-{days} days", limit),
    ).fetchall()


def category_options() -> list[dict]:
    """categories.yaml 기반 분류 선택지(그룹→카테고리). 승인·분류변경 드롭다운 공용 소스."""
    cfg = yaml.safe_load((CONFIG_DIR / "categories.yaml").read_text(encoding="utf-8")) or {}
    return [{"group": g["name"], "cats": list(g.get("members", []))}
            for g in (cfg.get("groups") or [])]


def law_impact_keywords(conn, law_id: int) -> list[dict]:
    """법령의 '자사 연수 영향 점검' 키워드 목록(수동 우선, 그다음 최신순)."""
    rows = conn.execute(
        "SELECT term, source FROM law_impact_keywords WHERE law_id=? "
        "ORDER BY (source!='manual'), at DESC, term", (law_id,)).fetchall()
    return [{"term": r["term"], "source": r["source"]} for r in rows]


def add_law_impact_keyword(conn, law_id: int, term: str, source: str = "ai",
                           commit: bool = True) -> bool:
    """법령에 연수 영향 점검 키워드 추가(복수 저장). 중복이면 무시. 추가되면 True."""
    term = (term or "").strip()
    if not term:
        return False
    cur = conn.execute(
        "INSERT OR IGNORE INTO law_impact_keywords(law_id,term,source,at) VALUES(?,?,?,?)",
        (law_id, term, source, utcnow()))
    if commit:
        conn.commit()
    return cur.rowcount > 0


def remove_law_impact_keyword(conn, law_id: int, term: str) -> None:
    conn.execute("DELETE FROM law_impact_keywords WHERE law_id=? AND term=?",
                 (law_id, (term or "").strip()))
    conn.commit()


def articles_for_keyword(conn, keyword_id: int, limit: int = 50):
    return conn.execute(
        """
        SELECT a.*, s.name AS source_name, s.tier
        FROM article_keywords ak
        JOIN articles a ON a.id = ak.article_id
        JOIN sources s ON s.id = a.source_id
        WHERE ak.keyword_id = ?
        ORDER BY a.published_at DESC LIMIT ?
        """,
        (keyword_id, limit),
    ).fetchall()


def related_keywords(conn, keyword_id: int, days: int = 90, limit: int = 10):
    """동시 언급(같은 기사에 함께 태깅) 기반 연관 키워드."""
    return conn.execute(
        """
        SELECT k2.id, k2.term, COUNT(*) AS together
        FROM article_keywords ak1
        JOIN article_keywords ak2 ON ak1.article_id = ak2.article_id
             AND ak2.keyword_id != ak1.keyword_id
        JOIN keywords k2 ON k2.id = ak2.keyword_id AND k2.status='active'
        JOIN articles a ON a.id = ak1.article_id
        WHERE ak1.keyword_id = ? AND a.published_at >= datetime('now', ?)
        GROUP BY k2.id ORDER BY together DESC LIMIT ?
        """,
        (keyword_id, f"-{days} days", limit),
    ).fetchall()


def keyword_graph(conn, days: int = 30, limit_nodes: int = 60, min_together: int = 2):
    """키워드 관계 그래프 데이터(동시 언급 기반).
    노드=기간 내 언급 상위 활성 키워드, 엣지=같은 기사 동시 태깅 횟수.
    반환: {nodes:[{id,term,category,group,gi,mentions}], edges:[{s,t,w}], groups:[{name,gi}]}"""
    since = f"-{days} days"
    nodes_rows = conn.execute(
        """SELECT k.id, k.term, k.category, COUNT(*) AS mentions
           FROM article_keywords ak
           JOIN keywords k ON k.id = ak.keyword_id
           JOIN articles a ON a.id = ak.article_id
           WHERE k.status='active' AND a.published_at >= datetime('now', ?)
           GROUP BY k.id ORDER BY mentions DESC LIMIT ?""",
        (since, limit_nodes),
    ).fetchall()
    ids = [r["id"] for r in nodes_rows]

    # 카테고리 → 그룹 매핑(색상 그룹핑용, categories.yaml 단일 소스)
    cfg = yaml.safe_load((CONFIG_DIR / "categories.yaml").read_text(encoding="utf-8")) or {}
    groups_def = cfg.get("groups") or []
    group_order = [g["name"] for g in groups_def]
    cat_to_group = {m: g["name"] for g in groups_def for m in g.get("members", [])}

    def group_of(cat):
        return cat_to_group.get(cat or "", "기타")

    def gi_of(name):
        return group_order.index(name) if name in group_order else len(group_order)

    edges = []
    if len(ids) >= 2:
        ph = ",".join("?" * len(ids))
        rows = conn.execute(
            f"""SELECT ak1.keyword_id AS s, ak2.keyword_id AS t, COUNT(*) AS w
                FROM article_keywords ak1
                JOIN article_keywords ak2
                     ON ak1.article_id = ak2.article_id AND ak1.keyword_id < ak2.keyword_id
                JOIN articles a ON a.id = ak1.article_id
                WHERE ak1.keyword_id IN ({ph}) AND ak2.keyword_id IN ({ph})
                      AND a.published_at >= datetime('now', ?)
                GROUP BY s, t HAVING w >= ? ORDER BY w DESC""",
            (*ids, *ids, since, min_together),
        ).fetchall()
        edges = [{"s": r["s"], "t": r["t"], "w": r["w"]} for r in rows]

    nodes = []
    for r in nodes_rows:
        gname = group_of(r["category"])
        nodes.append({"id": r["id"], "term": r["term"], "category": r["category"] or "미분류",
                      "group": gname, "gi": gi_of(gname), "mentions": r["mentions"]})
    used_gis = sorted({n["gi"] for n in nodes})
    legend = [{"name": (group_order[gi] if gi < len(group_order) else "기타"), "gi": gi} for gi in used_gis]
    return {"nodes": nodes, "edges": edges, "groups": legend}


def source_status(conn):
    """소스별 최근 수집 상태 (링크 생존 모니터링)."""
    return conn.execute(
        """
        SELECT s.*,
               (SELECT COUNT(*) FROM articles a WHERE a.source_id = s.id) AS n_articles,
               f.run_at AS last_run, f.status AS last_status,
               f.items_new AS last_new, f.error AS last_error
        FROM sources s
        LEFT JOIN fetch_log f ON f.id = (
            SELECT id FROM fetch_log WHERE source_id = s.id ORDER BY id DESC LIMIT 1
        )
        ORDER BY s.tier, s.name
        """
    ).fetchall()
