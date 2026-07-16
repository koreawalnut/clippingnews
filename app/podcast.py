# -*- coding: utf-8 -*-
"""AI 개념 정리 → 팟캐스트(2인 대담) 변환.

- 대본: 설정된 LLM(config/llm.yaml)으로 개념 정리를 구어체 대담으로 각색
- 오디오: Google Gemini TTS(멀티 스피커)로 합성 — 설정은 config/podcast.yaml에 별도 관리
- 결과: keywords.podcast_md(대본) + data/podcasts/kw{id}.wav(오디오)
"""
from __future__ import annotations

import base64
import io
import re
import wave

import yaml

from . import db, llm
from .export import _declutter

CONFIG_PATH = db.CONFIG_DIR / "podcast.yaml"
AUDIO_DIR = db.ROOT / "data" / "podcasts"

# Gemini TTS 전용 모델 — 일반 텍스트 모델과 별개라 팟캐스트 설정에서 따로 고른다
TTS_MODELS = ["gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"]

# 프리빌트 보이스 일부 (전체 30종) — 한국어 포함 24개 언어 자동 지원
VOICES = [
    ("Kore", "Kore — 차분·단정"),
    ("Puck", "Puck — 경쾌·활발"),
    ("Charon", "Charon — 차분한 중저음"),
    ("Zephyr", "Zephyr — 밝고 명랑"),
    ("Fenrir", "Fenrir — 활기참"),
    ("Leda", "Leda — 생기있는 젊은 톤"),
    ("Orus", "Orus — 단단·신뢰감"),
    ("Aoede", "Aoede — 산뜻함"),
]

_HOST, _GUEST = "진행자", "전문가"


def load_config() -> dict:
    cfg = {}
    if CONFIG_PATH.exists():
        cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    return {
        "api_key": cfg.get("api_key") or "",
        "model": cfg.get("model") or TTS_MODELS[0],
        "voice_host": cfg.get("voice_host") or "Kore",
        "voice_guest": cfg.get("voice_guest") or "Puck",
    }


def save_config(api_key: str, model: str, voice_host: str, voice_guest: str) -> None:
    CONFIG_PATH.write_text(
        "# 팟캐스트 TTS 설정 — 웹 '설정' 화면에서 관리 (API 키가 저장되므로 이 파일은 공유·커밋 금지)\n"
        + yaml.safe_dump(
            {"api_key": api_key, "model": model,
             "voice_host": voice_host, "voice_guest": voice_guest},
            allow_unicode=True, sort_keys=False),
        encoding="utf-8")


def tts_ready() -> bool:
    return bool(load_config()["api_key"])


def audio_path(keyword_id: int):
    return AUDIO_DIR / f"kw{keyword_id}.wav"


# ── 대본 생성 (설정된 LLM 사용) ──────────────────────────────────

_SCRIPT_SYSTEM = f"""당신은 금융회사 임직원 교육용 오디오 콘텐츠(팟캐스트)의 방송 작가입니다.
주어진 '개념 정리' 문서를 두 사람의 대담 대본으로 각색하세요.

등장인물:
- {_HOST}: 프로그램 진행자. 청취자 눈높이에서 호기심 있게 묻고, 중간중간 알기 쉽게 정리한다
- {_GUEST}: 금융·IT 도메인 전문가. 친절하고 구체적으로 설명한다

원칙:
- 낭독체가 아니라 실제 방송처럼 자연스러운 구어체 (짧은 문장, 맞장구, 되묻기, 자연스러운 전환)
- 개념 정리에 있는 사실만 사용하고 새로운 사실을 지어내지 않는다
- 용어·숫자는 귀로 듣고 이해되게 풀어 말한다 (예: "ADR, 그러니까 미국예탁증권은…")
- URL·출처 번호·마크다운 문법·이모지·효과음 지시는 넣지 않는다
- 분량: 낭독 기준 5~7분 (공백 포함 2,500~3,500자)
- 구성: 오프닝(프로그램명 "클리핑뉴스 브리핑"과 오늘 주제 소개) → 개념·배경 → 최근 동향 →
  금융업 관점 시사점 → 클로징(핵심 3줄 요약과 인사)

출력 형식 — 아래처럼 화자 이름과 콜론으로 시작하는 대사만, 다른 텍스트 없이:
{_HOST}: …
{_GUEST}: …"""

_SPEAKER_RE = re.compile(rf"^({_HOST}|{_GUEST})\s*[:：]\s*(.+)$")


def _normalize_script(text: str) -> str:
    """LLM 출력에서 '화자: 대사' 줄만 남긴다 (머리말·볼드 등 마크다운 잔여물 제거)."""
    out = []
    for line in text.splitlines():
        m = _SPEAKER_RE.match(line.replace("**", "").strip())
        if m:
            out.append(f"{m.group(1)}: {m.group(2).strip()}")
    return "\n".join(out)


