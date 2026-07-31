# -*- coding: utf-8 -*-
"""웹 대시보드 (FastAPI, 로컬 전용).

개인정보 최소화 가드: 강사 후보 입력에서 이메일·전화번호 패턴을 거부한다.
"""
from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

import markdown as md

from . import charts, company, curriculum, db, experts_auto, export, jobs, keywords, llm, podcast, report, scheduler, shorts, thumbnail, wiki


@asynccontextmanager
async def _lifespan(app: FastAPI):
    scheduler.start()  # 매일 아침 9시 자동 수집
    yield


app = FastAPI(title="ClippingNews", lifespan=_lifespan)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _kst_filter(value):
    """UTC 저장 문자열('YYYY-MM-DD HH:MM:SS')을 KST로 변환해 표시. 날짜만 있으면 그대로."""
    if not value:
        return ""
    s = str(value)
    try:
        dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return s  # 'YYYY-MM-DD' 등 시각 없는 값은 변환 대상 아님
    return (dt + timedelta(hours=9)).strftime("%Y-%m-%d %H:%M:%S")


templates.env.filters["kst"] = _kst_filter

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?:\+82|0\d{1,2})[-.\s]?\d{3,4}[-.\s]?\d{4}")


def conn_dep():
    conn = db.get_conn()
    db.init_db(conn)
    return conn


def _week_starts(n: int = 8) -> list[str]:
    today = db.kst_today()
    monday = today - timedelta(days=today.weekday())
    return [(monday - timedelta(weeks=i)).isoformat() for i in range(n - 1, -1, -1)]


@app.api_route("/", methods=["GET", "POST"], response_class=HTMLResponse)
def index(request: Request, days: int = 7, msg: str = ""):
    conn = conn_dep()
    try:
        top = db.top_keywords(conn, days=days, limit=12)
        weeks = _week_starts(8)
        top4 = top[:4]
        matrix = db.keywords_weekly_matrix(conn, [r["id"] for r in top4], weeks=8)
        series = [
            {"label": r["term"],
             "points": [(w[5:], matrix.get(r["id"], {}).get(w, 0)) for w in weeks]}
            for r in top4
        ]
        stats = {
            "articles_7d": conn.execute(
                "SELECT COUNT(*) n FROM articles WHERE published_at>=datetime('now','-7 days')").fetchone()["n"],
            "articles_total": conn.execute("SELECT COUNT(*) n FROM articles").fetchone()["n"],
            "new_today": conn.execute(
                "SELECT COUNT(*) n FROM articles "
                "WHERE date(collected_at, '+9 hours') = date('now', '+9 hours')").fetchone()["n"],
            "sources_active": conn.execute("SELECT COUNT(*) n FROM sources WHERE active=1").fetchone()["n"],
            "sources_failing": conn.execute(
                """SELECT COUNT(*) n FROM sources s WHERE s.active=1 AND (
                   SELECT status FROM fetch_log WHERE source_id=s.id ORDER BY id DESC LIMIT 1
                   ) NOT IN ('ok')""").fetchone()["n"],
            "kw_active": conn.execute("SELECT COUNT(*) n FROM keywords WHERE status='active'").fetchone()["n"],
            "kw_candidate": conn.execute("SELECT COUNT(*) n FROM keywords WHERE status='candidate'").fetchone()["n"],
        }
        cand_rows = conn.execute(
            "SELECT * FROM keywords WHERE status='candidate' ORDER BY id DESC LIMIT 20").fetchall()
        candidates = [{"id": c["id"], "term": c["term"], "note": c["note"],
                       "examples": db.articles_for_candidate(conn, c["term"], limit=2)} for c in cand_rows]
        latest = conn.execute(
            """SELECT a.*, s.name source_name, s.tier FROM articles a
               JOIN sources s ON s.id=a.source_id ORDER BY a.published_at DESC LIMIT 20""").fetchall()
        official = conn.execute(
            """SELECT a.*, s.name source_name FROM articles a JOIN sources s ON s.id=a.source_id
               WHERE s.tier='T1' ORDER BY a.published_at DESC LIMIT 8""").fetchall()
        return templates.TemplateResponse(request, "index.html", {
            "days": days, "msg": msg, "stats": stats, "top": top, "candidates": candidates,
            "latest": latest, "official": official,
            "line_svg": charts.line_chart(series),
            "bar_svg": charts.hbar_chart([(r["term"], r["mentions"]) for r in top]),
        })
    finally:
        conn.close()


@app.post("/collect")
def collect_now():
    conn = conn_dep()
    try:
        results = collector_run(conn)
        ok = sum(1 for r in results if r["status"] == "ok")
        return RedirectResponse(f"/?msg={quote(f'수집 완료: {ok}/{len(results)}개 소스 정상')}", status_code=303)
    finally:
        conn.close()


def collector_run(conn):
    from . import collector
    results = collector.collect_all(conn)
    keywords.analyze(conn)
    keywords.discover_candidates(conn)
    if keywords.load_settings()["auto_triage"]:  # 후보 자동 분류(요청 지연 방지 위해 LLM 없이 빠르게)
        res = keywords.triage_candidates(conn, use_llm=False)
        if res["promoted"] or res["demoted"]:
            keywords.analyze(conn, reanalyze=True)
    return results


ACTIVE_PAGE = 50   # 활성 키워드 한 페이지
CAND_PAGE = 30     # 후보 키워드 한 페이지 (근거 링크 조회 비용이 커 페이지당 제한)


@app.get("/keywords", response_class=HTMLResponse)
def keywords_page(request: Request, msg: str = "", q: str = ""):
    q = q.strip()
    conn = conn_dep()
    try:
        rows = db.active_keywords_page(conn, limit=ACTIVE_PAGE, offset=0, q=q)
        candidates = db.candidates_page(conn, limit=CAND_PAGE, offset=0)
        return templates.TemplateResponse(request, "keywords.html", {
            "rows": rows, "candidates": candidates, "cat_options": db.category_options(),
            "active_total": db.active_keywords_count(conn, q=q), "cand_total": db.candidates_count(conn),
            "page": ACTIVE_PAGE, "cand_page": CAND_PAGE, "msg": msg, "q": q,
            "triage_job": jobs.status("kw-triage"),
            "auto_triage": keywords.load_settings()["auto_triage"],
            "llm_ready": bool(llm.load_config()["provider"])})
    finally:
        conn.close()


