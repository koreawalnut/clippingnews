# -*- coding: utf-8 -*-
"""AI 개념 정리 → 쇼츠(세로형 짧은 영상) 생성.

- 요약·장면 프롬프트: 설정된 LLM(config/llm.yaml)으로 개념 정리에서 핵심만 추려
  8초 단위 여러 장면(N_SCENES)의 영상 생성 프롬프트로 각색
- 영상: Google Veo(예: veo-3.1-lite-generate-preview, 1회 호출당 최대 8초)로 장면별 클립을
  생성한 뒤 ffmpeg로 이어붙여 하나의 쇼츠로 합성 — 설정은 config/shorts.yaml에 별도 관리
- 결과: keywords.shorts_brief(요약+장면 프롬프트 JSON) + data/shorts/kw{id}.mp4
- 전제: ffmpeg가 PATH에 설치되어 있어야 합성이 가능(영상 생성 자체엔 불필요)
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

from . import db, jobs, llm, podcast
from .export import _declutter

CONFIG_PATH = db.CONFIG_DIR / "shorts.yaml"
SHORTS_DIR = db.ROOT / "data" / "shorts"
# 장면별 생성 클립 임시 보관 — 중간에 실패해도 다음 시도에서 이어서 진행하기 위함
PARTS_DIR = SHORTS_DIR / "parts"

# 자동완성 제안용 — 최신 모델명은 설정 화면에서 직접 입력 가능
VIDEO_MODELS = ["veo-3.1-lite-generate-preview", "veo-3.1-generate-preview"]

N_SCENES = 4           # 훅(1) → 개념(2·3) → 시사점(4), 각 8초 → 약 32초
SCENE_SECONDS = 8      # Veo 1회 생성 최대 길이 — 이 값 자체를 늘릴 수는 없어 장면을 나눠 이어붙인다
POLL_INTERVAL = 10      # 영상 생성 상태 확인 주기(초)
POLL_TIMEOUT = 360      # 장면 1개당 최대 대기(초)
MAX_ATTEMPTS = 3        # 일시적 오류(모델 과부하 등) 시 장면당 재시도 횟수
RETRY_WAIT = 45         # 재시도 대기(초) — 시도할수록 배수로 늘어난다

# Veo가 일시적으로 붐빌 때 내는 오류들 — 잠시 뒤 재시도하면 대개 성공한다
_TRANSIENT_RE = re.compile(
    r"high demand|try again later|UNAVAILABLE|RESOURCE_EXHAUSTED|INTERNAL"
    r"|'code':\s*(?:14|8|13|429|503)|HTTP (?:429|500|503)", re.I)


def _is_transient(msg: str) -> bool:
    return bool(_TRANSIENT_RE.search(msg))

# 화면 비율 — 연수 시스템·PC 시청이 기본이라 가로(16:9)를 기본값으로 둔다
ASPECTS = [("16:9", "16:9 가로 (기본 — PC·교육 시스템에서 보기 편함)"),
           ("9:16", "9:16 세로 (유튜브 쇼츠·릴스용)")]

# 개념의 '흐름'을 눈에 보이게 설명하는 데는 실사보다 모션그래픽이 훨씬 효과적이다.
# (실사 시네마틱은 예쁘지만 주제와 무관한 스카이라인·황금빛 장면으로 흐르기 쉽다)
# 2D 플랫 모션그래픽으로 고정 — 입체 렌더는 쓰지 않는다.
DEFAULT_STYLE = ("깔끔한 2D 플랫 모션그래픽 인포그래픽 설명 영상. 입체(3D) 렌더가 아닌 평면 벡터 일러스트로, "
                 "배경 위에서 주제 고유의 상징 아이콘·도식·픽토그램이 부드럽게 움직이며 관계와 흐름을 보여주는 "
                 "스타일. 딥블루 배경에 골드·화이트 포인트, 굵고 단순한 형태와 넉넉한 여백, 절제된 모션. "
                 "금융·IT 교육 콘텐츠에 어울리는 깔끔하고 신뢰감 있는 톤")


# 지난 버전의 기본 스타일 — 설정 화면에서 '저장'을 누른 적이 있으면 이 값이 파일에 굳어 있어
# 새 기본값이 적용되지 않는다. 손대지 않은 옛 기본값은 새 기본값으로 승계한다.
_LEGACY_DEFAULT_STYLES = (
    # 직전 '2D/3D 자유' 기본값
    "깔끔한 모션그래픽 인포그래픽 설명 영상. 2D 플랫 일러스트든 가벼운 3D든, 개념을 또렷하게 "
    "전달하는 표현이면 된다. 배경 위에서 주제 고유의 상징 오브젝트와 아이콘·도식이 "
    "부드럽게 움직이며 관계와 흐름을 보여주는 스타일. 딥블루 배경에 골드·화이트 포인트, "
    "여백이 넉넉한 구도와 절제된 모션. 금융·IT 교육 콘텐츠에 어울리는 깔끔하고 신뢰감 있는 톤",
    "3D 모션그래픽 인포그래픽 설명 영상. 깔끔한 스튜디오 배경 위에서 상징 오브젝트"
    "(증서·코인·화폐 다발·지도·화살표·아이콘)가 또렷하게 움직이며 흐름을 보여주는 스타일. "
    "딥블루 배경에 골드·화이트 포인트, 부드러운 스튜디오 조명과 얕은 심도, "
    "매끄럽고 절제된 카메라 무빙. 금융·IT 교육 콘텐츠에 어울리는 깔끔하고 신뢰감 있는 톤",
    "고급 다큐멘터리풍 실사 시네마틱 영상. 35mm 아나모픽 렌즈감과 얕은 심도, "
    "차갑고 깊은 블루-틸 배경에 따뜻한 앰버 하이라이트가 대비되는 색보정, "
    "볼류메트릭 조명과 은은한 필름 그레인, 느리고 묵직한 카메라 무빙. "
    "금융·IT 교육 콘텐츠에 어울리는 전문적이고 신뢰감 있는 분위기",
    "실사 느낌의 시네마틱 영상, 금융·IT 교육 콘텐츠에 어울리는 차분하고 신뢰감 있는 톤, "
    "부드러운 카메라 무빙, 밝은 자연광, 통일된 색감",
)


def _normalize(text: str) -> str:
    return " ".join((text or "").split())


def load_config() -> dict:
    cfg = {}
    if CONFIG_PATH.exists():
        cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    aspect = cfg.get("aspect") or ASPECTS[0][0]
    style = cfg.get("style") or ""
    if _normalize(style) in {_normalize(s) for s in _LEGACY_DEFAULT_STYLES}:
        style = ""  # 옛 기본값 그대로면 새 기본값을 쓴다
    return {
        "api_key": cfg.get("api_key") or "",
        "model": cfg.get("model") or VIDEO_MODELS[0],
        "style": style or DEFAULT_STYLE,
        "aspect": aspect if aspect in dict(ASPECTS) else ASPECTS[0][0],
        # 내레이션은 Veo 자체 음성 대신 Gemini TTS로 우리 대본을 읽혀 입힌다
        # (장면마다 목소리가 바뀌지 않고, 한국어 발음·대본이 정확)
        "narration": cfg.get("narration", True),
        "voice": cfg.get("voice") or "Charon",
    }


def save_config(api_key: str, model: str, style: str, aspect: str = "16:9",
                narration: bool = True, voice: str = "Charon") -> None:
    CONFIG_PATH.write_text(
        "# 쇼츠 영상 생성 설정 — 웹 '설정' 화면에서 관리 (API 키가 저장되므로 이 파일은 공유·커밋 금지)\n"
        + yaml.safe_dump(
            {"api_key": api_key, "model": model, "style": style, "aspect": aspect,
             "narration": narration, "voice": voice},
            allow_unicode=True, sort_keys=False),
        encoding="utf-8")


def ready() -> bool:
    return bool(load_config()["api_key"])


def video_path(keyword_id: int) -> Path:
    return SHORTS_DIR / f"kw{keyword_id}.mp4"


def done_parts(keyword_id: int) -> int:
    """실패한 작업이 남긴, 이어받을 수 있는 장면 클립 수 (완성되면 0)."""
    if not PARTS_DIR.exists():
        return 0
    return sum(1 for p in PARTS_DIR.glob(f"kw{keyword_id}-s*.mp4") if p.stat().st_size > 0)


# ── 브리프(요약 + 장면별 콘티) 생성 (설정된 LLM 사용) ─────────────

# 출력 형식 블록 — 장면 수(N_SCENES)에 맞춰 자동 생성
_OUTPUT_FORMAT = "\n".join(
    f"장면{i}-연출: (English prompt)\n장면{i}-내레이션: (한국어)\n장면{i}-자막: (한국어)"
    for i in range(1, N_SCENES + 1))

_BRIEF_SYSTEM = f"""당신은 금융·IT 개념을 눈으로 이해시키는 설명형 영상의 감독 겸 작가입니다.
주어진 '개념 정리'를 근거로 각 {SCENE_SECONDS}초짜리 {N_SCENES}개 씬의 콘티를 만드세요.

