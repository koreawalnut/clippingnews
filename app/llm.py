# -*- coding: utf-8 -*-
"""LLM 연동: 키워드 개념 정리 자동 생성.

- 설정: config/llm.yaml (웹 '설정' 화면에서 편집) — provider / model / api_key / base_url
- 지원 프로바이더: anthropic(공식 SDK), openai, gemini, ollama(로컬)
- 생성 근거는 시스템이 수집한 기사(제목·스니펫·출처)이며, 결과는 keywords.concept_md에 저장
"""
from __future__ import annotations

import json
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
