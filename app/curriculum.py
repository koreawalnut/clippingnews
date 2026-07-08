# -*- coding: utf-8 -*-
"""강의 목차·초안 생성.

- LLM이 설정돼 있으면 키워드의 'AI 개념 정리'(없으면 즉석 생성)를 근거로 모듈별 세부 내용을 채운다
- LLM 미설정/실패 시 정적 템플릿으로 자동 폴백 (기능은 항상 동작)
- 산출물: courseWiki/강의기획/YYYYMMDD-<용어>-목차초안.md (Obsidian에서 바로 편집)
"""
from __future__ import annotations

import re
from datetime import date

from . import db, llm
from .wiki import safe_name

PLAN_DIR = db.WIKI_DIR / "강의기획"

MODULES = {
    2: ["개념과 등장 배경 (30분)", "국내외 최신 동향과 사례 (50분)", "금융업 적용 포인트와 Q&A (40분)"],
    4: ["개념과 등장 배경 (40분)", "핵심 기술·구조 이해 (50분)", "국내외 최신 동향 (50분)",
        "금융업 적용 사례 분석 (60분)", "규제·리스크와 대응 (30분)", "종합 토의·Q&A (10분)"],
    8: ["개념과 등장 배경 (50분)", "핵심 기술·구조 이해 (90분)", "국내외 최신 동향 (60분)",
        "금융업 적용 사례 분석 (90분)", "실습·워크숍 (90분)", "규제·리스크와 대응 (60분)",
        "적용 전략 수립 토의 (30분)", "종합 정리·Q&A (10분)"],
}


def _template_body(term: str, modules: list[str]) -> list[str]:
    """LLM 미사용 시 정적 템플릿 본문(학습목표·모듈세부)."""
    L = [
        "## 2. 학습 목표",
        f"- {term}의 개념·구조를 이해하고 금융업무 관점에서 설명할 수 있다",
        "- 국내외 최신 동향과 규제 방향을 파악한다",
        "- 소속 기관 업무에의 적용 포인트를 도출한다",
        "",
        "## 3. 추천 대상·사전지식",
        "- 대상(안): 금융회사 실무자 / 관리자 (기획 시 확정)",
        "",
        "## 4. 모듈별 세부 내용 (초안 — 보강 필요)",
        "",
    ]
    for i, m in enumerate(modules, 1):
        L += [f"### 모듈 {i}. {m}", "- 핵심 메시지: ", "- 세부 토픽: ", "- 사례/실습: ", ""]
    return L


def _parse_sections(concept_md: str) -> list[tuple[str, str]]:
    """개념 정리 마크다운을 (제목, 본문) 섹션 목록으로 분해. '근거 자료' 섹션은 제외."""
    secs: list[tuple[str, str]] = []
    head, buf = None, []
    for line in concept_md.splitlines():
        m = re.match(r"^##\s+(.+)", line)
        if m:
            if head is not None:
                secs.append((head, "\n".join(buf).strip()))
            head, buf = m.group(1).strip(), []
        elif head is not None:
            buf.append(line)
    if head is not None:
        secs.append((head, "\n".join(buf).strip()))
    return [(h, b) for h, b in secs if "근거 자료" not in h and b]


def _excerpt(text: str, max_lines: int = 6, max_chars: int = 600) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()][:max_lines]
    s = "\n".join(lines)
    return (s[:max_chars].rstrip() + " …") if len(s) > max_chars else s


# 모듈명 키워드 → 개념 정리 섹션 키워드 매핑(위에서부터 먼저 맞는 것)
_MODULE_MAP = [
    (("개념", "배경", "등장", "정의"), ("정의", "개념")),
    (("기술", "구조", "원리"), ("핵심", "구성요소", "기술")),
    (("동향", "트렌드", "최신", "현황"), ("왜 지금", "동향")),
    (("사례", "적용", "활용", "실습", "워크숍"), ("적용", "사례")),
    (("규제", "리스크", "대응", "윤리", "보안"), ("규제", "리스크")),
    (("전략", "토의", "정리", "시사", "q&a", "질의", "종합"), ("연수", "시사점")),
]


def _match_section(module_name: str, secs: list[tuple[str, str]]):
    low = module_name.lower()
    for mod_kws, sec_kws in _MODULE_MAP:
        if any(k in low for k in mod_kws):
            for h, b in secs:
                if any(sk in h for sk in sec_kws):
                    return (h, b)
    return None


def _body_from_concept(term: str, modules: list[str], concept_md: str) -> list[str]:
    """기존 AI 개념 정리의 섹션을 모듈에 매핑해 목차 본문 구성 (API 호출 없음)."""
    secs = _parse_sections(concept_md)
    sisa = next(((h, b) for h, b in secs if "연수" in h or "시사점" in h), None)

    L = [
        "## 2. 학습 목표",
        f"- {term}의 개념과 구조를 금융업무 관점에서 설명할 수 있다",
        "- 최근 동향과 규제 방향을 파악한다",
        "- 소속 기관 적용 포인트를 도출한다",
        "",
        "## 3. 추천 대상·논점",
    ]
    if sisa:
        L += ["_개념 정리의 '연수 기획 시사점' 발췌:_", "", _excerpt(sisa[1], 8, 800), ""]
    else:
        L += ["- 대상(안): 금융회사 실무자 / 관리자 (기획 시 확정)", ""]

    L += ["## 4. 모듈별 세부 내용 (개념 정리 발췌 기반 · 보강 필요)", ""]
    for i, m in enumerate(modules, 1):
        L.append(f"### 모듈 {i}. {m}")
        sec = _match_section(m, secs)
        if sec:
            L += [f"**개념 정리 발췌 — {sec[0]}**", "", _excerpt(sec[1]), ""]
        L += ["- 핵심 메시지: ", "- 사례/실습: ", ""]
    return L