[씬 구성 — {N_SCENES}개 씬이 하나의 흐름: 훅 → 개념 → 개념 → 시사점]
- 씬1 훅: 최근 실제로 벌어진 사건·수치를 제시하고, 왜 지금 주목해야 하는지 궁금증을 만든다.
- 씬2 개념(1): 이 주제의 정의와 작동 원리·구조를 밀도 있게 설명한다. 여기부터 영상의 알맹이다.
- 씬3 개념(2): 씬2에서 이어, 한 단계 더 들어간 핵심(세부 구조·메커니즘·핵심 변수·오해하기 쉬운 점)을
  전달한다. 씬2와 같은 말을 반복하지 말고 반드시 새로운 내용을 더한다.
- 씬4 시사점: 그래서 금융·산업에 무엇이 어떻게 달라지는지 구체적으로 닫는다(막연한 마무리 금지).
- 씬2·씬3을 합쳐 비전문가는 모르는 핵심 포인트가 최소 3개는 담기게 한다.

[가장 중요 — 영상은 반드시 '그 키워드의 내용'을 그려야 한다]
분위기만 그럴듯한 화면(도시 야경, 빛기둥, 흐르는 데이터 입자 등)은 주제와 무관해 실패한 영상이다.
개념 정리에 나온 **주체·대상·이동 방향·교환 구조**를 화면에서 눈에 보이는 물체의 움직임으로 옮겨라.
매 씬마다 "무엇이 / 어디서 어디로 / 어떻게 바뀌며 움직이는가"가 분명해야 한다.

