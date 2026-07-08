# ClippingNews — 금융·AI·IT 연수기획 지원 시스템

공신력 있는 뉴스·커뮤니티 소스에서 최신 소식을 수집하고, 키워드 트렌드를 집계해
연수(강의) 기획 → 목차 초안 → 강사 후보 관리까지 이어주는 로컬 웹 시스템.

플로우 검증 결과는 [docs/verification-report.md](docs/verification-report.md) 참조.

## 요구 플로우 ↔ 구현 매핑

| 요구 | 구현 |
|---|---|
| 1. 공신력 있는 소식 수집 | 검증된 30여 개 소스(금융위·한국은행·**금융감독원 보도자료 Open API**·**DART 보도자료** T1 ~ 언론·금융시장·부동산 ~ 커뮤니티 T4), `python -m app collect`. RSS 외에 비-RSS 소스도 어댑터로 수집(`kind: fss_bodo` = 금감원 Open API, `kind: dart_bodo` = DART 보도자료 목록 스크랩·개별기업 공시 제외) — 인증키는 웹 '설정'에서 등록 |
| 2. 키워드 도출 + LLM wiki | 도메인 용어사전(120+개, AI·금융시장·거시·은행·보험·규제) 매칭 + 후보 자동 발견(근거 기사 링크 제공) → `courseWiki/키워드/*.md` (Obsidian 연동). 웹 '카테고리' 화면에서 대분류(AI·기술 / 금융 디지털·혁신 / 금융시장·거시경제 / 규제·리스크·보안) → 카테고리 → 키워드 3단으로 조망(각 카테고리 = 연수 모듈 후보). 그룹 정의는 `config/categories.yaml`. 활성 키워드는 상세 화면에서 분류 수정, 목록에서 제외(→ 후보로 복귀) 가능. 웹 '관계 그래프' 화면에서 동시 언급 기반 키워드 네트워크를 인터랙티브(드래그·줌·호버 하이라이트, 노드 클릭 시 상세)로 탐색 |
| 3. 개념 정리·강의 목차·퀴즈 | **AI 개념 정리**: 웹 '설정'에서 LLM(Anthropic/OpenAI/Gemini/Ollama) 등록 → 키워드 상세에서 수집 기사 기반 개념 정리 자동 생성(정의·최근 동향·금융업 사례·규제·연수 시사점, 출처 표기). 결과는 화면 표시 + 위키 노트 "AI 개념 정리" 섹션에 반영. **연수 퀴즈**: 키워드 상세에서 이해도 점검용 4지선다 퀴즈(3/5/10문항) 자동 생성 — 개념 정리가 있으면 이를 근거로 재사용(추가 기사 요청 없음), 없으면 수집 기사로 출제. 목차 초안 생성(2/4/8시간) → `courseWiki/강의기획/`. 강의기획·리포트 문서는 위키링크를 쓰지 않고 그래프 필터로 제외 |
| 4. 강사 섭외 링크 수집 | **자동 발견 3경로**: ① RSS 요약 속 프로필성 링크("강사·연사·프로필·speaker" 앵커) ② 기사 요약의 실무자·전문가 언급 중 연락처(이메일/전화)가 함께 언급된 경우 ③ **T1 보도자료(공공누리) 원문 페이지 스캔** — 발제자·전문가(교수·연구위원)와 담당자(사무관)가 구조적으로 실려 있어 수확량이 가장 큼. 공통 규칙: 대표·원장·총재 등 고위직 제외, 기자 연락처 제외, **연락처 값 자체는 저장하지 않고** "이메일·원문 언급됨" 힌트 + 근거 기사 링크만 저장 → 웹 '강사 후보' 화면에서 검토·등록(키워드는 잡히면 자동 연결) |
| 5. 강의 초안 | 목차 초안 마크다운 자동 생성 후 Obsidian/Claude Code에서 상세화 |
| 6. 통계·트렌드 화면·리포트 | 대시보드(주간 트렌드·상위 키워드 차트) + 리포트 화면(인쇄/PDF·마크다운 저장) |
| 7. 웹 구성 | `python -m app serve` → http://127.0.0.1:8800 (로컬 전용) |

## 주요 웹 화면

- **대시보드** `/` — 주간 트렌드·상위 키워드 차트, 최신/공식 발표 기사, 후보 키워드(근거 링크 포함)
- **키워드** `/keywords` — 활성 키워드(30일 언급 순)와 후보 키워드. 목록이 길면 **'더 보기'로 나눠 로드**. 활성은 목록에서 제외(→후보 복귀), 후보는 근거 기사로 포함 판단·승인
- **키워드 상세** `/keyword/{id}` — 일별 추이, **AI 개념 정리**·**연수 퀴즈** 생성, 분류 수정, 목차 초안 생성, 연관 키워드, 강사 후보
- **카테고리** `/categories` — 대분류 → 카테고리 → 키워드 3단 조망(카테고리 = 연수 모듈 후보)
- **관계 그래프** `/graph` — 동시 언급 기반 키워드 네트워크(드래그·줌·호버 하이라이트, 노드 클릭 시 상세)
- **기사** `/articles` · **강사 후보** `/experts` · **소스** `/sources` · **리포트** `/report` · **설정** `/settings`(LLM·외부 API 키)