@app.post("/keywords/triage")
def keywords_triage():
    """후보 키워드 전체 자동 분류(LLM 포함) — 시간이 걸리므로 백그라운드 실행."""
    def work(conn):
        res = keywords.triage_candidates(conn, use_llm=True, progress=jobs.set_progress)
        if res["promoted"] or res["demoted"]:
            jobs.set_progress("변경된 키워드를 과거 기사에 재태깅 중…")
            keywords.analyze(conn, reanalyze=True)
        return (f"자동 분류 완료 — 검토 {res['reviewed']} · 승격 {res['promoted']} · "
                f"분류지정 {res['recategorized']} · 보관 {res['archived']} · "
                f"활성 강등 {res['demoted']} · 유지 {res['kept']}")

    if jobs.start("kw-triage", "후보 자동 분류", work):
        msg = "후보 자동 분류를 시작했습니다 — 완료되면 결과가 표시됩니다"
    else:
        msg = "이미 자동 분류가 진행 중입니다"
    return RedirectResponse(f"/keywords?msg={quote(msg)}", status_code=303)


@app.get("/keywords/triage/status")
def keywords_triage_status():
    return {"triage": jobs.status("kw-triage")}


@app.post("/keywords/auto-triage")
def keywords_auto_triage(on: str = Form("")):
    """수집 때마다 후보를 자동 분류할지 On/Off."""
    keywords.save_settings(auto_triage=bool(on))
    state = "켬" if on else "끔"
    return RedirectResponse(f"/keywords?msg={quote(f'수집 시 자동 분류: {state}')}", status_code=303)


@app.get("/keywords/more", response_class=HTMLResponse)
def keywords_more(request: Request, kind: str = "active", offset: int = 0, q: str = ""):
    """'더 보기' — 다음 페이지의 표 행(HTML 조각)만 반환해 JS가 이어붙인다."""
    conn = conn_dep()
    try:
        offset = max(0, offset)
        if kind == "candidate":
            rows = db.candidates_page(conn, limit=CAND_PAGE, offset=offset)
        else:
            kind = "active"
            rows = db.active_keywords_page(conn, limit=ACTIVE_PAGE, offset=offset, q=q.strip())
        return templates.TemplateResponse(request, "_kw_rows.html",
                                          {"kind": kind, "rows": rows, "cat_options": db.category_options()})
    finally:
        conn.close()


@app.get("/categories", response_class=HTMLResponse)
def categories_page(request: Request, days: int = 30):
    conn = conn_dep()
    try:
        groups = db.group_keywords_by_category(conn, days=days)
        return templates.TemplateResponse(request, "categories.html",
                                          {"groups": groups, "days": days})
    finally:
        conn.close()


@app.get("/graph", response_class=HTMLResponse)
def graph_page(request: Request, days: int = 30, nodes: int = 60, min_link: int = 2):
    conn = conn_dep()
    try:
        days = max(1, min(days, 365))
        nodes = max(5, min(nodes, 150))
        min_link = max(1, min(min_link, 20))
        data = db.keyword_graph(conn, days=days, limit_nodes=nodes, min_together=min_link)
        return templates.TemplateResponse(request, "graph.html", {
            "data": data, "days": days, "nodes": nodes, "min_link": min_link,
            "n_nodes": len(data["nodes"]), "n_edges": len(data["edges"])})
    finally:
        conn.close()


@app.get("/keyword/{kid}", response_class=HTMLResponse)
def keyword_detail(request: Request, kid: int, msg: str = ""):
    conn = conn_dep()
    try:
        kw = conn.execute("SELECT * FROM keywords WHERE id=?", (kid,)).fetchone()
        if not kw:
            return RedirectResponse("/keywords", status_code=303)
        raw = {r["d"]: r["n"] for r in db.keyword_daily_series(conn, kid, days=30)}
        pts = []
        for i in range(29, -1, -1):
            d = (db.kst_today() - timedelta(days=i)).isoformat()
            pts.append((d, raw.get(d, 0)))
        articles = db.articles_for_keyword(conn, kid, limit=50)
        related = db.related_keywords(conn, kid)
        experts = conn.execute(
            "SELECT * FROM experts WHERE keyword=? ORDER BY added_at DESC", (kw["term"],)).fetchall()
        note_path = wiki.KEYWORD_DIR / f"{wiki.safe_name(kw['term'])}.md"
        concept_html = ""
        if kw["concept_md"]:
            concept_html = md.markdown(kw["concept_md"], extensions=["tables"])
        quiz_html = ""
        if "quiz_md" in kw.keys() and kw["quiz_md"]:
            quiz_html = md.markdown(kw["quiz_md"], extensions=["tables"])
        llm_ready = bool(llm.load_config()["provider"])
        audio = podcast.audio_path(kid)
        thumb = thumbnail.thumb_path(kid)
        video = shorts.video_path(kid)
        pod_job = jobs.status(f"podcast:{kid}")
        thumb_job = jobs.status(f"thumbnail:{kid}")
        shorts_job = jobs.status(f"shorts:{kid}")
        return templates.TemplateResponse(request, "keyword_detail.html", {
            "kw": kw, "articles": articles, "related": related, "experts": experts,
            "spark_svg": charts.sparkline(pts), "msg": msg,
            "note_exists": note_path.exists(), "note_path": str(note_path),
            "pod_ready": podcast.tts_ready(),
            "pod_audio_ver": int(audio.stat().st_mtime) if audio.exists() else 0,
            "thumb_ready": thumbnail.ready(),
            "thumb_ver": int(thumb.stat().st_mtime) if thumb.exists() else 0,
            "shorts_ready": shorts.ready(),
            "shorts_aspect": shorts.load_config()["aspect"],
            "shorts_scenes": shorts.N_SCENES,
            "shorts_secs": shorts.N_SCENES * shorts.SCENE_SECONDS,
            "shorts_done_parts": shorts.done_parts(kid),
            "shorts_ver": int(video.stat().st_mtime) if video.exists() else 0,
            "shorts_brief": json.loads(kw["shorts_brief"]) if kw["shorts_brief"] else None,
            "pod_job": pod_job, "thumb_job": thumb_job, "shorts_job": shorts_job,
            "jobs_running": [k for k, j in
                             (("podcast", pod_job), ("thumbnail", thumb_job), ("shorts", shorts_job))
                             if j and j["status"] == "running"],
            "concept_html": concept_html, "quiz_html": quiz_html, "llm_ready": llm_ready,
            "cat_options": db.category_options(),
            "expert_search": experts_auto.sourcing_links(kw["term"]),
            "kbi_search_url": company.kbi_search_url(kw["term"]),
        })
    finally:
        conn.close()