def _concept_body(concept_md: str) -> str:
    """개념 정리에서 근거 자료 목록을 떼고 인용 링크를 정리해 대본 재료로 만든다."""
    body = re.split(r"^## 근거 자료\s*$", concept_md, flags=re.M)[0]
    return "\n".join(_declutter(ln) for ln in body.splitlines())


def generate_script(conn, keyword_id: int) -> str:
    """개념 정리 기반 팟캐스트 대본 생성 → keywords.podcast_md 저장."""
    kw = conn.execute("SELECT * FROM keywords WHERE id=?", (keyword_id,)).fetchone()
    if not kw:
        raise llm.LLMError("키워드를 찾을 수 없습니다.")
    concept = kw["concept_md"] or ""
    if not concept.strip():
        raise llm.LLMError("AI 개념 정리가 없습니다. 먼저 개념 정리를 생성하세요.")

    prompt = (f"키워드: {kw['term']}\n분류: {kw['category'] or '미분류'}\n\n"
              f"개념 정리 문서:\n{_concept_body(concept)}")
    script = _normalize_script(llm.complete(prompt, _SCRIPT_SYSTEM, max_tokens=8192))
    if not script:
        raise llm.LLMError("대본 형식이 올바르지 않습니다. 다시 시도하세요.")

    cfg = llm.load_config()
    model = cfg["model"] or llm.DEFAULT_MODELS.get(cfg["provider"], "")
    conn.execute(
        "UPDATE keywords SET podcast_md=?, podcast_updated=?, podcast_model=? WHERE id=?",
        (script, db.utcnow(), f"{cfg['provider']}/{model}", keyword_id))
    conn.commit()
    return script


# ── 오디오 합성 (Gemini TTS, 멀티 스피커) ────────────────────────

def _pcm_to_wav(pcm: bytes, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)  # 16-bit
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def synthesize(script: str) -> bytes:
    """대본을 Gemini TTS 멀티 스피커로 합성해 WAV 바이트를 반환."""
    cfg = load_config()
    if not cfg["api_key"]:
        raise llm.LLMError("팟캐스트 TTS가 설정되지 않았습니다. '설정' 화면에서 Gemini API 키를 등록하세요.")
    body = {
        "contents": [{"parts": [{"text":
            "다음 두 사람의 팟캐스트 대화를 자연스럽고 생동감 있는 방송 톤으로 읽어주세요:\n\n" + script}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"multiSpeakerVoiceConfig": {"speakerVoiceConfigs": [
                {"speaker": _HOST,
                 "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": cfg["voice_host"]}}},
                {"speaker": _GUEST,
                 "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": cfg["voice_guest"]}}},
            ]}},
        },
    }
    data = llm._post_json(
        f"https://generativelanguage.googleapis.com/v1beta/models/{cfg['model']}:generateContent",
        body, {"x-goog-api-key": cfg["api_key"]}, timeout=600)
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError) as e:
        raise llm.LLMError(f"Gemini TTS 응답 형식 오류: {str(data)[:200]}") from e
    chunks, rate = [], 24000
    for p in parts:
        inline = p.get("inlineData")
        if not inline:
            continue
        chunks.append(base64.b64decode(inline["data"]))
        m = re.search(r"rate=(\d+)", inline.get("mimeType", ""))
        if m:
            rate = int(m.group(1))
    if not chunks:
        raise llm.LLMError(f"오디오가 반환되지 않았습니다: {str(data)[:200]}")
    return _pcm_to_wav(b"".join(chunks), rate)


def generate_audio(conn, keyword_id: int) -> str:
    """저장된 대본(podcast_md)을 합성해 data/podcasts/kw{id}.wav로 저장. 경로 반환."""
    kw = conn.execute("SELECT podcast_md FROM keywords WHERE id=?", (keyword_id,)).fetchone()
    if not kw or not (kw["podcast_md"] or "").strip():
        raise llm.LLMError("대본이 없습니다. 먼저 팟캐스트 대본을 생성하세요.")
    wav = synthesize(kw["podcast_md"])
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    p = audio_path(keyword_id)
    p.write_bytes(wav)
    return str(p)


def test_tts() -> str:
    """설정 검증용 초단문 합성. 성공 시 오디오 크기를 반환."""
    wav = synthesize(f"{_HOST}: 클리핑뉴스 연결 테스트입니다.\n{_GUEST}: 네, 잘 들립니다.")
    return f"오디오 {len(wav) / 1024:.0f}KB 생성됨"
