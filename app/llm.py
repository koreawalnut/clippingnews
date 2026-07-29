# -*- coding: utf-8 -*-
"""LLM 연동: 키워드 개념 정리 자동 생성.

- 설정: config/llm.yaml (웹 '설정' 화면에서 편집) — provider / model / api_key / base_url
- 지원 프로바이더: anthropic(공식 SDK), openai, gemini, ollama(로컬)
- 생성 근거는 시스템이 수집한 기사(제목·스니펫·출처)이며, 결과는 keywords.concept_md에 저장
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

import yaml

from . import db

CONFIG_PATH = db.CONFIG_DIR / "llm.yaml"

DEFAULT_MODELS = {
    "anthropic": "claude-opus-4-8",
    "openai": "gpt-4o-mini",
    "gemini": "gemini-2.0-flash",
    "ollama": "llama3.1",
}


class LLMError(Exception):
    pass


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return {"provider": "", "model": "", "api_key": "", "base_url": ""}
    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    return {k: (cfg.get(k) or "") for k in ("provider", "model", "api_key", "base_url")}


def save_config(provider: str, model: str, api_key: str, base_url: str) -> None:
    CONFIG_PATH.write_text(
        "# LLM 설정 — 웹 '설정' 화면에서 관리 (API 키가 저장되므로 이 파일은 공유·커밋 금지)\n"
        + yaml.safe_dump(
            {"provider": provider, "model": model, "api_key": api_key, "base_url": base_url},
            allow_unicode=True, sort_keys=False),
        encoding="utf-8")


def _post_json(url: str, body: dict, headers: dict, timeout: int = 180) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise LLMError(f"HTTP {e.code}: {detail}") from e
    except Exception as e:
        raise LLMError(f"{type(e).__name__}: {e}") from e


def _adaptive_supported(model: str) -> bool:
    return any(model.startswith(p) for p in
               ("claude-opus-4-6", "claude-opus-4-7", "claude-opus-4-8",
                "claude-sonnet-4-6", "claude-sonnet-5", "claude-fable", "claude-mythos"))


def complete(prompt: str, system: str, max_tokens: int = 4096) -> str:
    """설정된 프로바이더로 단일 완성 요청."""
    cfg = load_config()
    provider = cfg["provider"]
    model = cfg["model"] or DEFAULT_MODELS.get(provider, "")
    if not provider:
        raise LLMError("LLM이 설정되지 않았습니다. '설정' 화면에서 프로바이더와 API 키를 등록하세요.")

    if provider == "anthropic":
        try:
            import anthropic
        except ImportError as e:
            raise LLMError("anthropic 패키지가 없습니다: pip install anthropic") from e
        client = anthropic.Anthropic(api_key=cfg["api_key"] or None)
        kwargs = {}
        if _adaptive_supported(model):
            kwargs["thinking"] = {"type": "adaptive"}
        try:
            resp = client.messages.create(
                model=model, max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": prompt}], **kwargs)
        except anthropic.AuthenticationError as e:
            raise LLMError("Anthropic 인증 실패 — API 키를 확인하세요.") from e
        except anthropic.NotFoundError as e:
            raise LLMError(f"모델을 찾을 수 없음: {model}") from e
        except anthropic.RateLimitError as e:
            raise LLMError("Anthropic 요청 한도 초과 — 잠시 후 다시 시도하세요.") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"Anthropic API 오류 {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError("Anthropic 접속 실패 — 네트워크를 확인하세요.") from e
        if resp.stop_reason == "refusal":
            raise LLMError("모델이 요청을 거부했습니다(안전 정책).")
        text = "".join(b.text for b in resp.content if b.type == "text")
        if not text:
            raise LLMError(f"빈 응답 (stop_reason={resp.stop_reason})")
        return text

    if provider == "openai":
        base = (cfg["base_url"] or "https://api.openai.com").rstrip("/")
        data = _post_json(
            f"{base}/v1/chat/completions",
            {"model": model,
             "messages": [{"role": "system", "content": system},
                          {"role": "user", "content": prompt}]},
            {"Authorization": f"Bearer {cfg['api_key']}"})
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as e:
            raise LLMError(f"OpenAI 응답 형식 오류: {str(data)[:200]}") from e

    if provider == "gemini":
        base = (cfg["base_url"] or "https://generativelanguage.googleapis.com").rstrip("/")
        data = _post_json(
            f"{base}/v1beta/models/{model}:generateContent",
            {"system_instruction": {"parts": [{"text": system}]},
             "contents": [{"parts": [{"text": prompt}]}]},
            {"x-goog-api-key": cfg["api_key"]})
        try:
            return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError) as e:
            raise LLMError(f"Gemini 응답 형식 오류: {str(data)[:200]}") from e

    if provider == "ollama":
        base = (cfg["base_url"] or "http://localhost:11434").rstrip("/")
        data = _post_json(
            f"{base}/api/chat",
            {"model": model, "stream": False,
             "messages": [{"role": "system", "content": system},
                          {"role": "user", "content": prompt}]},
            {}, timeout=600)
        try:
            return data["message"]["content"]
        except KeyError as e:
            raise LLMError(f"Ollama 응답 형식 오류: {str(data)[:200]}") from e

    raise LLMError(f"지원하지 않는 프로바이더: {provider}")


def test_connection() -> str:
    """설정 검증용 소형 요청. 성공 시 응답 일부를 반환."""
    out = complete("정상 연결 확인용입니다. '연결 성공'이라고만 답하세요.",
                   "간결하게 답하는 어시스턴트", max_tokens=1024)
    return out.strip()[:80]


# ── 키워드 개념 정리 생성 ────────────────────────────────────────

_SYSTEM = """당신은 금융회사 임직원 연수(교육)를 기획하는 전문가를 돕는 금융·AI·IT 도메인 리서처입니다.
주어진 키워드에 대해, 함께 제공되는 수집 기사(제목·요약·출처·날짜)를 근거로 개념 정리 문서를 한국어 마크다운으로 작성하세요.