@app.post("/keyword/{kid}/concept")
def make_concept(kid: int):
    conn = conn_dep()
    try:
        llm.generate_concept(conn, kid)
        wiki.write_keyword_note(conn, kid)  # 위키 노트에도 반영
        return RedirectResponse(f"/keyword/{kid}?msg={quote('AI 개념 정리 생성 완료 (위키 노트에도 반영됨)')}",
                                status_code=303)
    except llm.LLMError as e:
        return RedirectResponse(f"/keyword/{kid}?msg={quote('개념 정리 실패: ' + str(e))}", status_code=303)
    finally:
        conn.close()


@app.post("/keyword/{kid}/quiz")
def make_quiz(kid: int, n: int = Form(5)):
    conn = conn_dep()
    try:
        n = max(3, min(n, 10))
        llm.generate_quiz(conn, kid, n=n)
        wiki.write_keyword_note(conn, kid)  # 위키 노트 자동 저장·갱신
        return RedirectResponse(f"/keyword/{kid}?msg={quote(f'퀴즈 {n}문항 생성 완료')}#quiz", status_code=303)
    except llm.LLMError as e:
        return RedirectResponse(f"/keyword/{kid}?msg={quote('퀴즈 생성 실패: ' + str(e))}", status_code=303)
    finally:
        conn.close()


@app.post("/keyword/{kid}/podcast")
def make_podcast(kid: int):
    """개념 정리 → 대본 생성(LLM) → 오디오 합성(Gemini TTS). 수 분 걸리므로 백그라운드 실행."""
    def work(conn):
        podcast.generate_script(conn, kid)
        try:
            podcast.generate_audio(conn, kid)
            return "팟캐스트 생성 완료"
        except llm.LLMError as e:
            return f"대본은 생성됐으나 오디오 합성 실패: {e}"

    if jobs.start(f"podcast:{kid}", "팟캐스트 생성", work):
        msg = "팟캐스트 생성을 시작했습니다 — 완료되면 자동으로 표시됩니다"
    else:
        msg = "이미 팟캐스트 작업이 진행 중입니다"
    return RedirectResponse(f"/keyword/{kid}?msg={quote(msg)}#podcast", status_code=303)


@app.post("/keyword/{kid}/podcast/audio")
def make_podcast_audio(kid: int):
    """저장된 대본 재사용, 오디오만 재합성 (보이스·모델 변경 후 다시 듣기용). 백그라운드 실행."""
    def work(conn):
        podcast.generate_audio(conn, kid)
        return "오디오 재합성 완료"

    if jobs.start(f"podcast:{kid}", "오디오 재합성", work):
        msg = "오디오 재합성을 시작했습니다 — 완료되면 자동으로 표시됩니다"
    else:
        msg = "이미 팟캐스트 작업이 진행 중입니다"
    return RedirectResponse(f"/keyword/{kid}?msg={quote(msg)}#podcast", status_code=303)


@app.get("/keyword/{kid}/jobs")
def keyword_jobs(kid: int):
    """상세 화면 폴링용 작업 상태 JSON."""
    return {"podcast": jobs.status(f"podcast:{kid}"),
            "thumbnail": jobs.status(f"thumbnail:{kid}"),
            "shorts": jobs.status(f"shorts:{kid}")}


@app.get("/keyword/{kid}/podcast.wav")
def podcast_audio(kid: int, download: int = 0):
    p = podcast.audio_path(kid)
    if not p.exists():
        return RedirectResponse(f"/keyword/{kid}?msg={quote('오디오가 아직 없습니다')}", status_code=303)
    if download:
        conn = conn_dep()
        try:
            kw = conn.execute("SELECT term FROM keywords WHERE id=?", (kid,)).fetchone()
        finally:
            conn.close()
        name = f"{kw['term']}-팟캐스트.wav" if kw else f"podcast-{kid}.wav"
        return FileResponse(p, media_type="audio/wav", filename=name)
    return FileResponse(p, media_type="audio/wav")


@app.post("/keyword/{kid}/thumbnail")
def make_thumbnail(kid: int):
    """키워드·개념 정리 기반 썸네일 생성 (Gemini 이미지, 266×155). 백그라운드 실행."""
    def work(conn):
        thumbnail.generate(conn, kid)
        return "썸네일 생성 완료"

    if jobs.start(f"thumbnail:{kid}", "썸네일 생성", work):
        msg = "썸네일 생성을 시작했습니다 — 완료되면 자동으로 표시됩니다"
    else:
        msg = "이미 썸네일 작업이 진행 중입니다"
    return RedirectResponse(f"/keyword/{kid}?msg={quote(msg)}#thumbnail", status_code=303)


@app.get("/keyword/{kid}/thumbnail.png")
def thumbnail_image(kid: int, download: int = 0):
    p = thumbnail.thumb_path(kid)
    if not p.exists():
        return RedirectResponse(f"/keyword/{kid}?msg={quote('썸네일이 아직 없습니다')}", status_code=303)
    if download:
        conn = conn_dep()
        try:
            kw = conn.execute("SELECT term FROM keywords WHERE id=?", (kid,)).fetchone()
        finally:
            conn.close()
        name = f"{kw['term']}-썸네일.png" if kw else f"thumbnail-{kid}.png"
        return FileResponse(p, media_type="image/png", filename=name)
    return FileResponse(p, media_type="image/png")


@app.post("/keyword/{kid}/shorts")
def make_shorts(kid: int):
    """개념 정리 → 요약·장면 프롬프트 생성(LLM) → Veo로 장면별 영상 생성·합성. 백그라운드 실행."""
    def work(conn):
        shorts.build_brief(conn, kid)
        try:
            shorts.generate_video(conn, kid)
            return "쇼츠 생성 완료"
        except llm.LLMError as e:
            done = shorts.done_parts(kid)
            resume = (f" (완성된 장면 {done}개는 저장돼 있어 '영상만 재생성'을 누르면 이어서 진행됩니다)"
                      if done else "")
            return f"프롬프트는 생성됐으나 영상 생성 실패: {e}{resume}"

    if jobs.start(f"shorts:{kid}", "쇼츠 생성", work):
        msg = (f"쇼츠 생성을 시작했습니다 — 영상 {shorts.N_SCENES}편 생성 후 합성이라 "
               "수 분~10분 이상 걸릴 수 있습니다")
    else:
        msg = "이미 쇼츠 작업이 진행 중입니다"
    return RedirectResponse(f"/keyword/{kid}?msg={quote(msg)}#shorts", status_code=303)


