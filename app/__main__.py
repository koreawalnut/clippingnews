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
  python -m app scan-experts --days 30   # 기존 기사에서 강사 후보 소급 추출
  python -m app serve --port 8800
  python -m app run                # collect→analyze→discover→wiki 일괄 실행
"""
from __future__ import annotations

import argparse
import sys

from . import collector, curriculum, db, experts_auto, keywords, report, wiki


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
    pe = sub.add_parser("scan-experts")
    pe.add_argument("--days", type=int, default=30)
    pe.add_argument("--t1", action="store_true", help="T1 보도자료 원문 페이지도 스캔(페이지당 fetch, 느림)")
    pe.add_argument("--limit", type=int, default=60, help="--t1 원문 스캔 최대 페이지 수")
    ps = sub.add_parser("serve")
    ps.add_argument("--port", type=int, default=8800)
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
    elif args.cmd == "scan-experts":
        experts_auto.backfill(conn, days=args.days)
        if args.t1:
            experts_auto.backfill_t1(conn, days=args.days, limit=args.limit)
    elif args.cmd == "run":
        collector.collect_all(conn)
        keywords.analyze(conn)
        keywords.discover_candidates(conn)
        wiki.write_all_notes(conn)
    elif args.cmd == "serve":
        import uvicorn
        uvicorn.run("app.web:app", host="127.0.0.1", port=args.port, log_level="warning")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