def _build_body(conn, kw, modules: list[str]):
    """가운데 본문을 (라인목록, 생성방식설명)으로 반환.

    - 기존 AI 개념 정리가 있으면: 재사용 (API 호출 없음)
    - 없고 LLM 설정 시: 개념 정리 1회 생성 후 그 내용으로 구성
    - LLM 미설정/생성 실패: 정적 템플릿 폴백
    """
    concept = kw["concept_md"]
    if concept:  # 기존 개념 정리 재사용 — 새 API 요청하지 않음
        return _body_from_concept(kw["term"], modules, concept), "기존 AI 개념 정리 재사용 (API 미호출)"
    if llm.load_config()["provider"]:
        try:
            concept = llm.generate_concept(conn, kw["id"])  # 없을 때만 1회 생성
            provider = llm.load_config()["provider"]
            return _body_from_concept(kw["term"], modules, concept), f"AI 개념 정리 신규 생성 후 활용 ({provider})"
        except llm.LLMError as e:
            print(f"[outline] 개념 생성 실패, 템플릿 폴백: {e}")
            return _template_body(kw["term"], modules), f"template (개념 생성 실패: {e})"
    return _template_body(kw["term"], modules), "template (LLM 미설정)"


def generate_outline(conn, keyword_id: int, hours: int = 4) -> str | None:
    kw = conn.execute("SELECT * FROM keywords WHERE id=?", (keyword_id,)).fetchone()
    if not kw:
        return None
    hours = hours if hours in MODULES else 4
    PLAN_DIR.mkdir(parents=True, exist_ok=True)
    today = date.today()
    path = PLAN_DIR / f"{today.strftime('%Y%m%d')}-{safe_name(kw['term'])}-목차초안.md"

    articles = db.articles_for_keyword(conn, keyword_id, limit=30)
    official = [a for a in articles if a["tier"] == "T1"][:5]
    press = [a for a in articles if a["tier"] in ("T2", "T3")][:8]
    related = db.related_keywords(conn, keyword_id, days=90, limit=6)
    experts = conn.execute(
        "SELECT * FROM experts WHERE keyword=? ORDER BY added_at DESC", (kw["term"],)
    ).fetchall()
    m30 = conn.execute(
        "SELECT COUNT(*) AS n FROM article_keywords ak JOIN articles a ON a.id=ak.article_id "
        "WHERE ak.keyword_id=? AND a.published_at >= datetime('now','-30 days')",
        (keyword_id,),
    ).fetchone()["n"]

    modules = MODULES[hours]
    # 가운데 본문(학습목표·대상·모듈세부): 기존 개념 정리 재사용(없으면 1회 생성), 실패 시 템플릿
    body, source_note = _build_body(conn, kw, modules)

    L = [
        "---",
        f"title: '[강의기획] {kw['term']} ({hours}시간)'",
        f"keyword: '{kw['term']}'",
        f"created: {today.isoformat()}",
        "status: 초안",
        f"generated: {source_note}",
        "tags: [clippingnews, 강의기획]",
        "---",
        "",
        f"# [{kw['term']}] {hours}시간 연수 목차 초안",
        f"<!-- 본문 생성 방식: {source_note} -->",
        "",
        "## 1. 기획 배경",
        f"- 최근 30일 수집 소스 언급 {m30}건 — 트렌드 근거는 대시보드 키워드 상세 참조",
        # 그래프 뷰 오염 방지: 강의기획 문서는 [[위키링크]]를 쓰지 않는다 (연관 주제는 일반 텍스트)
        f"- 연관 주제: {', '.join(r['term'] for r in related) if related else '(수집 중)'}",
        "",
    ]
    L += body
    L += ["", "## 5. 근거 자료 — 공식 발표 (T1)"]
    L += [f"- [{a['title']}]({a['url']}) — {a['source_name']}, {(a['published_at'] or '')[:10]}"
          for a in official] or ["- (해당 없음)"]
    L += ["", "## 6. 근거 자료 — 언론·학술"]
    L += [f"- [{a['title']}]({a['url']}) — {a['source_name']}, {(a['published_at'] or '')[:10]}"
          for a in press] or ["- (해당 없음)"]
    L += ["", "## 7. 강사 후보 (공개 프로필 링크만 — 연락처는 시스템에 저장하지 않음)"]
    if experts:
        L += [f"- {e['display']} — [프로필]({e['profile_url']})"
              + (f" · [근거 기사]({e['source_url']})" if e["source_url"] else "")
              for e in experts]
    else:
        L += ["- (대시보드 '강사 후보' 보드에서 등록)"]
    L += [
        "",
        "## 8. 다음 단계",
        "- [ ] 목차 검토·확정",
        "- [ ] Claude Code로 모듈별 교안 상세화 (이 파일을 열고 보강 요청)",
        "- [ ] 강사 후보 프로필 확인 후 섭외 연락 (연락처는 원본 페이지에서 직접 확인)",
        "",
        "> 자동 생성 초안: ClippingNews · 인용 자료의 저작권은 각 발행처에 있음",
        "",
    ]
    path.write_text("\n".join(L), encoding="utf-8")
    print(f"[outline] {path}")
    return str(path)