@app.post("/keyword/{kid}/shorts/video")
def make_shorts_video(kid: int):
    """저장된 장면 프롬프트 재사용, 영상만 재생성. 백그라운드 실행."""
    def work(conn):
        shorts.generate_video(conn, kid)
        return "영상 재생성 완료"

    done = shorts.done_parts(kid)
    label = "영상 이어서 생성" if done else "영상 재생성"
    if jobs.start(f"shorts:{kid}", label, work):
        msg = (f"완성된 장면 {done}개를 재사용해 이어서 생성합니다" if done
               else "영상 재생성을 시작했습니다 — 완료되면 자동으로 표시됩니다")
    else:
        msg = "이미 쇼츠 작업이 진행 중입니다"
    return RedirectResponse(f"/keyword/{kid}?msg={quote(msg)}#shorts", status_code=303)


@app.get("/keyword/{kid}/shorts.mp4")
def shorts_video(kid: int, download: int = 0):
    p = shorts.video_path(kid)
    if not p.exists():
        return RedirectResponse(f"/keyword/{kid}?msg={quote('쇼츠 영상이 아직 없습니다')}", status_code=303)
    if download:
        conn = conn_dep()
        try:
            kw = conn.execute("SELECT term FROM keywords WHERE id=?", (kid,)).fetchone()
        finally:
            conn.close()
        name = f"{kw['term']}-쇼츠.mp4" if kw else f"shorts-{kid}.mp4"
        return FileResponse(p, media_type="video/mp4", filename=name)
    return FileResponse(p, media_type="video/mp4")


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, msg: str = ""):
    cfg = llm.load_config()
    api_keys = db.load_api_keys()
    return templates.TemplateResponse(request, "settings.html",
                                      {"cfg": cfg, "defaults": llm.DEFAULT_MODELS,
                                       "pod": podcast.load_config(), "pod_models": podcast.TTS_MODELS,
                                       "pod_voices": podcast.VOICES,
                                       "thumb": thumbnail.load_config(),
                                       "thumb_models": thumbnail.IMAGE_MODELS,
                                       "sh": shorts.load_config(), "sh_models": shorts.VIDEO_MODELS,
                                       "sh_aspects": shorts.ASPECTS,
                                       "sh_test_job": jobs.status("shorts_test"),
                                       "fss_set": bool((api_keys.get("fss") or "").strip()),
                                       "lawgo_set": bool((api_keys.get("lawgo") or "").strip()), "msg": msg})


@app.post("/settings/apikey")
def settings_apikey(fss: str = Form(""), lawgo: str = Form("")):
    saved = []
    if fss.strip():
        db.save_api_key("fss", fss.strip())
        saved.append("금감원")
    if lawgo.strip():
        db.save_api_key("lawgo", lawgo.strip())
        saved.append("법령정보 OC")
    if saved:
        return RedirectResponse(f"/settings?msg={quote('인증키 저장 완료: ' + ', '.join(saved))}", status_code=303)
    return RedirectResponse(f"/settings?msg={quote('입력된 인증키가 없습니다')}", status_code=303)


@app.post("/settings/apikey/test")
def settings_apikey_test():
    conn = conn_dep()
    try:
        row = conn.execute("SELECT * FROM sources WHERE kind='fss_bodo' AND active=1 LIMIT 1").fetchone()
        if not row:
            return RedirectResponse(f"/settings?msg={quote('FSS 소스가 없습니다(sources.yaml 확인)')}", status_code=303)
        from . import collector
        status, found, new, err = collector.fetch_fss_bodo(conn, row)
        keywords.analyze(conn)
        if status == "ok":
            return RedirectResponse(
                f"/settings?msg={quote(f'금감원 API 연결 성공 — 최근 30일 {found}건 수신, 신규 {new}건')}", status_code=303)
        return RedirectResponse(f"/settings?msg={quote('금감원 API 실패: ' + (err or status))}", status_code=303)
    finally:
        conn.close()


@app.post("/settings/save")
def settings_save(provider: str = Form(""), model: str = Form(""),
                  api_key: str = Form(""), base_url: str = Form("")):
    if provider and provider not in ("anthropic", "openai", "gemini", "ollama"):
        return RedirectResponse(f"/settings?msg={quote('지원하지 않는 프로바이더입니다')}", status_code=303)
    existing = llm.load_config()
    # 키 입력란이 비어 있으면 기존 키 유지(마스킹 표시 대응)
    key = api_key.strip() or existing["api_key"]
    llm.save_config(provider, model.strip(), key, base_url.strip())
    return RedirectResponse(f"/settings?msg={quote('저장 완료')}", status_code=303)


@app.post("/settings/test")
def settings_test():
    try:
        out = llm.test_connection()
        return RedirectResponse(f"/settings?msg={quote('연결 성공 — 응답: ' + out)}", status_code=303)
    except llm.LLMError as e:
        return RedirectResponse(f"/settings?msg={quote('연결 실패: ' + str(e))}", status_code=303)


@app.post("/settings/podcast")
def settings_podcast(api_key: str = Form(""), model: str = Form(""),
                     voice_host: str = Form("Kore"), voice_guest: str = Form("Puck")):
    existing = podcast.load_config()
    # 키 입력란이 비어 있으면 기존 키 유지(마스킹 표시 대응)
    key = api_key.strip() or existing["api_key"]
    podcast.save_config(key, model.strip() or podcast.TTS_MODELS[0], voice_host, voice_guest)
    return RedirectResponse(f"/settings?msg={quote('팟캐스트 설정 저장 완료')}", status_code=303)


@app.post("/settings/podcast/test")
def settings_podcast_test():
    try:
        out = podcast.test_tts()
        return RedirectResponse(f"/settings?msg={quote('TTS 연결 성공 — ' + out)}", status_code=303)
    except llm.LLMError as e:
        return RedirectResponse(f"/settings?msg={quote('TTS 연결 실패: ' + str(e))}", status_code=303)


@app.post("/settings/thumbnail")
def settings_thumbnail(api_key: str = Form(""), model: str = Form(""), style: str = Form("")):
    existing = thumbnail.load_config()
    # 키 입력란이 비어 있으면 기존 키 유지(마스킹 표시 대응)
    key = api_key.strip() or existing["api_key"]
    thumbnail.save_config(key, model.strip() or thumbnail.IMAGE_MODELS[0],
                          style.strip() or thumbnail.DEFAULT_STYLE)
    return RedirectResponse(f"/settings?msg={quote('썸네일 설정 저장 완료')}", status_code=303)


