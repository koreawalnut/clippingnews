# -*- coding: utf-8 -*-
"""내장 스케줄러: 서버가 떠 있는 동안 매일 아침 9시에 수집 파이프라인을 자동 실행.

serve 시작 시 데몬 스레드 하나가 다음 09:00까지 대기했다가
collect→analyze→discover→wiki(= python -m app run)를 순서대로 실행한다.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

from . import collector, db, keywords, wiki

RUN_AT_HOUR = 9  # 매일 실행 시각 (0~23시)
last_run: str | None = None  # 마지막 자동 실행 시각 (대시보드 표시용)
_started = False
_lock = threading.Lock()


def _next_run(now: datetime | None = None) -> datetime:
    now = now or datetime.now()
    target = now.replace(hour=RUN_AT_HOUR, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def run_pipeline() -> None:
    """collect→analyze→discover→wiki 일괄 실행 (python -m app run 과 동일)."""
    global last_run
    conn = db.get_conn()
    try:
        db.init_db(conn)
        collector.collect_all(conn)
        keywords.analyze(conn)
        keywords.discover_candidates(conn)
        if keywords.load_settings()["auto_triage"]:  # 후보 자동 분류(LLM 포함)
            res = keywords.triage_candidates(conn, use_llm=True)
            if res["promoted"]:
                keywords.analyze(conn, reanalyze=True)  # 자동 승격분을 과거 기사에 소급 태깅
        wiki.write_all_notes(conn)
        last_run = datetime.now().strftime("%Y-%m-%d %H:%M")
    finally:
        conn.close()


def _loop() -> None:
    while True:
        target = _next_run()
        print(f"[scheduler] 다음 자동 수집: {target:%Y-%m-%d %H:%M}")
        # 시스템 절전/시각 변경에 대비해 1분 단위로 남은 시간을 재계산
        while (remain := (target - datetime.now()).total_seconds()) > 0:
            time.sleep(min(remain, 60))
        try:
            print("[scheduler] 자동 수집 시작")
            run_pipeline()
            print("[scheduler] 자동 수집 완료")
        except Exception as e:  # 실패해도 스레드는 유지하고 다음 날 재시도
            print(f"[scheduler] 자동 수집 실패: {e}")


def start() -> None:
    """스케줄러 스레드 시작 (중복 호출해도 한 번만 뜬다)."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, daemon=True, name="clippingnews-scheduler").start()
