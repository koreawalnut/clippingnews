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
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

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


_FSC_ROW_RE = re.compile(
    r'<div class="subject">\s*<a href="([^"]+)"\s+title="([^"]*)".*?'
    r'<div class="day">\s*(\d{4})-(\d{2})-(\d{2})\s*</div>', re.S)
FSC_MAX_PAGES = 5  # 공백기 백필용 상한 — 새 글이 없는 페이지를 만나면 즉시 중단


def _fsc_link(href: str) -> str:
    """목록 href → 정규화된 상세 URL(검색·페이지 파라미터 제거).

    보도자료류 '/no010101/87953?srch...' → https://www.fsc.go.kr/no010101/87953
    (과거 RSS 링크와 동일 형식이라 기존 기사와 중복 저장되지 않음)
    규정변경예고 './po040301/view?noticeId=4183&...' → .../po040301/view?noticeId=4183"""
    p = urlparse(urljoin("https://www.fsc.go.kr/", html.unescape(href)))
    notice = parse_qs(p.query).get("noticeId")
    return f"https://www.fsc.go.kr{p.path}" + (f"?noticeId={notice[0]}" if notice else "")


def fetch_fsc_board(conn, source) -> tuple[str, int, int, str | None]:
    """금융위원회 게시판 목록 스크랩(보도자료·보도설명·공지사항·입법/규정변경예고).

    금융위 RSS(/about/fsc_bbs_rss)가 '점검 중' 503을 반환해 목록 페이지를 직접 파싱한다.
    제목·링크·등록일만 저장(본문 미저장). 1페이지부터 넘기며 새 글이 없는 페이지를
    만나면 멈춰, 평소엔 1회 요청이고 수집 공백 뒤에는 FSC_MAX_PAGES까지 백필한다."""
    now = db.utcnow()
    found = new = 0
    http_status = None
    try:
        for page_no in range(1, FSC_MAX_PAGES + 1):
            url = source["url"] if page_no == 1 else (
                source["url"] + ("&" if "?" in source["url"] else "?") + f"curPage={page_no}")
            _polite_wait(url)
            raw, http_status = _fetch_raw(url)
            rows = _FSC_ROW_RE.findall(raw.decode("utf-8", "replace"))
            if not rows:
                if page_no == 1:  # 구조 변경 등으로 파싱 실패
                    err = "금융위 게시판 목록 파싱 실패(페이지 구조 변경 가능)"
                    conn.execute("INSERT INTO fetch_log(source_id,run_at,status,http_status,error) "
                                 "VALUES(?,?,?,?,?)", (source["id"], now, "parse_error", http_status, err))
                    conn.commit()
                    return "parse_error", 0, 0, err
                break
            page_new = 0
            for href, title, y, m, d in rows:
                title = _WS_RE.sub(" ", html.unescape(title)).strip()
                if not title:
                    continue
                link = _fsc_link(href)
                url_hash = hashlib.sha256(link.encode("utf-8")).hexdigest()
                # 등록일자(시각 없음)를 정오 KST로 앵커 → UTC 변환해도 같은 날짜로 표기됨
                published = _fss_published_utc(f"{y}-{m}-{d} 12:00:00", now)
                cur = conn.execute(
                    "INSERT OR IGNORE INTO articles(source_id,title,url,url_hash,published_at,snippet,collected_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (source["id"], title, link, url_hash, published, "", now))
                page_new += cur.rowcount
            found += len(rows)
            new += page_new
            if page_new == 0:
                break
    except urllib.error.HTTPError as e:
        conn.execute("INSERT INTO fetch_log(source_id,run_at,status,http_status,error) VALUES(?,?,?,?,?)",
                     (source["id"], now, "http_error", e.code, str(e)[:200]))
        conn.commit()
        return "http_error", found, new, str(e)
    except Exception as e:
        conn.execute("INSERT INTO fetch_log(source_id,run_at,status,error) VALUES(?,?,?,?)",
                     (source["id"], now, "error", f"{type(e).__name__}: {e}"[:200]))
        conn.commit()
        return "error", found, new, str(e)
    conn.execute(
        "INSERT INTO fetch_log(source_id,run_at,status,http_status,items_found,items_new) "
        "VALUES(?,?,?,?,?,?)", (source["id"], now, "ok", http_status, found, new))
    conn.commit()
    return "ok", found, new, None


def _ymd_dash(s: str) -> str | None:
    """'YYYYMMDD' → 'YYYY-MM-DD'. 9999*(시행일 미정)·비정상 값은 None."""
    s = (s or "").strip()
    if len(s) == 8 and s.isdigit() and not s.startswith("9999"):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return None


def _insert_law(conn, source_id: int, now: str, *, name: str, kind_name: str | None,
                ministry: str | None, revision: str | None, promulgated: str | None,
                effective: str | None, url: str, reason: str | None = None) -> int:
    url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
    cur = conn.execute(
        "INSERT OR IGNORE INTO law_events(source_id,name,kind_name,ministry,revision,"
        "promulgated,effective,url,url_hash,collected_at,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (source_id, name, kind_name, ministry, revision, promulgated, effective, url, url_hash,
         now, reason[:_REASON_MAX] if reason else None))
    return cur.rowcount