@app.post("/settings/thumbnail/test")
def settings_thumbnail_test():
    try:
        out = thumbnail.test_gen()
        return RedirectResponse(f"/settings?msg={quote('이미지 생성 성공 — ' + out)}", status_code=303)
    except llm.LLMError as e:
        return RedirectResponse(f"/settings?msg={quote('이미지 생성 실패: ' + str(e))}", status_code=303)


@app.post("/settings/shorts")
def settings_shorts(api_key: str = Form(""), model: str = Form(""), style: str = Form(""),
                    aspect: str = Form("16:9"), narration: str = Form(""),
                    voice: str = Form("Charon")):
    existing = shorts.load_config()
    # 키 입력란이 비어 있으면 기존 키 유지(마스킹 표시 대응)
    key = api_key.strip() or existing["api_key"]
    shorts.save_config(key, model.strip() or shorts.VIDEO_MODELS[0],
                       style.strip() or shorts.DEFAULT_STYLE,
                       aspect=aspect, narration=bool(narration), voice=voice)
    return RedirectResponse(f"/settings?msg={quote('쇼츠 설정 저장 완료')}#shorts-cfg", status_code=303)


@app.post("/settings/shorts/test")
def settings_shorts_test():
    """Veo는 무료 핑이 없어 실제 8초 영상 1개를 생성해 검증 — 수 분 걸리므로 백그라운드 실행."""
    if jobs.start("shorts_test", "쇼츠 영상 생성 테스트", lambda conn: shorts.test_gen()):
        msg = "테스트 영상 생성을 시작했습니다 — 완료되면 아래 상태가 갱신됩니다(1~3분 소요)"
    else:
        msg = "이미 테스트가 진행 중입니다"
    return RedirectResponse(f"/settings?msg={quote(msg)}#shorts-cfg", status_code=303)


@app.get("/settings/shorts/test/status")
def settings_shorts_test_status():
    """설정 화면 폴링용 쇼츠 테스트 작업 상태 JSON."""
    return {"shorts_test": jobs.status("shorts_test")}


@app.get("/laws", response_class=HTMLResponse)
def laws_page(request: Request, msg: str = ""):
    """법령 레이더: 시행 예정(교안 수정 대비)·최근 제·개정 법령 + 영향 키워드 매칭."""
    conn = conn_dep()
    try:
        upcoming = conn.execute(
            """SELECT l.*, s.category AS area FROM law_events l JOIN sources s ON s.id=l.source_id
               WHERE l.effective >= date('now', '+9 hours')
               ORDER BY l.effective ASC, l.promulgated DESC LIMIT 150""").fetchall()
        recent = conn.execute(
            """SELECT l.*, s.category AS area FROM law_events l JOIN sources s ON s.id=l.source_id
               WHERE l.promulgated IS NOT NULL AND l.promulgated <= date('now', '+9 hours')
               ORDER BY l.promulgated DESC LIMIT 150""").fetchall()
        matcher = keywords.Matcher(keywords.load_dictionary())
        active_kw = {r["term"]: r["id"] for r in conn.execute(
            "SELECT id, term FROM keywords WHERE status='active'").fetchall()}
        # 법령별 '자사 연수 영향 점검' 저장 키워드(AI 추출·수동) 일괄 로드
        stored_kw: dict[int, list[dict]] = {}
        for r in conn.execute(
                "SELECT law_id, term, source FROM law_impact_keywords "
                "ORDER BY (source!='manual'), at DESC").fetchall():
            stored_kw.setdefault(r["law_id"], []).append({"term": r["term"], "source": r["source"]})
        today = db.kst_today()

        def enrich(rows):
            out = []
            for r in rows:
                d = dict(r)
                # 관련 키워드 = 법령명 자동매칭(→키워드 상세) + 저장 영향 키워드(→KBI 검색), 중복 제거
                kw = [{"term": t, "url": f"/keyword/{active_kw[t]}", "source": "match"}
                      for t in matcher.match(r["name"]) if t in active_kw]
                seen = {k["term"].lower() for k in kw}
                for s in stored_kw.get(r["id"], []):
                    if s["term"].lower() in seen:
                        continue
                    seen.add(s["term"].lower())
                    kw.append({"term": s["term"], "url": company.kbi_search_url(s["term"]),
                               "source": s["source"]})
                d["kw"] = kw[:6]
                d["dday"] = None
                if r["effective"]:
                    try:
                        d["dday"] = (date.fromisoformat(r["effective"]) - today).days
                    except ValueError:
                        pass
                out.append(d)
            return out

        return templates.TemplateResponse(request, "laws.html", {
            "msg": msg, "upcoming": enrich(upcoming), "recent": enrich(recent),
            "lawgo_set": bool((db.load_api_keys().get("lawgo") or "").strip()),
        })
    finally:
        conn.close()


@app.get("/laws/{lid}", response_class=HTMLResponse)
def law_detail(request: Request, lid: int, msg: str = ""):
    """법령 상세: 공식 제개정이유(온디맨드 캐시) + LLM 교안 영향 분석."""
    conn = conn_dep()
    try:
        law = conn.execute(
            """SELECT l.*, s.category AS area FROM law_events l
               JOIN sources s ON s.id=l.source_id WHERE l.id=?""", (lid,)).fetchone()
        if not law:
            return RedirectResponse("/laws", status_code=303)
        from . import collector
        reason = law["reason"]
        if not reason and not law["reason_fetched"]:
            reason = collector.fetch_law_reason(conn, law)
        matcher = keywords.Matcher(keywords.load_dictionary())
        active_kw = {r["term"]: r["id"] for r in conn.execute(
            "SELECT id, term FROM keywords WHERE status='active'").fetchall()}
        kw = [{"id": active_kw[t], "term": t, "kbi": company.kbi_search_url(t)}
              for t in matcher.match(law["name"]) if t in active_kw]
        # '자사 연수 영향 점검' 키워드 = 법령명 자동매칭 + 저장분(AI 추출·수동), 중복 제거
        impact_kw = [{"term": k["term"], "kbi": company.kbi_search_url(k["term"]),
                      "removable": False, "source": "match"} for k in kw]
        seen = {k["term"].lower() for k in impact_kw}
        for s in db.law_impact_keywords(conn, lid):
            if s["term"].lower() in seen:
                continue
            seen.add(s["term"].lower())
            impact_kw.append({"term": s["term"], "kbi": company.kbi_search_url(s["term"]),
                              "removable": True, "source": s["source"]})
        dday = None
        if law["effective"]:
            try:
                dday = (date.fromisoformat(law["effective"]) - db.kst_today()).days
            except ValueError:
                pass
        # 제·개정문(개정이유·신구 대비 포함) 공식 팝업 — law.go.kr 항목만
        m = re.search(r"lsiSeq=(\d+)", law["url"])
        cmp_url = (f"https://www.law.go.kr/lsRvsDocListP.do?lsiSeq={m.group(1)}"
                   if m and "law.go.kr" in law["url"] else None)
        impact_html = md.markdown(law["impact_md"], extensions=["tables"]) if law["impact_md"] else None
        return templates.TemplateResponse(request, "law_detail.html", {
            "msg": msg, "law": law, "reason": reason, "kw": kw, "dday": dday,
            "cmp_url": cmp_url, "impact_html": impact_html, "impact_kw": impact_kw,
            "llm_ready": bool(llm.load_config()["provider"]),
        })
    finally:
        conn.close()