[연출 프롬프트는 아래 3단계로 '그 키워드에서' 직접 도출한다]
1) 이 씬이 설명할 핵심 동작을 하나 고른다.
   (이동한다 / 변환된다 / 여러 개가 하나로 모인다 / 관문을 통과하며 걸러진다 /
    층층이 쌓인다 / 서로 맞물려 돌아간다 / 급격히 커지거나 꺾인다 …)
2) 그 동작의 주체·대상을 **이 키워드에서만 나올 법한 고유 사물**로 정한다. 이것이 화면의 주인공이다.
   개념 정리에 등장한 기술·제품·설비·서류·조직 등 구체적 명사를 우선 쓴다.
   지도·화살표·동전·그래프 같은 범용 도식은 보조 요소로만 쓰고, 그것들만으로 화면을 채우지 않는다.
   (예: 반도체 주제라면 웨이퍼·적층 칩·서버랙이 주인공이지 지도가 주인공이 아니다)
3) 여기에 배경·카메라(샷·움직임)·조명·색감·속도감을 붙여 한 문단의 영어 프롬프트로 쓴다.

  나쁜 예: "An abstract visualization of financial concepts, glowing particles, blue tones,
  cinematic city skyline at night." (무엇을 설명하는지 알 수 없음)

[템플릿 복제 금지 — 반드시 지킬 것]
- 다른 주제에서 쓰던 구성을 소재만 바꿔 재사용하지 않는다.
  특히 '한쪽에 한국 지도, 반대쪽에 미국 지도를 놓고 무언가가 바다를 건너가 돈으로 바뀐다'는 구성은
  국가 간 자금 이동이 이 키워드의 핵심일 때만 쓸 수 있다. 그 외 주제에는 절대 쓰지 않는다.
- {N_SCENES}개 씬은 서로 다른 소재와 구도를 쓴다(같은 장면의 변주가 되지 않게).

- 각 씬은 {SCENE_SECONDS}초 안에 끊김 없이 이어지는 하나의 연속 동작으로 묘사한다(컷 전환 금지).
- {N_SCENES}개 씬의 배경·색감·조명·질감 키워드는 동일하게 유지해 한 편의 영상처럼 보이게 한다.

[반드시 배제]
- 화면 안의 글자·숫자·로고·자막·UI — AI가 문자를 뭉개 그려서 품질을 크게 떨어뜨린다.
  자막은 나중에 편집으로 얹으므로, 매 연출 프롬프트 끝에 다음을 그대로 덧붙인다:
  "no text, no numbers, no logos, no subtitles, no UI overlays, no spoken dialogue"
- 실존 인물·특정 기업·브랜드 지목, 사람 얼굴 클로즈업

[내레이션 — 실제 성우가 읽을 대본]
- 분량: 씬당 한국어 50~70자(공백 포함, 최대 80자). 보통 2문장으로, 뉴스 앵커가 {SCENE_SECONDS}초에
  자연스럽게 읽는 정보량이다. 짧은 한 줄로 때우지 말고 핵심 내용을 충분히 담는다.
- 내용 밀도: 누구나 아는 뻔한 말·수식어·감탄으로 채우지 않는다. 개념 정리에서 뽑은 구체적 사실
  (수치·구조·원리·주체·인과)을 최대한 담는다. 한 문장이 하나의 정보를 나르게 한다.
- 모든 문장은 반드시 '~합니다 / ~입니다 / ~했습니다 / ~됩니다' 같은 평서형 종결로만 끝낸다.
- 다음 종결어미는 어떤 단어와 결합하든 절대 사용 금지(시청자에게 권유·명령하지 않는다):
  '-십시오', '-하세요', '-해보세요', '-합시다', '-하시기 바랍니다', '-해야 합니다'
  (금지 예: "메인 플레이어가 되십시오", "지금 시작하십시오", "주목하세요")
- 홍보 문구 금지: '본 과정', '연수', '커리큘럼', '마스터', '전문가의 길' 등 강의 판매성 표현을 넣지 않는다.
  이 영상의 목적은 이슈와 개념의 전달이지 과정 홍보가 아니다.
- 씬1은 최근 사건을 구체적으로(수치·규모·시점) 짚고, 씬2·씬3은 작동 원리·구조를 단계적으로 밀도 있게,
  씬4는 '그래서 무엇이 달라지는가'를 관찰자 시점의 평서문으로 구체적으로 닫는다.
  (나쁜 예: "이제 ADR로 세계 시장의 메인 플레이어가 되십시오."
   좋은 예: "원주를 국내에 예탁하고 해외에서 거래되므로, 환율과 시차가 가격에 그대로 반영됩니다.")
- 같은 말을 반복하지 않는다.

[자막]
- 화면에 얹을 한국어 핵심 문구(한 줄 12자 내외, 최대 2줄). 내레이션을 그대로 옮기지 말고 압축한다.

