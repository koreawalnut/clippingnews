# -*- coding: utf-8 -*-
"""백그라운드 작업 실행기 — 팟캐스트 합성처럼 수 분 걸리는 작업의 프록시(nginx) 타임아웃 회피.

요청 핸들러는 작업만 등록하고 즉시 응답하며, 실제 실행은 데몬 스레드에서 한다.
상태는 프로세스 메모리에 보관한다(로컬 단일 프로세스 전용 — 재시작 시 초기화).
같은 키의 작업이 진행 중이면 중복 시작을 거부한다.
"""
from __future__ import annotations

import threading

from . import db

_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}


def status(key: str) -> dict | None:
    """작업 상태 사본: {status: running|done|error, label, message, started, finished}"""
    with _LOCK:
        j = _JOBS.get(key)
        return dict(j) if j else None


def start(key: str, label: str, fn) -> bool:
    """fn(conn)을 백그라운드 스레드로 실행. 이미 진행 중이면 False.
    fn이 반환한 문자열은 완료 메시지로, 예외 메시지는 오류 메시지로 보관된다."""
    with _LOCK:
        j = _JOBS.get(key)
        if j and j["status"] == "running":
            return False
        _JOBS[key] = {"status": "running", "label": label, "message": "",
                      "started": db.utcnow(), "finished": ""}

    def run():
        conn = db.get_conn()  # sqlite 연결은 스레드 안에서 생성해야 한다
        try:
            db.init_db(conn)
            msg = fn(conn)
            with _LOCK:
                _JOBS[key].update(status="done", message=msg or "완료", finished=db.utcnow())
        except Exception as e:
            with _LOCK:
                _JOBS[key].update(status="error", message=str(e), finished=db.utcnow())
        finally:
            conn.close()

    threading.Thread(target=run, daemon=True, name=f"job-{key}").start()
    return True