@app.post("/laws/{lid}/reason")
def law_reason_refetch(lid: int):
    conn = conn_dep()
    try:
        law = conn.execute("SELECT * FROM law_events WHERE id=?", (lid,)).fetchone()
        if not law:
            return RedirectResponse("/laws", status_code=303)
        from . import collector
        out = collector.fetch_law_reason(conn, law, force=True)
        msg = "제개정이유 갱신 완료" if out else "제개정이유를 가져오지 못했습니다 — 원문 링크에서 직접 확인하세요"
        return RedirectResponse(f"/laws/{lid}?msg={quote(msg)}", status_code=303)
    finally:
        conn.close()


@app.post("/laws/{lid}/impact")
def law_impact(lid: int):
    conn = conn_dep()
    try:
        law = conn.execute("SELECT * FROM law_events WHERE id=?", (lid,)).fetchone()
        if not law:
            return RedirectResponse("/laws", status_code=303)
        if not (law["reason"] or "").strip():
            from . import collector
            collector.fetch_law_reason(conn, law, force=True)
        try:
            llm.generate_law_impact(conn, lid)  # 분석 + 연수 영향 점검 키워드 자동 추출
            return RedirectResponse(f"/laws/{lid}?msg={quote('교안 영향 분석 생성 완료')}#impact",
                                    status_code=303)
        except llm.LLMError as e:
            return RedirectResponse(f"/laws/{lid}?msg={quote('분석 실패: ' + str(e))}", status_code=303)
    finally:
        conn.close()


@app.post("/laws/{lid}/impact-keywords/suggest")
def law_suggest_impact_keywords(lid: int):
    """영향 분석 결과를 근거로 '자사 연수 영향 점검' 키워드만 다시 추출·등록(분석은 재실행 안 함)."""
    conn = conn_dep()
    try:
        before = len(db.law_impact_keywords(conn, lid))
        try:
            after = len(llm.suggest_impact_keywords(conn, lid))
            new_n = after - before
            msg = f"연수 영향 키워드 {new_n}건 추가" if new_n > 0 else "새로 추출된 키워드가 없습니다"
        except llm.LLMError as e:
            msg = "추출 실패: " + str(e)
        return RedirectResponse(f"/laws/{lid}?msg={quote(msg)}#impact-check", status_code=303)
    finally:
        conn.close()


@app.post("/laws/{lid}/impact-keywords/add")
def law_add_impact_keyword(lid: int, term: str = Form("")):
    """자사 연수 영향 점검 키워드 수동 추가(복수 등록)."""
    conn = conn_dep()
    try:
        added = db.add_law_impact_keyword(conn, lid, term, source="manual")
        msg = f"'{term.strip()}' 추가" if added else "추가할 키워드를 입력하세요(또는 이미 있음)"
        return RedirectResponse(f"/laws/{lid}?msg={quote(msg)}#impact-check", status_code=303)
    finally:
        conn.close()


@app.post("/laws/{lid}/impact-keywords/remove")
def law_remove_impact_keyword(lid: int, term: str = Form("")):
    conn = conn_dep()
    try:
        db.remove_law_impact_keyword(conn, lid, term)
        return RedirectResponse(f"/laws/{lid}?msg={quote(f'{term.strip()} 삭제')}#impact-check",
                                status_code=303)
    finally:
        conn.close()


@app.get("/keyword/{kid}/outline/download")
def outline_download(kid: int, fmt: str = "docx", hours: int = 4):
    """목차 초안을 생성(옵시디언 md 저장 포함)하고 DOCX/HWPX로 즉시 다운로드."""
    conn = conn_dep()
    try:
        p = curriculum.generate_outline(conn, kid, hours=hours)
        if not p:
            return RedirectResponse(f"/keyword/{kid}?msg={quote('목차 초안 생성 실패')}", status_code=303)
        md_text = Path(p).read_text(encoding="utf-8")
        stem = Path(p).stem
        if fmt == "hwpx":
            data, media = export.to_hwpx(md_text, title=stem), "application/hwp+zip"
        else:
            fmt = "docx"
            data = export.to_docx(md_text)
            media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        headers = {"Content-Disposition":
                   f"attachment; filename=\"outline.{fmt}\"; filename*=UTF-8''{quote(stem)}.{fmt}"}
        return Response(content=data, media_type=media, headers=headers)
    finally:
        conn.close()


def _back(next_url: str, msg: str) -> RedirectResponse:
    """승인·무시 후 원래 화면으로 복귀 (리포트 등에서 호출 시). 내부 경로만 허용."""
    dest = next_url if next_url.startswith("/") and not next_url.startswith("//") else "/keywords"
    sep = "&" if "?" in dest else "?"
    return RedirectResponse(f"{dest}{sep}msg={quote(msg)}", status_code=303)


@app.post("/keyword/{kid}/approve")
def approve_keyword(kid: int, category: str = Form("사용자정의"),
                    next_url: str = Form("/keywords", alias="next")):
    conn = conn_dep()
    try:
        term = keywords.approve_candidate(conn, kid, category=category)
        if term:
            keywords.analyze(conn, reanalyze=True)  # 새 용어 반영 전체 재분석
        return _back(next_url, f"승인·재분석 완료: {term}")
    finally:
        conn.close()