원칙:
- 제공된 기사에 근거해 작성하고, 기사에 없는 내용은 일반 지식으로 보충하되 추측성 내용은 단정하지 않는다
- 기사를 인용할 때는 문장 끝에 [번호]로 출처를 표기한다
- 연수 기획자가 강의 목차를 짜는 데 바로 쓸 수 있도록 구조적으로 쓴다

출력 구조(## 제목 사용, 전체 800~1200단어):
## 정의
## 왜 지금 중요한가 (최근 동향)
## 핵심 개념·구성요소
## 금융업 적용 현황과 사례
## 규제·리스크
## 연수 기획 시사점 (권장 대상·다뤄야 할 논점)"""


import re as _re

_CITE_RE = _re.compile(r"\[(\d{1,2})\]")


def _link_citations(text: str, articles) -> str:
    """본문의 [n] 인용 표시를 실제 기사 링크로 치환하고, 하단에 '근거 자료' 목록을 붙인다.

    - [n] → [\\[n\\]](url) : Obsidian이 위키링크([[..]])로 오인하지 않도록 대괄호를 이스케이프
    - n이 기사 범위를 벗어나면(환각) 원문 그대로 두되 근거 목록에는 넣지 않는다
    """
    if not articles:
        return _CITE_RE.sub("", text)  # 근거가 없으면 인용 표시 제거

    used: list[int] = []

    def repl(m):
        n = int(m.group(1))
        if 1 <= n <= len(articles):
            if n not in used:
                used.append(n)
            url = articles[n - 1]["url"]
            return f"[\\[{n}\\]]({url})"
        return m.group(0)

    body = _CITE_RE.sub(repl, text)

    # 근거 자료: 본문에서 실제 인용된 순서대로 (인용이 없으면 전체 나열)
    idxs = used or list(range(1, len(articles) + 1))
    refs = ["", "## 근거 자료"]
    for n in idxs:
        a = articles[n - 1]
        d = (a["published_at"] or "")[:10]
        refs.append(f"{n}. [{a['title']}]({a['url']}) — {a['source_name']}({a['tier']}), {d}")
    return body.rstrip() + "\n" + "\n".join(refs) + "\n"


def generate_concept(conn, keyword_id: int) -> str:
    """키워드의 수집 기사 기반 개념 정리 생성 → keywords.concept_md 저장."""
    kw = conn.execute("SELECT * FROM keywords WHERE id=?", (keyword_id,)).fetchone()
    if not kw:
        raise LLMError("키워드를 찾을 수 없습니다.")
    articles = conn.execute(
        """SELECT a.title, a.url, a.snippet, a.published_at, s.name AS source_name, s.tier
           FROM article_keywords ak
           JOIN articles a ON a.id = ak.article_id
           JOIN sources s ON s.id = a.source_id
           WHERE ak.keyword_id = ?
           ORDER BY (s.tier != 'T1'), a.published_at DESC LIMIT 20""",
        (keyword_id,)).fetchall()

    # 사전의 별칭도 컨텍스트로 제공
    from .keywords import load_dictionary
    aliases = next((t["aliases"] for t in load_dictionary() if t["term"] == kw["term"]), [])

    lines = [f"키워드: {kw['term']}",
             f"분류: {kw['category'] or '미분류'}",
             f"동의어/표기: {', '.join(aliases) if aliases else '(없음)'}",
             "", "수집 기사:"]
    if articles:
        for i, a in enumerate(articles, 1):
            d = (a["published_at"] or "")[:10]
            lines.append(f"[{i}] ({a['source_name']}, {a['tier']}, {d}) {a['title']}")
            if a["snippet"]:
                lines.append(f"    요약: {a['snippet'][:200]}")
    else:
        lines.append("(관련 수집 기사 없음 — 일반 지식 기반으로 작성하되 그 사실을 명시할 것)")

    concept = complete("\n".join(lines), _SYSTEM)
    concept = _link_citations(concept, articles)  # [n] → 실제 링크 + 근거 자료 목록
    cfg = load_config()
    model = cfg["model"] or DEFAULT_MODELS.get(cfg["provider"], "")
    conn.execute(
        "UPDATE keywords SET concept_md=?, concept_updated=?, concept_model=? WHERE id=?",
        (concept, db.utcnow(), f"{cfg['provider']}/{model}", keyword_id))
    conn.commit()
    return concept


# ── 법령 교안 영향 분석 ─────────────────────────────────────────

_LAW_IMPACT_SYSTEM = """당신은 금융회사 임직원 연수(교육) 기획자를 돕는 법령·규제 분석가입니다.
법령 제·개정(또는 미국 행정명령)의 공식 개정이유·주요내용을 근거로, 기존 교육과정(교안·강의자료)에서
무엇을 수정해야 하는지 실무적으로 짚어주세요.

원칙:
- 제공된 공식 개정이유·주요내용에 근거해 작성하고, 자료에 없는 내용을 단정하지 않는다
- 법조문 해설이 아니라 '교안의 어떤 서술이 낡게 되는가' 관점으로 쓴다
- 시행일이 있으면 그 시점 전후로 교안 표현이 어떻게 달라져야 하는지 명시한다
  (예: 시행 전 강의라면 "현행은 A이나 X일부터 B로 변경 예정"으로 병기)
- 함께 제공되는 '관련 키워드'는 이 시스템이 추적 중인 교육 주제로, 해당 키워드 교안이 영향권이다

출력 구조(## 제목 사용, 전체 500~800단어, 한국어 마크다운):
## AS-IS → TO-BE 핵심 대비표
(반드시 문서 맨 처음에 마크다운 표로. 개정으로 달라지는 항목당 한 행씩 3~6행.
셀 문장은 1~2줄로 짧게, 바뀌는 수치·명칭·절차가 셀만 읽어도 드러나게. 형식:
| 항목 | AS-IS (기존 교안 서술) | TO-BE (개정 후) |
|---|---|---|
| 예: 법령 명칭 | 「…촉진법」 | 「…및 인공지능 활용 촉진법」 |)
## 무엇이 바뀌었나 (3줄 요약)
## 낡게 되는 교안 서술 (대비표의 각 행을 근거와 함께 보충 설명)
## 수정 시급도와 시점 (시행일 기준, 지금 강의 중인 과정 vs 다음 개정 주기)
## 점검 체크리스트 (교안에서 검색해볼 용어·수치·절차명)"""


def generate_law_impact(conn, law_id: int) -> str:
    """법령 항목의 공식 제개정이유 기반 교안 영향 분석 생성 → law_events.impact_md 저장.
    reason(제개정이유)이 비어 있으면 호출 전에 collector.fetch_law_reason으로 채워야 한다."""
    law = conn.execute("SELECT * FROM law_events WHERE id=?", (law_id,)).fetchone()
    if not law:
        raise LLMError("법령 항목을 찾을 수 없습니다.")
    if not (law["reason"] or "").strip():
        raise LLMError("공식 제개정이유를 가져오지 못해 분석할 근거가 없습니다. '제개정이유 다시 조회'를 먼저 시도하세요.")

    from .keywords import Matcher, load_dictionary
    matched = [t for t in Matcher(load_dictionary()).match(law["name"])]

    lines = [f"법령/문서명: {law['name']}",
             f"종류: {law['kind_name'] or '-'} | 구분: {law['revision'] or '-'} | 소관: {law['ministry'] or '-'}",
             f"공포(서명)일: {law['promulgated'] or '-'} | 시행일: {law['effective'] or '미정'}",
             f"관련 키워드(추적 중인 교육 주제): {', '.join(matched) if matched else '(매칭 없음)'}",
             "", "공식 개정이유·주요내용:", law["reason"]]

    impact = complete("\n".join(lines), _LAW_IMPACT_SYSTEM)
    cfg = load_config()
    model = cfg["model"] or DEFAULT_MODELS.get(cfg["provider"], "")
    conn.execute(
        "UPDATE law_events SET impact_md=?, impact_updated=?, impact_model=? WHERE id=?",
        (impact, db.utcnow(), f"{cfg['provider']}/{model}", law_id))
    conn.commit()
    # 분석 결과를 근거로 '자사 연수 영향 점검' 키워드 자동 추출·등록(실패해도 영향 분석은 유지)
    try:
        suggest_impact_keywords(conn, law_id)
    except LLMError as e:
        print(f"[law-impact] 연수 영향 키워드 추출 건너뜀: {e}")
    return impact


# ── 법령 영향 분석 → '자사 연수 영향 점검' 키워드 추출 ─────────────────

_LAW_KW_SYSTEM = """당신은 금융회사(한국금융연수원) 임직원 연수 기획자를 돕는 분석가입니다.
법령 제·개정의 공식 개정이유와 '교안 영향 분석'을 근거로, 이 개정으로 영향을 받을 수 있는
'기존 연수 과정'을 자사 통합검색으로 찾아내기 위한 '검색 키워드'를 뽑아주세요.

원칙:
- 개정이유·영향 분석에 실제로 등장하는 제도·개념·상품·절차 용어 중, 연수 과정 제목·교안에 쓰일 만한 것을 고른다
- 자사 연수 검색창에 넣었을 때 관련 과정이 걸릴 법한 '주제어'로 만든다(법령 정식명·조문번호·일회성 고유명사는 제외)
- 지나치게 일반적인 말(예: 금융, 규제, 시장, 교육, 개정)은 제외한다
- 각 키워드는 짧은 명사구(한국어 우선, 2~12자 권장). 영문 약어는 그대로 써도 된다
- '이미 등록된 키워드'로 제공된 것은 다시 내지 않는다
- 최대 6개. 마땅한 것이 없으면 아무것도 출력하지 않는다

출력 형식(설명·머리말·표·번호 없이, 키워드만 한 줄에 하나씩):
전세보증금
알고리즘 영향평가
고위험 AI"""


def suggest_impact_keywords(conn, law_id: int) -> list[dict]:
    """법령 영향 분석 결과를 근거로 '자사 연수 영향 점검' 검색 키워드를 뽑아 law_impact_keywords에 저장.

    - 근거: impact_md(없으면 reason). 둘 다 없으면 LLMError.
    - 이미 저장된 것·법령명 자동매칭 키워드와 중복은 건너뛴다(source='ai'로 추가).
    반환: 저장된 전체 키워드 목록(db.law_impact_keywords).
    """
    law = conn.execute("SELECT * FROM law_events WHERE id=?", (law_id,)).fetchone()
    if not law:
        raise LLMError("법령 항목을 찾을 수 없습니다.")
    basis = (law["impact_md"] or "").strip() or (law["reason"] or "").strip()
    if not basis:
        raise LLMError("분석 근거(영향 분석·개정이유)가 없어 키워드를 뽑을 수 없습니다. 먼저 교안 영향 분석을 실행하세요.")

    from .keywords import Matcher, load_dictionary
    # 이미 이 법령에 붙어 있는 것(법령명 자동매칭 표준어+별칭, 저장된 것)은 중복 제안 방지
    dictionary = load_dictionary()
    matched = set(Matcher(dictionary).match(law["name"]))
    skip = set()
    for t in dictionary:
        if t["term"] in matched:
            skip.add(t["term"].lower())
            skip.update(a.lower() for a in t["aliases"])
    skip.update(k["term"].lower() for k in db.law_impact_keywords(conn, law_id))

    prompt = [
        f"법령/문서명: {law['name']}",
        f"구분: {law['revision'] or '-'} | 소관: {law['ministry'] or '-'} | 시행일: {law['effective'] or '미정'}",
        "", "이미 등록된 키워드(다시 내지 말 것):", ", ".join(sorted(skip)) or "(없음)",
        "", "공식 개정이유·주요내용:", (law["reason"] or "(없음)")[:2000],
        "", "교안 영향 분석:", basis[:3000]]
    out_text = complete("\n".join(prompt), _LAW_KW_SYSTEM, max_tokens=512)

    for raw in out_text.splitlines():
        line = raw.strip().lstrip("-*·•").strip()
        line = re.sub(r"^\d+[.)]\s*", "", line)
        # 혹시 'A | 근거' 형태로 오면 첫 칸만 사용
        term = line.split("|")[0].strip("·-•* \t「」\"'").strip()
        if not term or len(term) > 20 or term.lower() in skip:
            continue
        db.add_law_impact_keyword(conn, law_id, term, source="ai", commit=False)
        skip.add(term.lower())
    conn.commit()
    return db.law_impact_keywords(conn, law_id)


# ── 키워드 퀴즈 생성 ────────────────────────────────────────────

_QUIZ_SYSTEM = """당신은 금융회사 임직원 연수(교육)용 평가 문항을 설계하는 전문가입니다.
주어진 키워드와 근거 자료(개념 정리 또는 수집 기사)를 바탕으로, 연수 참가자의 이해도를 점검하는 한국어 퀴즈를 만드세요.

원칙:
- 근거 자료에 나온 사실에 기반해 출제하고, 추측성·논쟁적 단정은 피한다
- 난이도는 실무자 기준으로 적절히 섞되, 함정성 문제는 지양한다
- 각 문항은 4지 선다이며 정답은 하나. 오답도 그럴듯하게 만든다
- 정답과 함께 왜 맞는지 1~2문장 해설을 반드시 붙인다

출력 형식(마크다운, 문항 {n}개):
## 퀴즈: {키워드}

### Q1. 질문
- (A) 보기
- (B) 보기
- (C) 보기
- (D) 보기

**정답: (X)** — 해설.

(이 형식을 Q2, Q3… 로 반복. 마지막에 별도 정답 요약표는 넣지 말 것.)"""


def generate_quiz(conn, keyword_id: int, n: int = 5) -> str:
    """키워드 퀴즈 생성 → keywords.quiz_md 저장.
    기존 개념 정리(concept_md)가 있으면 그것을 근거로 재사용(추가 기사 요청 없이),
    없으면 수집 기사(제목·스니펫)를 근거로 출제한다."""
    kw = conn.execute("SELECT * FROM keywords WHERE id=?", (keyword_id,)).fetchone()
    if not kw:
        raise LLMError("키워드를 찾을 수 없습니다.")

    concept = kw["concept_md"] if "concept_md" in kw.keys() else None
    lines = [f"키워드: {kw['term']}", f"분류: {kw['category'] or '미분류'}",
             f"문항 수: {n}", ""]
    if concept and concept.strip():
        lines += ["근거 자료(이미 생성된 AI 개념 정리):", concept]
    else:
        articles = conn.execute(
            """SELECT a.title, a.snippet, a.published_at, s.name AS source_name, s.tier
               FROM article_keywords ak
               JOIN articles a ON a.id = ak.article_id
               JOIN sources s ON s.id = a.source_id
               WHERE ak.keyword_id = ?
               ORDER BY (s.tier != 'T1'), a.published_at DESC LIMIT 20""",
            (keyword_id,)).fetchall()
        if not articles:
            raise LLMError("근거 자료가 없습니다. 먼저 'AI 개념 정리'를 생성하거나 관련 기사를 수집하세요.")
        lines.append("근거 자료(수집 기사):")
        for i, a in enumerate(articles, 1):
            d = (a["published_at"] or "")[:10]
            lines.append(f"[{i}] ({a['source_name']}, {a['tier']}, {d}) {a['title']}")
            if a["snippet"]:
                lines.append(f"    요약: {a['snippet'][:200]}")

    quiz = complete("\n".join(lines), _QUIZ_SYSTEM.replace("{n}", str(n)))
    cfg = load_config()
    model = cfg["model"] or DEFAULT_MODELS.get(cfg["provider"], "")
    conn.execute(
        "UPDATE keywords SET quiz_md=?, quiz_updated=?, quiz_model=? WHERE id=?",
        (quiz, db.utcnow(), f"{cfg['provider']}/{model}", keyword_id))
    conn.commit()
    return quiz


# ── 후보 키워드 의미 판정(배치 분류) ────────────────────────────

_KW_TRIAGE_HEAD = """당신은 금융·AI·IT 트렌드를 추적하는 시스템의 키워드 심사자입니다.
후보 키워드들이 '금융·AI·IT 교육/연수에서 주제로 추적할 가치가 있는가'를 판정하고,
유지할 것은 가장 알맞은 분류를 하나 지정하세요.

DROP(버림): 다음은 자주 나와도 반드시 버린다.
  - 일반 동작·상태 명사: 활용, 구축, 대응, 제공, 실시, 확보, 추진, 도입, 중심, 목표, 강화, 개선, 운영, 시간, 현장
  - 도메인 인접 포괄어(금융·AI와 관련돼 보여도 그 자체로는 너무 넓어 특정 주제로 추적 불가):
    발행, 생태계, 위험, 리스크, 변동성, 수익, 손실, 심리, 추세, 흐름, 국면, 패러다임, 화두, 변수, 요인
  - 회사·기관·브랜드명 및 그 토막: 삼성전자, SK, 하이닉스, 금융위, 네이버 등(개념이 아니라 특정 주체)
  - 인명·지명, 일회성 사건·이벤트명, 숫자·단위, 의미 불명 토막(예: 이어, 실시)
  핵심 원칙: KEEP은 '그 단어만으로 강의 한 꼭지의 제목이 될 만큼 구체적인 개념·기술·제도·상품·규제'여야 한다.
  한 단어로는 무엇을 다룰지 정해지지 않는 포괄어(위험/변동성/생태계/발행 등)는 KEEP처럼 보여도 DROP한다.

KEEP(유지): 도메인 개념·기술·약어(ADR, HBM, 스테이블코인, 지급결제, 기준금리, RAG 등),
  제도·규제·상품·시장 구조 용어 등 교육 콘텐츠의 '주제'가 될 만한 것.
  유지할 때는 아래 [분류 목록] 중 가장 알맞은 이름 하나를 그대로 쓴다. 마땅한 게 없으면 '미분류'."""

_KW_TRIAGE_TAIL = """
각 줄에 '키워드<TAB>DROP' 또는 '키워드<TAB>분류명'만, 입력의 모든 키워드를 빠짐없이 출력하세요.
분류명은 위 목록의 이름과 정확히 일치해야 하며, 설명은 쓰지 마세요."""

# term<TAB>값 (값 = DROP 또는 분류명). 구분자는 탭/콜론/대시 허용.
_VERDICT_RE = re.compile(r"^\s*(.+?)\s*[\t:\-–|]+\s*(.+?)\s*$", re.M)


def _kw_triage_system(categories: list[str]) -> str:
    cats = "\n".join(f"- {c}" for c in categories) or "- 미분류"
    return f"{_KW_TRIAGE_HEAD}\n\n[분류 목록]\n{cats}\n{_KW_TRIAGE_TAIL}"


def classify_keywords(items: list[tuple[str, str]], categories: list[str],
                      batch: int = 40) -> dict[str, str]:
    """후보 키워드를 배치 분류. items: [(term, 예시제목)], categories: 허용 분류명 목록.
    반환: {term: 'DROP' | 분류명}. KEEP은 분류명(목록에 없으면 '미분류')으로 표현된다.
    LLM 오류 배치는 건너뛴다(판정 없음 → 호출측에서 보수적으로 유지)."""
    system = _kw_triage_system(categories)
    norm = lambda s: re.sub(r"\s+", "", s).lower()
    cat_map = {norm(c): c for c in categories}   # 공백 차이 등 근사 매칭
    verdicts: dict[str, str] = {}
    for i in range(0, len(items), batch):
        chunk = items[i:i + batch]
        lines = [f"{t}\t(예: {ctx})" if ctx else t for t, ctx in chunk]
        prompt = "다음 후보 키워드들을 판정하세요:\n" + "\n".join(lines)
        try:
            out = complete(prompt, system, max_tokens=2048)
        except LLMError as e:
            print(f"[classify] 배치 {i // batch + 1} 건너뜀: {e}")
            continue
        valid = {t for t, _ in chunk}
        for m in _VERDICT_RE.finditer(out):
            term = m.group(1).strip().strip("`*").split("\t")[0].strip()
            val = m.group(2).strip().strip("`*").split("\t")[0].strip()
            if term not in valid:
                continue
            if val.upper() == "DROP":
                verdicts[term] = "DROP"
            else:
                # DROP이 아니면 유지 의도 — 분류명을 맞춰보고, 모르면 미분류로 승격
                verdicts[term] = cat_map.get(norm(val), "미분류")
    return verdicts
