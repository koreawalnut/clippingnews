# -*- coding: utf-8 -*-
"""RSS 수집기.

- 활성 소스를 순회하며 새 기사 메타데이터만 저장(제목·URL·발행일·스니펫 300자)
- 도메인당 최소 요청 간격 유지(예의 있는 수집), 실패는 fetch_log에 기록
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from calendar import timegm
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import feedparser

from . import db, experts_auto

UA = "ClippingNewsBot/0.1 (personal RSS reader for training course planning)"
# 일부 언론사·보안장비는 'Bot' 포함 UA의 연결을 즉시 끊음(예: asiae.co.kr) → 실패 시 이 UA로 1회 재시도
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120 Safari/537.36")
HOST_DELAY = {"www.reddit.com": 7.0}  # reddit은 엄격한 속도 제한 확인됨


def _make_ssl_context() -> ssl.SSLContext:
    """OS 기본 신뢰 저장소에 추가 CA를 얹은 컨텍스트(검증은 항상 유지).

    - config/certs/*.pem|.cer|.crt 를 전부 추가 신뢰 — 폐쇄망 서버처럼 OS 루트
      저장소가 낡아 최신 공인 루트(ISRG 등)가 없는 환경은 여기 든 certifi 번들
      (cacert.pem)로 커버되고, 사내 보안장비의 재서명 루트 CA(PEM)도 이 폴더에
      넣기만 하면 된다. Base64(PEM)여야 하며 DER 등 못 읽는 파일은 경고 후 무시.
    - CLIPPINGNEWS_CA_FILE 환경변수로 개별 PEM 지정도 계속 지원."""
    ctx = ssl.create_default_context()
    cert_dir = db.CONFIG_DIR / "certs"
    ca_files = sorted(cert_dir.glob("*")) if cert_dir.is_dir() else []
    extra_ca = os.environ.get("CLIPPINGNEWS_CA_FILE")
    if extra_ca:
        ca_files.append(Path(extra_ca))
    for f in ca_files:
        if f.suffix.lower() not in (".pem", ".cer", ".crt"):
            continue
        try:
            ctx.load_verify_locations(cafile=str(f))
        except Exception as e:
            print(f"[collector] CA 파일 무시(읽기 실패, PEM 형식인지 확인): {f} — {e}")
    return ctx


_SSL_CTX = _make_ssl_context()
DEFAULT_DELAY = 2.0
SNIPPET_LEN = 300

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_last_hit: dict[str, float] = {}


def _polite_wait(url: str) -> None:
    host = urlparse(url).netloc
    delay = HOST_DELAY.get(host, DEFAULT_DELAY)
    last = _last_hit.get(host)
    if last is not None:
        wait = delay - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
    _last_hit[host] = time.monotonic()


def _fetch_raw(url: str) -> tuple[bytes, int]:
    """피드 다운로드. 봇 UA가 차단·오류나면 도메인 간격을 지킨 뒤 브라우저 UA로 1회 재시도."""
    last_err: Exception | None = None
    for i, ua in enumerate((UA, BROWSER_UA)):
        if i:
            _polite_wait(url)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=25, context=_SSL_CTX) as r:
                return r.read(3_000_000), r.status
        except Exception as e:
            last_err = e
    raise last_err  # type: ignore[misc]


def _clean_snippet(html: str) -> str:
    text = _WS_RE.sub(" ", _TAG_RE.sub(" ", html or "")).strip()
    return text[:SNIPPET_LEN]


def _entry_published(entry) -> str | None:
    for attr in ("published_parsed", "updated_parsed"):
        st = getattr(entry, attr, None)
        if st:
            return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(timegm(st)))
    return None


_KST = timezone(timedelta(hours=9))


def _fss_snippet(content_kor: str) -> str:
    """FSS 보도자료 본문에서 스니펫 추출(본문 전문 저장 안 함). HTML 엔티티·개행표기 정리."""
    t = html.unescape(content_kor or "")
    t = t.replace("u203B", " ").replace("※", " ")
    t = _WS_RE.sub(" ", t).strip()
    return t[:SNIPPET_LEN]


def _fss_published_utc(reg_date: str, fallback: str) -> str:
    """'YYYY-MM-DD HH:MM:SS'(KST) → UTC 'YYYY-MM-DD HH:MM:SS'."""
    try:
        dt = datetime.strptime(reg_date.strip()[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=_KST)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return fallback


def fetch_fss_bodo(conn, source) -> tuple[str, int, int, str | None]:
    """금융감독원 보도자료 Open API 어댑터 (최근 30일, JSON/cp949). 인증키는 설정에서 로드."""
    now = db.utcnow()
    key = (db.load_api_keys().get("fss") or "").strip()
    if not key:
        err = "FSS 인증키 미설정 (설정 화면에서 등록)"
        conn.execute("INSERT INTO fetch_log(source_id,run_at,status,error) VALUES(?,?,?,?)",
                     (source["id"], now, "error", err))
        conn.commit()
        return "error", 0, 0, err
    end = datetime.now(_KST).date()
    start = end - timedelta(days=29)  # API 최대 조회기간 1개월
    url = (f"{source['url']}?apiType=json"
           f"&startDate={start.isoformat()}&endDate={end.isoformat()}&authKey={key}")
    _polite_wait(source["url"])
    # FSS 서버는 'Bot' 포함 UA를 차단하므로 브라우저 UA 사용
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=25, context=_SSL_CTX) as r:
            raw = r.read(5_000_000)
            http_status = r.status
        data = json.loads(raw.decode("cp949", errors="replace"))
        resp = data.get("reponse") or data.get("response") or {}  # 공식 응답키 오타 대응
    except Exception as e:
        conn.execute("INSERT INTO fetch_log(source_id,run_at,status,error) VALUES(?,?,?,?)",
                     (source["id"], now, "error", f"{type(e).__name__}: {e}"[:200]))
        conn.commit()
        return "error", 0, 0, str(e)

    code = str(resp.get("resultCode", ""))
    items = resp.get("result") or []
    if code not in ("1", "000") and not items:  # 정상(1)/데이터 있음 외
        msg = f"resultCode={code} {resp.get('resultMsg','')}"[:200]
        # 데이터 없음(900)은 오류가 아니라 0건으로 처리
        if code == "900":
            conn.execute("INSERT INTO fetch_log(source_id,run_at,status,http_status,items_found,items_new) "
                         "VALUES(?,?,?,?,?,?)", (source["id"], now, "ok", http_status, 0, 0))
            conn.commit()
            return "ok", 0, 0, None
        conn.execute("INSERT INTO fetch_log(source_id,run_at,status,http_status,error) VALUES(?,?,?,?,?)",
                     (source["id"], now, "api_error", http_status, msg))
        conn.commit()
        return "api_error", 0, 0, msg

    found, new = len(items), 0
    for it in items:
        link = (it.get("originUrl") or "").strip()
        title = _WS_RE.sub(" ", (it.get("subject") or "")).strip()
        if not link or not title:
            continue
        url_hash = hashlib.sha256(link.encode("utf-8")).hexdigest()
        published = _fss_published_utc(it.get("regDate", ""), now)
        snippet = _fss_snippet(it.get("contentKor", ""))
        cur = conn.execute(
            "INSERT OR IGNORE INTO articles(source_id,title,url,url_hash,published_at,snippet,collected_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (source["id"], title, link, url_hash, published, snippet, now))
        new += cur.rowcount
    conn.execute(
        "INSERT INTO fetch_log(source_id,run_at,status,http_status,items_found,items_new) "
        "VALUES(?,?,?,?,?,?)", (source["id"], now, "ok", http_status, found, new))
    conn.commit()
    return "ok", found, new, None


_DART_ROW_RE = re.compile(
    r"onclick=\"selectBodo\('(\d+)'\); return false;\"\s+title=\"([^\"]*)\".*?</a>.*?(\d{4})\.(\d{2})\.(\d{2})",
    re.S)


def fetch_dart_bodo(conn, source) -> tuple[str, int, int, str | None]:
    """DART(전자공시) '기업공시 길라잡이' 보도자료 목록 스크랩.

    개별기업 공시(고빈도·저의미)는 제외하고 정책·제도성 보도자료만 수집한다.
    목록 페이지 HTML의 각 행에서 seqno·제목·작성일자를 추출하고, 상세는
    GET으로 접근 가능한 selectBodo.do?seqno=... 링크로 저장한다(본문 미저장)."""
    now = db.utcnow()
    _polite_wait(source["url"])
    # FSS 계열 서버는 'Bot' 포함 UA를 차단하므로 브라우저 UA 사용
    try:
        req = urllib.request.Request(source["url"], headers={"User-Agent": BROWSER_UA, "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=25, context=_SSL_CTX) as r:
            charset = r.headers.get_content_charset() or "utf-8"
            page = r.read(3_000_000).decode(charset, "replace")
            http_status = r.status
    except Exception as e:
        conn.execute("INSERT INTO fetch_log(source_id,run_at,status,error) VALUES(?,?,?,?)",
                     (source["id"], now, "error", f"{type(e).__name__}: {e}"[:200]))
        conn.commit()
        return "error", 0, 0, str(e)

    rows = _DART_ROW_RE.findall(page)
    if not rows:  # 구조 변경 등으로 파싱 실패
        err = "보도자료 목록 파싱 실패(페이지 구조 변경 가능)"
        conn.execute("INSERT INTO fetch_log(source_id,run_at,status,http_status,error) VALUES(?,?,?,?,?)",
                     (source["id"], now, "parse_error", http_status, err))
        conn.commit()
        return "parse_error", 0, 0, err

    found, new = len(rows), 0
    for seq, title, y, m, d in rows:
        title = _WS_RE.sub(" ", html.unescape(title)).strip()
        if not title:
            continue
        link = f"https://dart.fss.or.kr/info/selectBodo.do?seqno={seq}"
        url_hash = hashlib.sha256(link.encode("utf-8")).hexdigest()
        # 작성일자(시각 없음)를 정오 KST로 앵커 → UTC 변환해도 같은 날짜로 표기됨
        published = _fss_published_utc(f"{y}-{m}-{d} 12:00:00", now)
        cur = conn.execute(
            "INSERT OR IGNORE INTO articles(source_id,title,url,url_hash,published_at,snippet,collected_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (source["id"], title, link, url_hash, published, "", now))
        new += cur.rowcount
    conn.execute(
        "INSERT INTO fetch_log(source_id,run_at,status,http_status,items_found,items_new) "
        "VALUES(?,?,?,?,?,?)", (source["id"], now, "ok", http_status, found, new))
    conn.commit()
    return "ok", found, new, None


def fetch_source(conn, source) -> tuple[str, int, int, str | None]:
    """단일 소스 수집. 반환: (status, found, new, error)"""
    kind = (source["kind"] if "kind" in source.keys() else None) or "rss"
    if kind == "fss_bodo":
        return fetch_fss_bodo(conn, source)
    if kind == "dart_bodo":
        return fetch_dart_bodo(conn, source)
    _polite_wait(source["url"])
    now = db.utcnow()
    try:
        raw, http_status = _fetch_raw(source["url"])
    except urllib.error.HTTPError as e:
        conn.execute(
            "INSERT INTO fetch_log(source_id,run_at,status,http_status,error) VALUES(?,?,?,?,?)",
            (source["id"], now, "http_error", e.code, str(e)[:200]),
        )
        conn.commit()
        return "http_error", 0, 0, str(e)
    except Exception as e:
        conn.execute(
            "INSERT INTO fetch_log(source_id,run_at,status,error) VALUES(?,?,?,?)",
            (source["id"], now, "error", f"{type(e).__name__}: {e}"[:200]),
        )
        conn.commit()
        return "error", 0, 0, str(e)

    feed = feedparser.parse(raw)
    if feed.bozo and not feed.entries:
        err = str(getattr(feed, "bozo_exception", "parse error"))[:200]
        conn.execute(
            "INSERT INTO fetch_log(source_id,run_at,status,http_status,error) VALUES(?,?,?,?,?)",
            (source["id"], now, "parse_error", http_status, err),
        )
        conn.commit()
        return "parse_error", 0, 0, err

    found = len(feed.entries)
    new = 0
    for e in feed.entries:
        link = getattr(e, "link", None)
        title = _WS_RE.sub(" ", getattr(e, "title", "") or "").strip()
        if not link or not title:
            continue
        url_hash = hashlib.sha256(link.encode("utf-8")).hexdigest()
        published = _entry_published(e) or now
        raw_summary = getattr(e, "summary", "") or ""
        snippet = _clean_snippet(raw_summary)
        cur = conn.execute(
            "INSERT OR IGNORE INTO articles(source_id,title,url,url_hash,published_at,snippet,collected_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (source["id"], title, link, url_hash, published, snippet, now),
        )
        new += cur.rowcount
        if cur.rowcount:  # RSS 요약 속 프로필성 앵커(강사·연사·프로필) 링크만 후보로 저장
            experts_auto.process_links(conn, cur.lastrowid, raw_summary)
    conn.execute(
        "INSERT INTO fetch_log(source_id,run_at,status,http_status,items_found,items_new) "
        "VALUES(?,?,?,?,?,?)",
        (source["id"], now, "ok", http_status, found, new),
    )
    conn.commit()
    return "ok", found, new, None


def collect_all(conn) -> list[dict]:
    """모든 활성 소스 수집. 소스 레지스트리 동기화 포함."""
    db.init_db(conn)
    for ev in db.sync_sources(conn):
        print(f"[sources] {ev}")
    results = []
    for source in conn.execute("SELECT * FROM sources WHERE active=1 ORDER BY id").fetchall():
        status, found, new, err = fetch_source(conn, source)
        results.append({"name": source["name"], "status": status, "found": found, "new": new, "error": err})
        mark = "OK " if status == "ok" else "!! "
        print(f"{mark}{source['name']:<22} {status:<11} 수신 {found:>3}건 / 신규 {new:>3}건" + (f"  ({err})" if err else ""))
    return results