[출력 형식] — 아래 형식만, 다른 설명·머리말 없이. 장면은 1부터 {N_SCENES}까지 모두 채운다:
요약: (이 쇼츠 한 줄 요약, 한국어 30자 이내)
{_OUTPUT_FORMAT}"""

_SUMMARY_RE = re.compile(r"^요약\s*[:：]\s*(.+)$", re.M)
_FIELD_RE = re.compile(r"^장면\s*(\d)\s*[-–]\s*(연출|내레이션|자막)\s*[:：]\s*(.+)$", re.M)
# 구버전(장면N: 프롬프트) 브리프도 계속 재생성할 수 있게 함께 인식
_LEGACY_SCENE_RE = re.compile(r"^장면\s*(\d)\s*[:：]\s*(.+)$", re.M)
_FIELD_KEY = {"연출": "visual", "내레이션": "narration", "자막": "caption"}

# 프롬프트 지시만으로는 매번 지켜지지 않아(모델이 다른 어미로 우회) 결과를 직접 검사한다.
# 명령·권유형 종결어미와 강의 판매성 표현을 잡아낸다.
_ADCOPY_RE = re.compile(
    r"십시오|십시요"           # -하십시오/-되십시오 …
    r"|[가-힣]세요"            # -하세요/-보세요/-주세요 …
    r"|[합봅갑줍씁듭옵잡놉]시다"      # -합시다/-봅시다/-살펴봅시다 … (청유형)
    r"|하시기\s*바랍니다"
    r"|본\s*과정|본\s*연수|커리큘럼|마스터하|전문가의\s*길")


def _adcopy_hits(scenes: list[dict]) -> list[str]:
    """내레이션·자막에 남은 홍보성·명령형 문장을 찾아 돌려준다."""
    hits = []
    for s in scenes:
        for field in ("narration", "caption"):
            text = (s.get(field) or "") if isinstance(s, dict) else ""
            if text and _ADCOPY_RE.search(text):
                hits.append(text)
    return hits


# 예시로 보여준 구성을 소재만 바꿔 베끼는 일이 잦아(few-shot 복제) 결과를 직접 검사한다.
# '한국 지도 ↔ 미국 지도 + 바다를 건너 돈으로 변환'은 국가 간 자금 이동 주제가 아니면 오답이다.
_TEMPLATE_RE = re.compile(
    r"map of (south )?korea|korean peninsula.{0,40}(map|silhouette)"
    r"|across the (ocean|pacific)|transforms? into (a )?(stack|stacks|pile)s? of "
    r"(gold|us dollar|dollar)", re.I)
# 이 낱말이 개념 정리에 있으면 국가 간 자금·거래가 실제 주제이므로 위 구성이 정당하다
_CROSSBORDER_RE = re.compile(
    r"해외|국외|글로벌|국가\s*간|국경|미국|달러|환율|외화|외국인|수출|수입|상장|예탁|송금|자본\s*유출입")


def _template_hits(scenes: list[dict], concept: str) -> list[int]:
    """주제와 무관한데 '지도+대양 횡단+달러 변환' 템플릿을 재사용한 씬 번호."""
    if _CROSSBORDER_RE.search(concept or ""):
        return []   # 국가 간 자금 이동이 실제 주제면 정당한 연출
    return [i for i, s in enumerate(scenes, 1)
            if isinstance(s, dict) and _TEMPLATE_RE.search(s.get("visual") or "")]


_REWRITE_SYSTEM = """당신은 영상 내레이션 문장을 다듬는 한국어 카피 에디터입니다.
주어진 문장들에서 시청자에게 권유·명령하는 종결('-십시오', '-하세요', '-합시다', '-하시기 바랍니다')과
강의 판매성 표현('본 과정', '연수', '커리큘럼', '마스터', '전문가의 길')을 없애고,
관찰자 시점의 담담한 평서형('~합니다/~입니다/~됩니다')으로 고쳐 쓰세요.

원칙:
- 의미와 정보(수치·사건·개념)는 그대로 유지한다
- 길이는 원문과 비슷하게 유지한다(짧은 자막 문구는 짧게, 긴 내레이션은 긴 대로)
- 새로운 사실을 지어내지 않는다