@app.post("/keyword/{kid}/archive")
def archive_keyword(kid: int, next_url: str = Form("/keywords", alias="next")):
    conn = conn_dep()
    try:
        conn.execute("UPDATE keywords SET status='archived' WHERE id=?", (kid,))
        conn.commit()
        return _back(next_url, "보관 처리됨")
    finally:
        conn.close()


@app.post("/keyword/{kid}/exclude")
def exclude_keyword(kid: int):
    conn = conn_dep()
    try:
        term = keywords.exclude_keyword(conn, kid)
        if not term:
            return RedirectResponse("/keywords?msg=제외할 활성 키워드가 없습니다", status_code=303)
        return RedirectResponse(
            f"/keywords?msg={quote(f'제외 완료: {term} — 후보로 되돌렸고 사전 매칭에서 제외됨')}", status_code=303)
    finally:
        conn.close()


@app.post("/keyword/{kid}/recategorize")
def recategorize_keyword(kid: int, category: str = Form(...)):
    conn = conn_dep()
    try:
        term = keywords.set_category(conn, kid, category.strip() or "사용자정의")
        if not term:
            return RedirectResponse("/keywords?msg=분류를 변경할 키워드가 없습니다", status_code=303)
        return RedirectResponse(
            f"/keyword/{kid}?msg={quote(f'분류 변경: {term} → {category}')}", status_code=303)
    finally:
        conn.close()


@app.get("/articles", response_class=HTMLResponse)
def articles_page(request: Request, q: str = "", days: int = 7, source: int = 0):
    conn = conn_dep()
    try:
        sql = """SELECT a.*, s.name source_name, s.tier FROM articles a
                 JOIN sources s ON s.id=a.source_id
                 WHERE a.published_at>=datetime('now', ?)"""
        params: list = [f"-{days} days"]
        if q:
            sql += " AND a.title LIKE ?"
            params.append(f"%{q}%")
        if source:
            sql += " AND a.source_id=?"
            params.append(source)
        sql += " ORDER BY a.published_at DESC LIMIT 300"
        rows = conn.execute(sql, params).fetchall()
        sources = conn.execute("SELECT id,name FROM sources WHERE active=1 ORDER BY name").fetchall()
        return templates.TemplateResponse(request, "articles.html", {
            "rows": rows, "q": q, "days": days, "source": source, "sources": sources})
    finally:
        conn.close()


@app.get("/experts", response_class=HTMLResponse)
def experts_page(request: Request, msg: str = "", q: str = ""):
    conn = conn_dep()
    try:
        rows = conn.execute("SELECT * FROM experts ORDER BY added_at DESC").fetchall()
        kws = conn.execute("SELECT term FROM keywords WHERE status='active' ORDER BY term").fetchall()
        candidates = conn.execute(
            """SELECT c.*, a.url AS article_url, a.title AS article_title
               FROM expert_candidates c LEFT JOIN articles a ON a.id=c.article_id
               WHERE c.status='new' ORDER BY c.id DESC LIMIT 100""").fetchall()
        return templates.TemplateResponse(request, "experts.html",
                                          {"rows": rows, "kws": kws, "candidates": candidates,
                                           "quote": quote, "msg": msg, "q": q,
                                           "expert_search": experts_auto.sourcing_links(q)})
    finally:
        conn.close()


@app.post("/experts/candidate/{cid}/promote")
def candidate_promote(cid: int, display: str = Form(...), profile_url: str = Form(...),
                      note: str = Form("")):
    if EMAIL_RE.search(display + " " + note) or PHONE_RE.search(display + " " + note):
        return RedirectResponse(
            f"/experts?msg={quote('저장 거부: 연락처는 시스템에 저장할 수 없습니다.')}", status_code=303)
    if not profile_url.startswith(("http://", "https://")):
        return RedirectResponse(f"/experts?msg={quote('프로필 URL 형식이 아닙니다')}", status_code=303)
    conn = conn_dep()
    try:
        c = conn.execute("SELECT * FROM expert_candidates WHERE id=?", (cid,)).fetchone()
        if not c:
            return RedirectResponse("/experts", status_code=303)
        art = conn.execute("SELECT url FROM articles WHERE id=?", (c["article_id"],)).fetchone()
        conn.execute(
            "INSERT INTO experts(display,profile_url,keyword,source_url,added_at,note) VALUES(?,?,?,?,?,?)",
            (display.strip(), profile_url.strip(), c["keyword"],
             art["url"] if art else None, db.utcnow(), note.strip() or None))
        conn.execute("UPDATE expert_candidates SET status='promoted' WHERE id=?", (cid,))
        conn.commit()
        return RedirectResponse(f"/experts?msg={quote('보드에 등록 완료: ' + display)}", status_code=303)
    finally:
        conn.close()


@app.post("/experts/candidate/{cid}/dismiss")
def candidate_dismiss(cid: int):
    conn = conn_dep()
    try:
        conn.execute("UPDATE expert_candidates SET status='dismissed' WHERE id=?", (cid,))
        conn.commit()
        return RedirectResponse("/experts?msg=후보 무시 처리됨", status_code=303)
    finally:
        conn.close()


@app.post("/experts/add")
def experts_add(display: str = Form(...), profile_url: str = Form(...),
                keyword: str = Form(""), source_url: str = Form(""), note: str = Form("")):
    combined = " ".join([display, note])
    if EMAIL_RE.search(combined) or PHONE_RE.search(combined):
        return RedirectResponse(
            f"/experts?msg={quote('저장 거부: 이메일·전화번호 등 연락처는 시스템에 저장할 수 없습니다. 프로필 링크만 저장하세요.')}",
            status_code=303)
    if not profile_url.startswith(("http://", "https://")):
        return RedirectResponse(f"/experts?msg={quote('프로필 URL 형식이 아닙니다')}", status_code=303)
    conn = conn_dep()
    try:
        conn.execute(
            "INSERT INTO experts(display,profile_url,keyword,source_url,added_at,note) VALUES(?,?,?,?,?,?)",
            (display.strip(), profile_url.strip(), keyword.strip() or None,
             source_url.strip() or None, db.utcnow(), note.strip() or None))
        conn.commit()
        return RedirectResponse(f"/experts?msg={quote('등록 완료 (연락처는 섭외 시 원본 페이지에서 확인)')}", status_code=303)
    finally:
        conn.close()


