# -*- coding: utf-8 -*-
"""키워드·AI 개념 정리 → 교육 콘텐츠 썸네일 생성.

- 이미지: Google Gemini 이미지 생성 모델 — 설정은 config/thumbnail.yaml에 별도 관리
- 결과: data/thumbnails/kw{id}.png (연수 시스템 규격 266×155로 리사이즈·크롭)
"""
from __future__ import annotations

import base64
import io
import re

import yaml

from . import db, llm
from .export import _declutter

CONFIG_PATH = db.CONFIG_DIR / "thumbnail.yaml"
THUMB_DIR = db.ROOT / "data" / "thumbnails"

# 자동완성 제안용 — 최신 모델명은 설정 화면에서 직접 입력 가능
# (generateContent 방식 모델만 지원 — Imagen 계열(:predict)은 미지원)
IMAGE_MODELS = ["gemini-2.5-flash-image", "gemini-2.5-flash-image-preview"]

SIZE = (266, 155)  # 연수 시스템 썸네일 규격 (px)

DEFAULT_STYLE = ("플랫 벡터 일러스트, 금융·IT 교육 콘텐츠에 어울리는 신뢰감 있는 파란색 계열 팔레트, "
                 "주제를 은유하는 상징적 오브젝트 1~2개 중심의 미니멀 구도, 깔끔한 단색 배경")


def load_config() -> dict:
    cfg = {}
    if CONFIG_PATH.exists():
        cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    return {
        "api_key": cfg.get("api_key") or "",
        "model": cfg.get("model") or IMAGE_MODELS[0],
        "style": cfg.get("style") or DEFAULT_STYLE,
    }


def save_config(api_key: str, model: str, style: str) -> None:
    CONFIG_PATH.write_text(
        "# 썸네일 생성 설정 — 웹 '설정' 화면에서 관리 (API 키가 저장되므로 이 파일은 공유·커밋 금지)\n"
        + yaml.safe_dump(
            {"api_key": api_key, "model": model, "style": style},
            allow_unicode=True, sort_keys=False),
        encoding="utf-8")


def ready() -> bool:
    return bool(load_config()["api_key"])


def thumb_path(keyword_id: int):
    return THUMB_DIR / f"kw{keyword_id}.png"


# ── 프롬프트 구성 ────────────────────────────────────────────────

def _concept_gist(concept_md: str, limit: int = 400) -> str:
    """개념 정리에서 제목·인용·근거 목록을 걷어내고 본문 앞부분만 발췌."""
    body = re.split(r"^## 근거 자료\s*$", concept_md or "", flags=re.M)[0]
    lines = [_declutter(ln) for ln in body.splitlines()
             if ln.strip() and not ln.strip().startswith("#")]
    return " ".join(lines)[:limit]


def build_prompt(term: str, category: str, concept_md: str, style: str) -> str:
    gist = _concept_gist(concept_md)
    parts = [
        "금융회사 임직원 연수(교육) 콘텐츠의 대표 썸네일 이미지를 생성해주세요.",
        f"주제 키워드: {term}" + (f" (분류: {category})" if category else ""),
    ]
    if gist:
        parts.append(f"주제 핵심 내용: {gist}")
    parts += [
        f"스타일: {style}",
        "요구사항: 16:9 가로 구도, 이미지 안에 글자·텍스트·숫자·로고·워터마크를 절대 넣지 말 것, "
        "사람 얼굴 클로즈업 지양, 작게 축소(266×155)해도 형태가 또렷하게 보이는 단순한 구성.",
    ]
    return "\n".join(parts)


# ── 이미지 생성 (Gemini) ─────────────────────────────────────────

def _fit_thumbnail(img_bytes: bytes) -> bytes:
    """생성 이미지를 266×155에 맞춰 리사이즈 후 중앙 크롭."""
    try:
        from PIL import Image
    except ImportError as e:
        raise llm.LLMError("Pillow 패키지가 없습니다: pip install pillow") from e
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    tw, th = SIZE
    scale = max(tw / im.width, th / im.height)
    im = im.resize((round(im.width * scale), round(im.height * scale)), Image.LANCZOS)
    left, top = (im.width - tw) // 2, (im.height - th) // 2
    im = im.crop((left, top, left + tw, top + th))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def synthesize(prompt: str) -> bytes:
    """프롬프트로 이미지를 생성해 266×155 PNG 바이트를 반환."""
    cfg = load_config()
    if not cfg["api_key"]:
        raise llm.LLMError("썸네일 생성이 설정되지 않았습니다. '설정' 화면에서 Gemini API 키를 등록하세요.")
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"imageConfig": {"aspectRatio": "16:9"}},
    }
    data = llm._post_json(
        f"https://generativelanguage.googleapis.com/v1beta/models/{cfg['model']}:generateContent",
        body, {"x-goog-api-key": cfg["api_key"]}, timeout=300)
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError) as e:
        raise llm.LLMError(f"Gemini 이미지 응답 형식 오류: {str(data)[:200]}") from e
    for p in parts:
        inline = p.get("inlineData")
        if inline and inline.get("mimeType", "").startswith("image/"):
            return _fit_thumbnail(base64.b64decode(inline["data"]))
    raise llm.LLMError(f"이미지가 반환되지 않았습니다: {str(data)[:200]}")


def generate(conn, keyword_id: int) -> str:
    """키워드·개념 정리 기반 썸네일 생성 → data/thumbnails/kw{id}.png 저장. 경로 반환."""
    kw = conn.execute("SELECT * FROM keywords WHERE id=?", (keyword_id,)).fetchone()
    if not kw:
        raise llm.LLMError("키워드를 찾을 수 없습니다.")
    cfg = load_config()
    prompt = build_prompt(kw["term"], kw["category"] or "", kw["concept_md"] or "", cfg["style"])
    png = synthesize(prompt)
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    p = thumb_path(keyword_id)
    p.write_bytes(png)
    conn.execute("UPDATE keywords SET thumb_updated=?, thumb_model=? WHERE id=?",
                 (db.utcnow(), f"gemini/{cfg['model']}", keyword_id))
    conn.commit()
    return str(p)


def test_gen() -> str:
    """설정 검증용 소형 생성. 성공 시 이미지 크기를 반환."""
    png = synthesize("파란색 원과 막대그래프가 있는 미니멀 플랫 아이콘. 글자 없이.")
    return f"이미지 {len(png) / 1024:.0f}KB (266×155) 생성됨"