출력 형식(설명 없이, 입력된 순서대로 한 줄에 하나씩):
1. (고친 문장)
2. (고친 문장)"""

_NUMBERED_RE = re.compile(r"^\s*(\d+)\s*[.)]\s*(.+)$", re.M)


def _strip_adcopy(scenes: list[dict]) -> list[dict]:
    """홍보성·명령형 문장이 남아 있으면 LLM으로 한 번 더 다듬는다.
    재작성이 실패하거나 여전히 문제면 원문을 그대로 둔다(생성 자체를 막지는 않는다)."""
    hits = _adcopy_hits(scenes)
    if not hits:
        return scenes
    jobs.set_progress("내레이션 문구 다듬는 중… (홍보성 표현 제거)")
    try:
        out = llm.complete("\n".join(f"{i}. {t}" for i, t in enumerate(hits, 1)),
                           _REWRITE_SYSTEM, max_tokens=1024)
    except llm.LLMError as e:
        print(f"[shorts] 문구 다듬기 건너뜀: {e}")
        return scenes
    fixed = {int(m.group(1)): m.group(2).strip() for m in _NUMBERED_RE.finditer(out.replace("**", ""))}
    mapping = {orig: fixed[i] for i, orig in enumerate(hits, 1)
               if fixed.get(i) and not _ADCOPY_RE.search(fixed[i])}
    for s in scenes:
        for field in ("narration", "caption"):
            if isinstance(s, dict) and s.get(field) in mapping:
                s[field] = mapping[s[field]]
    return scenes


def _parse_brief(out: str, fallback_summary: str) -> tuple[str, list[dict]]:
    """LLM 출력 → (요약, [{visual, narration, caption}, …]). 형식이 어긋나면 LLMError."""
    text = out.replace("**", "")
    parsed: dict[int, dict] = {}
    for m in _FIELD_RE.finditer(text):
        parsed.setdefault(int(m.group(1)), {})[_FIELD_KEY[m.group(2)]] = m.group(3).strip()
    # 연출 프롬프트가 없으면 구형식(장면N: 프롬프트)으로 재시도
    if not all(parsed.get(i, {}).get("visual") for i in range(1, N_SCENES + 1)):
        for m in _LEGACY_SCENE_RE.finditer(text):
            parsed.setdefault(int(m.group(1)), {}).setdefault("visual", m.group(2).strip())
    missing = [i for i in range(1, N_SCENES + 1) if not parsed.get(i, {}).get("visual")]
    if missing:
        raise llm.LLMError(f"장면 {missing} 연출 프롬프트를 인식하지 못했습니다. 다시 시도하세요.")
    summary_m = _SUMMARY_RE.search(text)
    return (summary_m.group(1).strip() if summary_m else fallback_summary,
            [{"visual": parsed[i]["visual"],
              "narration": parsed[i].get("narration", ""),
              "caption": parsed[i].get("caption", "")}
             for i in range(1, N_SCENES + 1)])


def _concept_gist(concept_md: str, limit: int = 1200) -> str:
    """개념 정리에서 근거 자료 목록을 떼고 인용 링크를 정리해 브리핑 재료로 만든다."""
    body = re.split(r"^## 근거 자료\s*$", concept_md or "", flags=re.M)[0]
    lines = [_declutter(ln) for ln in body.splitlines() if ln.strip()]
    return "\n".join(lines)[:limit]


def build_brief(conn, keyword_id: int) -> dict:
    """개념 정리 기반 쇼츠 요약 + 장면별 영상 프롬프트 생성 → keywords.shorts_brief(JSON) 저장."""
    kw = conn.execute("SELECT * FROM keywords WHERE id=?", (keyword_id,)).fetchone()
    if not kw:
        raise llm.LLMError("키워드를 찾을 수 없습니다.")
    concept = kw["concept_md"] or ""
    if not concept.strip():
        raise llm.LLMError("AI 개념 정리가 없습니다. 먼저 개념 정리를 생성하세요.")

    cfg = load_config()
    frame = ("가로(16:9) 화면이므로 좌우로 넓은 구도를 쓴다(좌↔우 이동·양쪽 대비 배치에 유리)."
             if cfg["aspect"] == "16:9" else
             "세로(9:16) 화면이므로 수직 구도를 쓴다(위↔아래 이동·중앙 배치 우선).")
    prompt = (f"키워드: {kw['term']}\n분류: {kw['category'] or '미분류'}\n"
              f"영상 스타일 지시: {cfg['style']}\n화면 비율: {frame}\n\n"
              f"개념 정리 문서:\n{_concept_gist(concept)}")
    jobs.set_progress("핵심 요약·장면 콘티 작성 중… (LLM)")
    out = llm.complete(prompt, _BRIEF_SYSTEM, max_tokens=3072)
    summary, scenes = _parse_brief(out, kw["term"])

    # 다른 주제의 예시 구성을 베껴 왔으면 한 번 더 요청한다(소재만 바꾼 재탕 방지)
    bad = _template_hits(scenes, concept)
    if bad:
        jobs.set_progress(f"장면 {bad}이 주제와 맞지 않아 다시 구상 중…")
        retry = (prompt + "\n\n[다시 작성 지시]\n"
                 f"직전 시안의 장면 {bad}이 이 키워드와 무관한 '한국 지도↔미국 지도, 바다를 건너 "
                 "달러로 변환'하는 구성이었습니다. 이 주제의 핵심은 국가 간 자금 이동이 아닙니다.\n"
                 f"'{kw['term']}'에서만 나올 법한 고유 사물(개념 정리에 등장한 기술·제품·설비·조직 등)을 "
                 "화면의 주인공으로 삼아 전혀 다른 구성으로 다시 작성하세요. "
                 "지도·대양·화폐 다발은 쓰지 마세요.")
        try:
            out2 = llm.complete(retry, _BRIEF_SYSTEM, max_tokens=3072)
            summary2, scenes2 = _parse_brief(out2, kw["term"])
            if not _template_hits(scenes2, concept):
                summary, scenes = summary2, scenes2
        except llm.LLMError as e:
            print(f"[shorts] 콘티 재구상 건너뜀: {e}")

    brief = {"summary": summary, "scenes": _strip_adcopy(scenes)}

    llm_cfg = llm.load_config()
    model = llm_cfg["model"] or llm.DEFAULT_MODELS.get(llm_cfg["provider"], "")
    conn.execute(
        "UPDATE keywords SET shorts_brief=?, shorts_updated=?, shorts_model=? WHERE id=?",
        (json.dumps(brief, ensure_ascii=False), db.utcnow(), f"{llm_cfg['provider']}/{model}", keyword_id))
    conn.commit()
    return brief


# ── 영상 생성 (Google Veo, 장면당 최대 8초) ──────────────────────

def _request(method: str, url: str, body: dict | None, api_key: str, timeout: int) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise llm.LLMError(f"Veo API 오류 HTTP {e.code}: {detail}") from e
    except Exception as e:
        raise llm.LLMError(f"Veo API 접속 실패: {type(e).__name__}: {e}") from e


def _generate_clip(prompt: str, cfg: dict, scene_label: str = "영상") -> bytes:
    """Veo에 장면 하나(최대 8초)를 요청하고 완료까지 폴링해 mp4 바이트를 반환.
    scene_label은 진행 상황 표시용(예: "장면 2/3")."""
    base = "https://generativelanguage.googleapis.com/v1beta"
    jobs.set_progress(f"{scene_label} 요청 전송 중…")
    # personGeneration 파라미터는 모델·API 버전에 따라 허용값이 달라 오류가 났던 적이 있어(예: "allow_adult"
    # 미지원) 아예 지정하지 않는다 — 브리프 프롬프트 자체가 "사람 등장 없음"을 이미 강제하고 있어 불필요.
    started = _request(
        "POST", f"{base}/models/{cfg['model']}:predictLongRunning",
        {"instances": [{"prompt": prompt}],
         "parameters": {"aspectRatio": cfg.get("aspect") or ASPECTS[0][0]}},
        cfg["api_key"], timeout=60)
    op_name = started.get("name")
    if not op_name:
        raise llm.LLMError(f"Veo 작업이 시작되지 않았습니다: {str(started)[:200]}")

    t0 = time.time()
    deadline = t0 + POLL_TIMEOUT
    op = started
    while not op.get("done"):
        if time.time() > deadline:
            raise llm.LLMError("영상 생성이 시간 내에 끝나지 않았습니다(장면 1개당 최대 6분 대기).")
        jobs.set_progress(f"{scene_label} 생성 대기 중… ({int(time.time() - t0)}초 경과)")
        time.sleep(POLL_INTERVAL)
        op = _request("GET", f"{base}/{op_name}", None, cfg["api_key"], timeout=30)

    if op.get("error"):
        raise llm.LLMError(f"Veo 생성 실패: {str(op['error'])[:200]}")
    try:
        samples = op["response"]["generateVideoResponse"]["generatedSamples"]
        video_uri = samples[0]["video"]["uri"]
    except (KeyError, IndexError) as e:
        raise llm.LLMError(f"Veo 응답 형식 오류: {str(op)[:200]}") from e

    jobs.set_progress(f"{scene_label} 다운로드 중…")
    req = urllib.request.Request(video_uri, headers={"x-goog-api-key": cfg["api_key"]})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    except Exception as e:
        raise llm.LLMError(f"영상 다운로드 실패: {type(e).__name__}: {e}") from e


# 장면 끝에 남기는 짧은 여백(초) — 내레이션이 다음 장면으로 바로 물리지 않게
NARRATION_TAIL = 0.35
MAX_TEMPO = 1.6   # 음정을 유지한 채 낼 수 있는 최대 배속 (그 이상은 부자연스러움)


def _fit_audio(pcm: bytes, rate: int, target_sec: float) -> bytes:
    """PCM(s16le mono)을 정확히 target_sec 길이로 맞춘다.
    - 길면: 음정을 유지한 채 최대 {MAX_TEMPO}배까지 빠르게(atempo) 압축, 그래도 넘치면 잘라낸다.
    - 짧으면: 뒤를 무음으로 채운다.
    이렇게 매 장면을 8초에 정확히 정렬해 뒤 장면과 어긋나거나 끝이 잘리는 것을 막는다."""
    target_bytes = int(rate * target_sec) * 2
    if len(pcm) > target_bytes:
        tempo = min(MAX_TEMPO, len(pcm) / target_bytes)  # 필요한 만큼만 빠르게
        try:
            r = subprocess.run(
                [_ffmpeg_bin(), "-y", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0",
                 "-filter:a", f"atempo={tempo:.3f}", "-f", "s16le", "pipe:1"],
                input=pcm, capture_output=True, timeout=60)
            if r.returncode == 0 and r.stdout:
                pcm = r.stdout
        except Exception as e:  # ffmpeg 실패해도 잘라서라도 정렬은 맞춘다
            print(f"[shorts] 내레이션 배속 조정 건너뜀: {e}")
    if len(pcm) >= target_bytes:
        return pcm[:target_bytes]
    return pcm + b"\x00\x00" * ((target_bytes - len(pcm)) // 2)


def _synth_narration(scenes: list[dict], cfg: dict) -> bytes | None:
    """씬별 내레이션을 Gemini TTS(단일 화자)로 읽혀 하나의 WAV로 잇는다.

    Veo 자체 음성을 쓰지 않는 이유: 8초 클립을 따로 만들기 때문에 장면마다 목소리가 바뀌고,
    우리가 쓴 한국어 대본이 아니라 모델이 임의로 말하며 한국어 발음도 불안정하다.
    각 씬 오디오를 {SCENE_SECONDS}초에 정확히 맞춰(길면 배속, 짧으면 무음 패딩) 장면 전환과 어긋나지 않게 한다.
    내레이션 텍스트가 하나도 없으면 None(무음 영상 유지)."""
    texts = [(s.get("narration") or "").strip() if isinstance(s, dict) else "" for s in scenes]
    if not any(texts):
        return None
    rate = 24000
    tail = b"\x00\x00" * int(rate * NARRATION_TAIL)  # 장면 끝 여백
    pcms = []
    for i, text in enumerate(texts, 1):
        if not text:
            pcms.append(b"\x00\x00" * (rate * SCENE_SECONDS))
            continue
        jobs.set_progress(f"내레이션 음성 합성 중… (씬 {i}/{len(texts)})")
        body = {
            "contents": [{"parts": [{"text":
                "다음 문장을 신뢰감 있는 뉴스 앵커 톤으로, 또렷하되 늘어지지 않게 "
                "자연스럽고 적당히 경쾌한 속도로 읽어주세요:\n" + text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": cfg.get("voice") or "Charon"}}},
            },
        }
        data = llm._post_json(
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{podcast.TTS_MODELS[0]}:generateContent",
            body, {"x-goog-api-key": cfg["api_key"]}, timeout=180)
        try:
            parts = data["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError) as e:
            raise llm.LLMError(f"내레이션 TTS 응답 형식 오류: {str(data)[:200]}") from e
        pcm = b""
        for p in parts:
            inline = p.get("inlineData")
            if inline:
                pcm += base64.b64decode(inline["data"])
                m = re.search(r"rate=(\d+)", inline.get("mimeType", ""))
                if m:
                    rate = int(m.group(1))
        if not pcm:
            raise llm.LLMError(f"내레이션 오디오가 반환되지 않았습니다: {str(data)[:200]}")
        # 내레이션을 (장면 길이 − 끝 여백)에 정확히 맞추고, 남은 여백만큼 무음을 붙여 8초로 정렬
        pcms.append(_fit_audio(pcm, rate, SCENE_SECONDS - NARRATION_TAIL) + tail)
    return podcast._pcm_to_wav(b"".join(pcms), rate)


def _mux_narration(video: bytes, wav: bytes) -> bytes:
    """영상에 내레이션 오디오를 입힌다. Veo가 만든 환경음이 있으면 섞고(mix),
    없거나 실패하면 내레이션으로 대체한다."""
    ffmpeg = _ffmpeg_bin()
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        vp, ap, out = tdp / "v.mp4", tdp / "a.wav", tdp / "out.mp4"
        vp.write_bytes(video)
        ap.write_bytes(wav)
        mix = subprocess.run(
            [ffmpeg, "-y", "-i", str(vp), "-i", str(ap), "-filter_complex",
             "[0:a]volume=0.25[bg];[1:a]volume=1.6[nr];[bg][nr]amix=inputs=2:duration=first[a]",
             "-map", "0:v:0", "-map", "[a]", "-c:v", "copy", "-c:a", "aac",
             "-movflags", "+faststart", "-shortest", str(out)],
            capture_output=True, timeout=180)
        if mix.returncode != 0 or not out.exists() or out.stat().st_size == 0:
            rep = subprocess.run(  # 원본에 오디오 트랙이 없는 경우
                [ffmpeg, "-y", "-i", str(vp), "-i", str(ap),
                 "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
                 "-movflags", "+faststart", "-shortest", str(out)],
                capture_output=True, timeout=180)
            if rep.returncode != 0 or not out.exists():
                err = rep.stderr.decode("utf-8", "replace")[-300:]
                raise llm.LLMError(f"내레이션 입히기 실패(ffmpeg): {err}")
        return out.read_bytes()


def _ffmpeg_bin() -> str:
    """ffmpeg 실행 파일 경로를 찾는다.
    1순위: imageio-ffmpeg pip 패키지가 내려받아 둔 정적 바이너리(서버별 설치·PATH 등록 불필요)
    2순위: 시스템 PATH의 ffmpeg(이미 설치되어 있다면 그대로 활용)
    둘 다 없으면 설치 방법을 안내하는 오류를 낸다."""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise llm.LLMError(
        "영상을 이어붙일 ffmpeg를 찾을 수 없습니다. "
        "'pip install imageio-ffmpeg'로 설치(서버 PATH 설정 불필요, 권장)하거나 "
        "시스템에 ffmpeg를 설치(https://ffmpeg.org, PATH 등록)한 뒤 다시 시도하세요.")


def _concat_clips(clips: list[bytes]) -> bytes:
    """ffmpeg로 장면 클립들을 이어붙인다. 스트림 복사를 우선 시도하고,
    코덱·해상도 불일치로 실패하면 재인코딩으로 재시도한다."""
    ffmpeg = _ffmpeg_bin()
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        paths = []
        for i, clip in enumerate(clips):
            p = tdp / f"part{i}.mp4"
            p.write_bytes(clip)
            paths.append(p)
        listfile = tdp / "list.txt"
        listfile.write_text(
            "".join(f"file '{p.resolve().as_posix()}'\n" for p in paths), encoding="utf-8")
        out = tdp / "out.mp4"
        r = subprocess.run(
            [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(listfile), "-c", "copy", str(out)],
            capture_output=True, timeout=120)
        if r.returncode != 0 or not out.exists() or out.stat().st_size == 0:
            r2 = subprocess.run(
                [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(listfile),
                 "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(out)],
                capture_output=True, timeout=300)
            if r2.returncode != 0 or not out.exists():
                err = r2.stderr.decode("utf-8", "replace")[-300:]
                raise llm.LLMError(f"영상 합치기 실패(ffmpeg): {err}")
        return out.read_bytes()


def _part_path(keyword_id: int, idx: int, prompt: str) -> Path:
    """장면 클립 임시 파일 경로. 프롬프트 해시를 파일명에 넣어 대본이 바뀌면 자동으로 무효화된다."""
    h = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
    return PARTS_DIR / f"kw{keyword_id}-s{idx}-{h}.mp4"


def _generate_clip_resilient(prompt: str, cfg: dict, label: str) -> bytes:
    """일시적 오류(모델 과부하 등)는 잠시 기다렸다 자동 재시도한다."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return _generate_clip(prompt, cfg, scene_label=label)
        except llm.LLMError as e:
            if attempt >= MAX_ATTEMPTS or not _is_transient(str(e)):
                raise
            wait = RETRY_WAIT * attempt
            jobs.set_progress(f"{label} 일시적 오류 — {wait}초 후 재시도 ({attempt}/{MAX_ATTEMPTS - 1})")
            print(f"[shorts] {label} 재시도 {attempt}/{MAX_ATTEMPTS - 1}: {e}")
            time.sleep(wait)
    raise llm.LLMError("재시도 한도를 초과했습니다.")  # 도달하지 않음(방어적)