_REASON_MAX = 6000  # 제개정이유(공포문 요약)만 캐시 — 조문 본문은 저장하지 않는다


def _lawgo_json(endpoint: str, params: dict, root: str) -> tuple[dict, int]:
    """law.go.kr DRF 호출 → (루트 노드, http_status).

    등록 OC가 검증 실패(승인 대기·IP 미등록)면 오류 JSON({"result": "...검증에 실패..."})이
    HTTP 200으로 오기 때문에 빈 수집으로 오인하기 쉽다 → 루트 키 부재를 감지해
    공용 'test' OC로 1회 재시도하고, 둘 다 실패하면 오류 메시지를 담아 예외를 낸다."""
    oc = (db.load_api_keys().get("lawgo") or "").strip() or "test"
    err = ""
    for attempt_oc in dict.fromkeys([oc, "test"]):
        url = (f"https://www.law.go.kr/DRF/{endpoint}?"
               + urlencode({**params, "OC": attempt_oc}))
        raw, http_status = _fetch_raw(url)
        data = json.loads(raw)
        node = data.get(root)
        if node:
            return node, http_status
        err = str(data.get("result") or data.get("msg") or data)[:120]
        if attempt_oc != "test":
            print(f"[laws] law.go.kr OC='{attempt_oc}' 오류({err}) → 'test'로 재시도")
    raise RuntimeError(f"law.go.kr 응답 오류: {err}")


def fetch_law_go(conn, source) -> tuple[str, int, int, str | None]:
    """국가법령정보센터(law.go.kr) Open API 어댑터.

    소스 URL의 쿼리(org=소관부처코드 또는 query=법령명검색어)를 필터로 사용해
    ① 최근 180일 공포 법령(target=law) ② 240일 내 시행예정 법령(target=eflaw)
    두 번 조회한다. OC(인증 이메일ID)는 설정의 'lawgo' 키, 없으면 'test'.
    본문은 저장하지 않고 법령명·구분·부처·공포/시행일·공식 링크만 남긴다."""
    now = db.utcnow()
    filters = {k: v[0] for k, v in parse_qs(urlparse(source["url"]).query).items()
               if k in ("org", "query", "knd")}
    today = datetime.now(_KST).date()
    calls = [
        {"target": "law", "sort": "ddes",
         "ancYd": f"{today - timedelta(days=180):%Y%m%d}~{today:%Y%m%d}"},
        {"target": "eflaw", "sort": "efasc",
         "efYd": f"{today:%Y%m%d}~{today + timedelta(days=240):%Y%m%d}"},
    ]
    found = new = 0
    try:
        for extra in calls:
            node, http_status = _lawgo_json(
                "lawSearch.do", {"type": "JSON", "display": 100, **extra, **filters}, "LawSearch")
            rows = node.get("law") or []
            if isinstance(rows, dict):  # 결과 1건이면 dict로 오는 API 특성
                rows = [rows]
            found += len(rows)
            for r in rows:
                mst = str(r.get("법령일련번호") or "").strip()
                name = _WS_RE.sub(" ", r.get("법령명한글") or "").strip()
                if not mst or not name:
                    continue
                new += _insert_law(
                    conn, source["id"], now, name=name,
                    kind_name=(r.get("법령구분명") or "").strip() or None,
                    ministry=(r.get("소관부처명") or "").strip() or None,
                    revision=(r.get("제개정구분명") or "").strip() or None,
                    promulgated=_ymd_dash(r.get("공포일자")),
                    effective=_ymd_dash(r.get("시행일자")),
                    url=f"https://www.law.go.kr/lsInfoP.do?lsiSeq={mst}")
    except Exception as e:
        conn.execute("INSERT INTO fetch_log(source_id,run_at,status,error) VALUES(?,?,?,?)",
                     (source["id"], now, "error", f"{type(e).__name__}: {e}"[:200]))
        conn.commit()
        return "error", found, new, str(e)
    conn.execute(
        "INSERT INTO fetch_log(source_id,run_at,status,http_status,items_found,items_new) "
        "VALUES(?,?,?,?,?,?)", (source["id"], now, "ok", http_status, found, new))
    conn.commit()
    return "ok", found, new, None