## 빠른 시작

```powershell
pip install feedparser fastapi "uvicorn[standard]" jinja2 pyyaml python-multipart anthropic markdown

python -m app run     # 수집 → 분석 → 후보발견 → 위키 갱신 (일괄)
python -m app serve   # 웹 대시보드 http://127.0.0.1:8800
```

개별 명령: `collect` `analyze [--all]` `discover` `wiki` `outline --term 스테이블코인 --hours 4` `report --days 7` `scan-experts --days 30`(기존 기사에서 강사 후보 소급 추출)

### 자동 수집 (Windows 작업 스케줄러)

`collect.ps1`을 하루 2~3회 실행하도록 등록:

```powershell
schtasks /create /tn ClippingNews /tr "powershell -NoProfile -ExecutionPolicy Bypass -File d:\workspace\vscode\clippingnews\collect.ps1" /sc daily /st 08:30
```

## 구조

```
config/sources.yaml        소스 레지스트리(RSS + 비-RSS 어댑터) — 웹 '소스' 화면에서 추가·삭제, 직접 편집 지원
config/terms.yaml          도메인 용어사전 (한/영 별칭) — 트렌드 집계의 기준
config/terms-custom.yaml   웹에서 승인한 후보 키워드 · 분류 오버라이드
config/terms-excluded.yaml 웹에서 제외한 키워드(사전 매칭에서 빼고 후보로 복귀)
config/categories.yaml     카테고리 대분류(그룹) 정의 — 승인·분류 드롭다운, 카테고리·그래프 색상의 단일 소스
config/llm.yaml            LLM 설정·API 키 — 웹 '설정'에서 관리, gitignore(공유 금지)
config/apikeys.yaml        외부 API 인증키(금감원 등) — 웹 '설정'에서 관리, gitignore(공유 금지)
app/                       수집기·분석기·위키생성·웹
data/clipping.db           SQLite (기사 메타데이터만 — 본문 미저장), gitignore
courseWiki/                Obsidian 볼트: 키워드/ 강의기획/ 리포트/ — 생성 노트는 gitignore(폴더 구조는 .gitkeep 유지)
docs/verification-report.md  플로우 검증 보고서 (소스 실측·법적 검토)
```

> **저장소 공유 시**: `.gitignore`가 수집 DB(`data/`)·API 키(`config/llm.yaml`·`apikeys.yaml`)·생성 노트(`courseWiki/`)를 커밋에서 제외합니다. 코드와 재현 가능한 설정만 공유됩니다.

## 운영 원칙 (법적 리스크 회피 — 검증 보고서 3절)

- **본문 미저장**: DB에는 제목·URL·발행일·RSS 제공 스니펫(300자)만 저장. 위키·리포트에는 항상 원문 링크 표기
- **개인정보 최소화**: 강사 후보는 공개 프로필 링크만. 연락처는 섭외 시 원본 페이지에서 직접 확인
- **예의 있는 수집**: RSS·공식 Open API(금감원)·공개 보도자료 목록만 대상으로 하고 기사 본문은 크롤링하지 않는다. 도메인당 요청 간격 유지, User-Agent 명시
- **링크 히스토리**: 소스 URL 변경·수집 성패가 `source_history`/`fetch_log`에 기록되고 '소스' 화면에 표시 (정부기관 개편 등으로 피드가 죽으면 ⚠ 표시)
- **저장소 공유 안전**: 수집 DB·API 키·생성 노트는 `.gitignore`로 커밋 제외 (위 '구조' 참조)

## Claude Code 활용 (심층 분석·교안 상세화)

API 키 없이 이 저장소에서 Claude Code에 바로 요청:

- **개념 정리 보강**: "courseWiki/키워드/스테이블코인.md 열어서 '개념 정리' 섹션을 최근 기사 링크 기반으로 채워줘" (manual 마커 사이 내용은 재생성 시 보존됨)
- **교안 상세화**: "courseWiki/강의기획/의 최신 목차 초안을 모듈별 강의교안으로 상세화해줘"
- **키워드 리서치**: "웹서치로 '토큰증권' 최신 규제 동향을 조사해서 위키 노트에 반영해줘"

## 확장 아이디어 (검증 보고서의 보류 항목)

- 과기정통부·개인정보보호위 신규 RSS URL 재조사 후 sources.yaml에 추가
- X(Twitter) 종량제 API 연동 (예산 확보 시)

> 금감원 보도자료(Open API)·DART 보도자료(목록 스크랩)는 도입 완료 — 위 '요구 플로우 1' 참조.