def generate_video(conn, keyword_id: int) -> str:
    """저장된 브리프(shorts_brief)의 장면 프롬프트로 영상 3편을 생성해 이어붙이고
    data/shorts/kw{id}.mp4로 저장. 경로 반환.

    장면 클립은 생성 즉시 data/shorts/parts에 저장하므로, 도중에 실패해도 다시 실행하면
    이미 만든 장면은 건너뛰고 남은 장면부터 이어서 진행한다(재생성 비용·시간 절약).
    최종 합성에 성공하면 임시 클립은 정리되어, 이후 '영상만 재생성'은 새로 촬영한다."""
    kw = conn.execute("SELECT shorts_brief FROM keywords WHERE id=?", (keyword_id,)).fetchone()
    if not kw or not (kw["shorts_brief"] or "").strip():
        raise llm.LLMError("생성된 장면 프롬프트가 없습니다. 먼저 쇼츠를 생성하세요.")
    cfg = load_config()
    if not cfg["api_key"]:
        raise llm.LLMError("쇼츠 생성이 설정되지 않았습니다. '설정' 화면에서 Gemini API 키를 등록하세요.")
    try:
        scenes = json.loads(kw["shorts_brief"])["scenes"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise llm.LLMError("저장된 프롬프트 형식이 손상되었습니다. 쇼츠를 다시 생성하세요.") from e

    # 신형은 {visual, narration, caption} 딕셔너리, 구형은 프롬프트 문자열
    visuals = [s["visual"] if isinstance(s, dict) else str(s) for s in scenes]
    PARTS_DIR.mkdir(parents=True, exist_ok=True)
    keep = {_part_path(keyword_id, i, v).name for i, v in enumerate(visuals, 1)}
    for stale in PARTS_DIR.glob(f"kw{keyword_id}-s*.mp4"):  # 대본이 바뀌어 무효해진 클립 정리
        if stale.name not in keep:
            stale.unlink(missing_ok=True)

    clips = []
    for i, v in enumerate(visuals, 1):
        label = f"장면 {i}/{len(visuals)}"
        part = _part_path(keyword_id, i, v)
        if part.exists() and part.stat().st_size > 0:
            jobs.set_progress(f"{label} 이전에 만든 영상 재사용")
            clips.append(part.read_bytes())
            continue
        clip = _generate_clip_resilient(v, cfg, label)
        part.write_bytes(clip)  # 뒤 장면이 실패해도 남도록 즉시 저장
        clips.append(clip)

    jobs.set_progress(f"영상 {len(clips)}편을 하나로 합치는 중… (ffmpeg)")
    video = _concat_clips(clips)
    if cfg.get("narration", True):
        # 내레이션 실패로 영상까지 버리지 않는다 — 무음 영상이라도 남긴다
        try:
            wav = _synth_narration(scenes, cfg)
            if wav:
                jobs.set_progress("내레이션을 영상에 입히는 중… (ffmpeg)")
                video = _mux_narration(video, wav)
        except llm.LLMError as e:
            print(f"[shorts] 내레이션 건너뜀: {e}")
    SHORTS_DIR.mkdir(parents=True, exist_ok=True)
    p = video_path(keyword_id)
    p.write_bytes(video)
    # 완성됐으므로 임시 클립 정리 — 다음 '영상만 재생성'은 새로 촬영한다
    for part in PARTS_DIR.glob(f"kw{keyword_id}-s*.mp4"):
        part.unlink(missing_ok=True)
    return str(p)


def test_gen() -> str:
    """설정 검증용 실제 영상 1편 생성(8초). Veo는 무료 핑 방식이 없어 최소 단위로 검증하며
    실제 과금·시간이 발생한다(보통 1~3분)."""
    cfg = load_config()
    if not cfg["api_key"]:
        raise llm.LLMError("쇼츠 생성이 설정되지 않았습니다. '설정' 화면에서 Gemini API 키를 등록하세요.")
    clip = _generate_clip(
        "A calm, minimal abstract animation of soft blue geometric shapes gently floating "
        "in slow motion, soft studio lighting, seamless loop feel, no text, no logos, no people.",
        cfg)
    return f"영상 {len(clip) / 1024:.0f}KB(8초) 생성됨"