def fetch_fedreg(conn, source) -> tuple[str, int, int, str | None]:
    """미국 연방관보(federalregister.gov) API 어댑터 — AI 관련 행정명령 등.

    소스 URL 자체가 완성된 API 호출(JSON)이며 인증키가 필요 없다."""
    now = db.utcnow()
    try:
        raw, http_status = _fetch_raw(source["url"])
        results = json.loads(raw).get("results") or []
    except Exception as e:
        conn.execute("INSERT INTO fetch_log(source_id,run_at,status,error) VALUES(?,?,?,?)",
                     (source["id"], now, "error", f"{type(e).__name__}: {e}"[:200]))
        conn.commit()
        return "error", 0, 0, str(e)
    found = new = 0
    for r in results:
        link = (r.get("html_url") or "").strip()
        title = _WS_RE.sub(" ", r.get("title") or "").strip()
        if not link or not title:
            continue
        found += 1
        eo_no = r.get("executive_order_number")
        new += _insert_law(
            conn, source["id"], now, name=title,
            kind_name=f"Executive Order {eo_no}" if eo_no else "Executive Order",
            ministry="미국 대통령실", revision="행정명령",
            promulgated=r.get("signing_date") or r.get("publication_date"),
            effective=None, url=link, reason=(r.get("abstract") or "").strip() or None)
    conn.execute(
        "INSERT INTO fetch_log(source_id,run_at,status,http_status,items_found,items_new) "
        "VALUES(?,?,?,?,?,?)", (source["id"], now, "ok", http_status, found, new))
    conn.commit()
    return "ok", found, new, None


def fetch_law_reason(conn, law, force: bool = False) -> str | None:
    """법령 항목의 공식 '제개정이유·주요내용'을 온디맨드 조회해 law_events.reason에 캐시.

    - law.go.kr: 본문 API(lawService.do JSON)에서 제개정이유 섹션만 추출 — 조문 본문은
      저장하지 않는다(최소 저장 원칙). OC는 목록 조회와 동일하게 설정의 'lawgo' 키 사용.
    - federalregister.gov: 문서 단건 API의 abstract.
    실패 시에도 reason_fetched를 기록해 화면 진입 때마다 재시도하지 않는다(force로 강제)."""
    if law["reason"] and not force:
        return law["reason"]
    if law["reason_fetched"] and not law["reason"] and not force:
        return None  # 이전 조회 실패 캐시 — '다시 조회' 버튼으로만 재시도
    url, text = law["url"], None
    try:
        if "law.go.kr" in url:
            mst = (parse_qs(urlparse(url).query).get("lsiSeq") or [""])[0]
            if mst:
                node, _ = _lawgo_json(
                    "lawService.do", {"target": "law", "MST": mst, "type": "JSON"}, "법령")
                blocks = (node.get("제개정이유") or {}).get("제개정이유내용") or []
                lines = [str(ln).strip() for blk in blocks
                         for ln in (blk if isinstance(blk, list) else [blk]) if str(ln).strip()]
                text = "\n".join(lines) or None
        elif "federalregister.gov" in url:
            m = re.search(r"/documents/\d{4}/\d{2}/\d{2}/([^/]+)/", url)
            if m:
                raw, _ = _fetch_raw("https://www.federalregister.gov/api/v1/documents/"
                                    f"{m.group(1)}.json?fields[]=abstract")
                text = (json.loads(raw).get("abstract") or "").strip() or None
    except Exception as e:
        print(f"[laws] 제개정이유 조회 실패({law['name']}): {type(e).__name__}: {e}")
    conn.execute("UPDATE law_events SET reason=?, reason_fetched=? WHERE id=?",
                 (text[:_REASON_MAX] if text else law["reason"], db.utcnow(), law["id"]))
    conn.commit()
    return text or law["reason"]


def fetch_source(conn, source) -> tuple[str, int, int, str | None]:
    """단일 소스 수집. 반환: (status, found, new, error)"""
    kind = (source["kind"] if "kind" in source.keys() else None) or "rss"
    if kind == "fss_bodo":
        return fetch_fss_bodo(conn, source)
    if kind == "dart_bodo":
        return fetch_dart_bodo(conn, source)
    if kind == "fsc_board":
        return fetch_fsc_board(conn, source)
    if kind == "law_go":
        return fetch_law_go(conn, source)
    if kind == "fedreg":
        return fetch_fedreg(conn, source)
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
