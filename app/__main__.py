# -*- coding: utf-8 -*-
"""CLI 진입점.

사용법:
  python -m app collect            # RSS 수집 (소스 동기화 포함)
  python -m app analyze            # 미분석 기사 키워드 태깅
  python -m app analyze --all      # 사전 개정 후 전체 재분석
  python -m app discover           # 후보 키워드 발견
  python -m app wiki               # 위키 노트 일괄 생성/갱신
  python -m app outline --term 스테이블코인 --hours 4
  python -m app report --days 7
  python -m app serve --port 8800 [--reload] [--restart]
                                   # 서버 가동 중 매일 09:00 자동 수집(run) 실행
  python -m app run                # collect→analyze→discover→wiki 일괄 실행
"""
from __future__ import annotations

import argparse
import sys

from . import collector, curriculum, db, keywords, report, wiki


def _kill_port(port: int) -> int:
    """지정 포트를 LISTEN 중인 프로세스를 강제 종료하고 종료 수를 반환 (Windows/Linux)."""
    import os
    import subprocess
    me, killed = str(os.getpid()), 0
    if sys.platform == "win32":
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"],
                             capture_output=True, text=True).stdout
        pids = {parts[4] for line in out.splitlines()
                if len(parts := line.split()) >= 5
                and parts[3] == "LISTENING" and parts[1].endswith(f":{port}")}
        for pid in pids - {me, "0"}:
            subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True)
            killed += 1
    else:
        out = subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
                             capture_output=True, text=True).stdout
        for pid in out.split():
            if pid != me:
                subprocess.run(["kill", "-9", pid], capture_output=True)
                killed += 1
    return killed


def main() -> int:
    p = argparse.ArgumentParser(prog="clippingnews")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect")
    pa = sub.add_parser("analyze")
    pa.add_argument("--all", action="store_true", help="전체 재분석")
    pd = sub.add_parser("discover")
    pd.add_argument("--days", type=int, default=14)
    pd.add_argument("--min-count", type=int, default=4)
    pw = sub.add_parser("wiki")
    pw.add_argument("--min-mentions", type=int, default=3)
    po = sub.add_parser("outline")
    po.add_argument("--term", required=True)
    po.add_argument("--hours", type=int, default=4, choices=[2, 4, 8])
    pr = sub.add_parser("report")
    pr.add_argument("--days", type=int, default=7)
    ps = sub.add_parser("serve")
    ps.add_argument("--port", type=int, default=8800)
    ps.add_argument("--reload", action="store_true", help="코드 변경 시 자동 재시작 (개발용)")
    ps.add_argument("--restart", action="store_true", help="포트를 점유한 기존 서버를 강제 종료 후 시작")
    ps.add_argument("--ssl-cert", help="TLS 인증서 경로(fullchain PEM: 도메인+중간CA) — 지정 시 HTTPS")
    ps.add_argument("--ssl-key", help="TLS 개인키 경로(PEM)")
    ps.add_argument("--ssl-key-password", help="개인키 암호(암호화된 키인 경우)")
    sub.add_parser("run")
    args = p.parse_args()

    conn = db.get_conn()
    db.init_db(conn)

    if args.cmd == "collect":
        collector.collect_all(conn)
    elif args.cmd == "analyze":
        keywords.analyze(conn, reanalyze=args.all)
    elif args.cmd == "discover":
        keywords.discover_candidates(conn, days=args.days, min_count=args.min_count)
    elif args.cmd == "wiki":
        wiki.write_all_notes(conn, min_mentions=args.min_mentions)
    elif args.cmd == "outline":
        row = conn.execute("SELECT id FROM keywords WHERE term=?", (args.term,)).fetchone()
        if not row:
            print(f"키워드를 찾을 수 없음: {args.term}")
            return 1
        curriculum.generate_outline(conn, row["id"], hours=args.hours)
    elif args.cmd == "report":
        report.write_report_md(conn, days=args.days)
    elif args.cmd == "run":
        collector.collect_all(conn)
        keywords.analyze(conn)
        keywords.discover_candidates(conn)
        if keywords.load_settings()["auto_triage"]:
            res = keywords.triage_candidates(conn, use_llm=True)
            if res["promoted"]:
                keywords.analyze(conn, reanalyze=True)
        wiki.write_all_notes(conn)
    elif args.cmd == "serve":
        import uvicorn
        if args.restart:
            n = _kill_port(args.port)
            if n:
                import time
                print(f"[serve] 포트 {args.port} 점유 프로세스 {n}개 강제 종료")
                time.sleep(1)  # OS의 포트 해제 대기
        if bool(args.ssl_cert) != bool(args.ssl_key):
            p.error("--ssl-cert와 --ssl-key는 함께 지정해야 합니다")
        uvicorn.run("app.web:app", host="0.0.0.0", port=args.port, log_level="warning",
                    reload=args.reload,
                    ssl_certfile=args.ssl_cert, ssl_keyfile=args.ssl_key,
                    ssl_keyfile_password=args.ssl_key_password)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