@app.post("/experts/{eid}/delete")
def experts_delete(eid: int):
    conn = conn_dep()
    try:
        conn.execute("DELETE FROM experts WHERE id=?", (eid,))
        conn.commit()
        return RedirectResponse("/experts?msg=삭제됨", status_code=303)
    finally:
        conn.close()


@app.get("/sources", response_class=HTMLResponse)
def sources_page(request: Request, msg: str = ""):
    conn = conn_dep()
    try:
        rows = db.source_status(conn)
        history = conn.execute(
            """SELECT h.*, s.name FROM source_history h JOIN sources s ON s.id=h.source_id
               ORDER BY h.id DESC LIMIT 30""").fetchall()
        return templates.TemplateResponse(request, "sources.html",
                                          {"rows": rows, "history": history, "msg": msg})
    finally:
        conn.close()


@app.post("/sources/add")
def sources_add(name: str = Form(...), url: str = Form(...), tier: str = Form("T2"),
                category: str = Form(""), lang: str = Form("ko"),
                homepage: str = Form(""), note: str = Form("")):
    name, url = name.strip(), url.strip()
    if not url.startswith(("http://", "https://")):
        return RedirectResponse(f"/sources?msg={quote('피드 URL 형식이 아닙니다')}", status_code=303)
    srcs = db.load_sources_yaml()
    if any(s["name"] == name for s in srcs):
        return RedirectResponse(f"/sources?msg={quote('이미 같은 이름의 소스가 있습니다: ' + name)}", status_code=303)
    if any(s["url"] == url for s in srcs):
        return RedirectResponse(f"/sources?msg={quote('이미 등록된 피드 URL입니다')}", status_code=303)
    # 피드 유효성 실측 (RSS/Atom 파싱 확인)
    import feedparser
    import urllib.request
    from .collector import UA
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read(3_000_000)
        feed = feedparser.parse(raw)
        if feed.bozo and not feed.entries:
            raise ValueError("RSS/Atom 형식이 아님")
    except Exception as e:
        return RedirectResponse(
            f"/sources?msg={quote(f'피드 검증 실패({type(e).__name__}): 유효한 RSS/Atom URL인지 확인하세요')}",
            status_code=303)
    entry = {"name": name, "url": url}
    if homepage.strip():
        entry["homepage"] = homepage.strip()
    entry.update({"category": category.strip() or "미분류", "tier": tier, "lang": lang})
    if note.strip():
        entry["note"] = note.strip()
    srcs.append(entry)
    db.save_sources_yaml(srcs)
    conn = conn_dep()
    try:
        db.sync_sources(conn)  # DB 등록 + 'added' 이력
        row = conn.execute("SELECT * FROM sources WHERE name=?", (name,)).fetchone()
        from . import collector
        status, found, new, _err = collector.fetch_source(conn, row)  # 즉시 1회 수집
        keywords.analyze(conn)
        return RedirectResponse(
            f"/sources?msg={quote(f'소스 추가 완료: {name} — 첫 수집 {status}, 신규 {new}건')}", status_code=303)
    finally:
        conn.close()


@app.post("/sources/{sid}/delete")
def sources_delete(sid: int):
    conn = conn_dep()
    try:
        row = conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
        if not row:
            return RedirectResponse("/sources", status_code=303)
        db.save_sources_yaml([s for s in db.load_sources_yaml() if s["name"] != row["name"]])
        n_articles = conn.execute(
            "SELECT COUNT(*) n FROM articles WHERE source_id=?", (sid,)).fetchone()["n"]
        if n_articles == 0:
            # 수집 이력이 없으면 완전 삭제
            conn.execute("DELETE FROM fetch_log WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM source_history WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))
            conn.commit()
            msg = f"소스 삭제 완료: {row['name']}"
        else:
            db.sync_sources(conn)  # yaml에서 빠졌으므로 비활성화 + 이력 기록
            msg = f"소스 비활성화: {row['name']} (기사 {n_articles}건 이력 보존)"
        return RedirectResponse(f"/sources?msg={quote(msg)}", status_code=303)
    finally:
        conn.close()


@app.get("/report", response_class=HTMLResponse)
def report_page(request: Request, days: int = 7, msg: str = ""):
    conn = conn_dep()
    try:
        data = report.build_report_data(conn, days=days)
        active_sources = [s for s in data["per_source"] if s["n"] > 0]
        rest = active_sources[12:]
        shown = active_sources[:12]
        # 소스 티어별 카테고리컬 색상 + 범례 (표시된 소스에 실제 등장한 티어만)
        tier_desc = {"T1": "공식·규제기관", "T2": "주요 언론", "T3": "전문 매체", "T4": "일반·기타"}
        tier_legend = [
            {"tier": t, "desc": tier_desc.get(t, ""),
             "swatch": charts.TIER_CLS[t].replace("f", "bg")}
            for t in sorted({s["tier"] for s in shown if s["tier"] in charts.TIER_CLS})]
        return templates.TemplateResponse(request, "report.html", {
            "d": data, "days": days, "today": db.kst_today().isoformat(), "msg": msg,
            "cat_options": db.category_options(),
            "max_top": max((x["mentions"] for x in data["top"]), default=1) or 1,
            "rest_sources": {"n": len(rest), "total": sum(s["n"] for s in rest)},
            "tier_legend": tier_legend,
            "daily_svg": charts.sparkline(data["daily"], width=860, height=170),
            "heat_svg": charts.heatmap(
                [{**r, "url": f"/keyword/{r['kid']}"} for r in data["heat_rows"]],
                data["dates"]),
            "cat_svg": charts.donut_chart(
                [{"label": g["name"], "value": g["value"], "slot": g["slot"]}
                 for g in data["cat_groups"]],
                center_label="언급 건"),
            "src_svg": charts.hbar_chart(
                [(f"{s['name']} · {s['tier']}", s["n"]) for s in shown],
                color_cls=[charts.TIER_CLS.get(s["tier"], "s1f") for s in shown]),
            "spark": {x["term"]: charts.mini_spark(x["spark"]) for x in data["rising"]},
        })
    finally:
        conn.close()


@app.post("/report/save")
def report_save(days: int = Form(7), silent: int = 0):
    conn = conn_dep()
    try:
        p = report.write_report_md(conn, days=days)
        if silent:  # 인쇄 버튼의 백그라운드 자동 저장 (fetch) — 리다이렉트 없이 204
            return Response(status_code=204)
        return RedirectResponse(f"/report?days={days}&msg={quote('마크다운 저장: ' + p)}", status_code=303)
    finally:
        conn.close()
