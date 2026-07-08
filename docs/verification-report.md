# ClippingNews 플로우 검증 보고서

- 검증일: 2026-07-06
- 검증 방법: 후보 소스 34개 URL 실제 호출(HTTP 상태·피드 형식·항목 수·최신 기사 일자 확인), 공식 안내 페이지 확인, 정책 자료 웹 검색
- 결론: **7단계 플로우 전체 실행 가능. 단, 아래 3가지 설계 조정 필요**
  1. 금융감독원은 RSS 미제공 → 언론 피드로 대체 커버(2단계에서 HTML 파싱 검토)
  2. X(Twitter)는 2026-02부터 무료 API 폐지·종량 과금 → 기본 제외, HN·Reddit·GeekNews로 SNS급 최신성 확보
  3. 저작권·개인정보 리스크 회피를 위해 "본문 미저장·링크 중심" 원칙을 시스템 전체에 적용

---

## 1. 소스 검증 결과 (2026-07-06 실측)

### 채택 소스 (정상 작동 + 최신성 확인)

| 등급 | 분류 | 소스 | 피드 URL | 실측 결과 |
|---|---|---|---|---|
| T1 공식 | 정부 | 금융위원회 보도자료 | https://www.fsc.go.kr/about/fsc_bbs_rss/?fid=0111 | 당일 기사 수신 |
| T1 공식 | 정부 | 금융위원회 보도설명 | https://www.fsc.go.kr/about/fsc_bbs_rss/?fid=0112 | 당일 기사 수신 |
| T1 공식 | 중앙은행 | 한국은행 보도자료(전체) | https://www.bok.or.kr/portal/bbs/B0000552/news.rss?menuNo=200690 | 100건, 당일 기사 |
| T1 공식 | 중앙은행 | 한국은행 보도자료(통화정책) | https://www.bok.or.kr/portal/bbs/P0000559/news.rss?menuNo=200690 | 90건, 당일 기사 |
| T2 언론 | 경제 | 연합뉴스 경제 | https://www.yna.co.kr/rss/economy.xml | 120건, 당일 기사 |
| T2 언론 | 경제 | 매일경제 경제 | https://www.mk.co.kr/rss/30100041/ | 50건, 당일 기사 |
| T2 언론 | 경제 | 한국경제 경제 | https://www.hankyung.com/feed/economy | 50건, 당일 기사 |
| T2 언론 | IT | 전자신문 전체 | https://rss.etnews.com/Section901.xml | 당일 기사 |
| T2 언론 | 금융IT | 전자신문 금융 | https://rss.etnews.com/Section903.xml | 당일 기사 |
| T2 언론 | AI | AI타임스 | https://www.aitimes.com/rss/allArticle.xml | 50건, 전일 기사 |
| T2 언론 | IT | ZDNet Korea | https://feeds.feedburner.com/zdkorea | 30건, 당일 기사 |
| T2 언론 | 보안 | 보안뉴스 | https://www.boannews.com/media/news_rss.xml | 당일 기사 |
| T2 해외 | 핀테크 | Finextra | https://www.finextra.com/rss/headlines.aspx | 49건, 당일 기사 |
| T2 해외 | 기술 | MIT Technology Review | https://www.technologyreview.com/feed/ | 최신 기사 확인 |
| T3 학술 | AI | arXiv cs.AI | https://rss.arxiv.org/rss/cs.AI | 정상(주말 휴간) |
| T3 학술 | 금융공학 | arXiv q-fin.CP | https://rss.arxiv.org/rss/q-fin.CP | 정상 |
| T4 커뮤니티 | 글로벌 | Hacker News 프런트페이지 | https://hnrss.org/frontpage | 당일 항목 |
| T4 커뮤니티 | 국내 | GeekNews | https://feeds.feedburner.com/geeknews-feed | 50건, 당일 항목 |
| T4 커뮤니티 | 글로벌 | Reddit r/fintech | https://www.reddit.com/r/fintech/.rss | 당일 항목 (요청 간격 필수) |

등급 기준: T1 정부·공공기관 공식 발표 / T2 주요 언론·전문지 / T3 학술 / T4 커뮤니티(최신성 우수, 교차검증 필요)

### 제외/보류 소스와 사유

| 소스 | 사유 | 대안 |
|---|---|---|
| 금융감독원 | 신규 홈페이지에서 RSS 미제공(보도자료 페이지 실측 확인) | 금감원 발표는 연합뉴스·전자신문 금융면이 즉시 보도 → 언론 피드로 커버. 필요 시 2단계에서 보도자료 목록 HTML 파싱(공공누리 자료) 추가 |
| X(Twitter) | 2026-02-06부로 무료 티어 폐지, 종량 과금(읽기 $0.005/건) 전환. 신규 무료 접근 불가 | HN·Reddit·GeekNews가 실시간성 대체. 향후 예산 확보 시 종량제 연동 가능(수집기 구조상 소스 추가만 하면 됨) |
| LinkedIn | 공개 API 없음, 크롤링은 약관 위반 | 강사 후보는 "공개 프로필 링크 수동 저장" 방식으로 흡수 |
| VentureBeat AI | 피드가 2026-05 이후 갱신 정체 | MIT Tech Review·HN으로 커버 |
| 과기정통부·개인정보보호위 RSS | 구 URL 404 (홈페이지 개편) | 2단계에서 신규 URL 재조사 후 소스 등록(소스 관리 화면에서 추가만 하면 됨) |

## 2. SNS 최신성 소스 결론

- **X API**: 2026년 2월부터 pay-per-use 전환(읽기 건당 $0.005, 월 2백만 건 캡), 무료 티어는 신규 개발자에게 폐지됨. 참고: [Postproxy 정리](https://postproxy.dev/blog/x-api-pricing-2026/), [SocialCrawl 정리](https://www.socialcrawl.dev/blog/x-twitter-api-2026)
- **Reddit**: 공개 .rss 엔드포인트 정상 작동 실측. 단 짧은 간격 연속 호출 시 429(속도 제한) 확인 → 수집기에 소스당 요청 간격/재시도 로직 반영
- **Hacker News·GeekNews**: 무료·안정적, 당일 항목 수신 실측 완료

## 3. 법적 리스크 검증과 설계 반영

### 저작권 (뉴스 기사)
- 기사 **본문 전문을 저장·재게시하면 저작권 침해 소지**. 제목·링크·발행일 등 메타데이터와 RSS가 스스로 제공하는 요약 스니펫의 저장은 통상적 구독·색인 이용 범위
- 정부·한국은행 보도자료는 대부분 공공누리(KOGL) 적용으로 자유 이용 가능
- **설계 반영**: DB에는 제목·URL·발행일·출처·RSS 제공 스니펫만 저장(본문 크롤링·저장 기능 자체를 만들지 않음). 리포트·위키에는 항상 원문 링크를 표기

### 개인정보보호법 (강사 후보)
- 공개된 개인정보라도 시스템에 수집·저장하면 개인정보 처리에 해당하여 법적 의무 발생
- **설계 반영**: 강사 후보 보드에는 **공개 프로필 페이지 URL과 공개 활동 정보(표시명·소속 등 사용자가 직접 입력하는 최소한)만 저장**. 이메일·전화번호 입력란을 두지 않고, UI에 연락처 저장 금지 안내 표시. 연락처는 섭외 시점에 원본 페이지에서 직접 확인
- 섭외 연락(1:1 제안)은 광고성 정보 전송이 아니므로 정보통신망법 스팸 규제 대상 아님

### 수집 매너 (약관·기술)
- RSS는 구독 목적으로 공개된 채널이므로 사용 적법. 수집기는 User-Agent 명시, 소스당 요청 간격 유지, 실패 시 지수 백오프
- 원본 링크의 지속 관리: 소스 레지스트리 + 수집 이력 로그(fetch_log) + 소스 변경 이력(source_history) 테이블로 링크 상태·변경 히스토리 상시 추적 (금번 검증에서 정부기관 URL이 개편으로 다수 변경된 것이 확인된 만큼, 죽은 링크 자동 감지가 필수)

## 4. 확정 아키텍처

```
[RSS 수집기] --(30분~수시간 주기)--> [SQLite DB: 기사 메타데이터만]
     |                                    |
     | 소스 상태 로그                     ├─> [키워드 추출: 도메인 용어사전 + 후보 발견]
     v                                    ├─> [courseWiki(Obsidian) 위키 노트 생성]
[소스 관리/히스토리]                      ├─> [강의 목차·초안 생성(마크다운)]
                                          └─> [웹 대시보드: 트렌드 차트·리포트 출력]
```

- 언어/스택: Python 3.11 + FastAPI(로컬 웹) + SQLite + 마크다운(courseWiki, Obsidian 연동)
- 키워드: 금융·AI·IT 도메인 용어사전(한/영 동의어 매핑) 기반 매칭 + 비사전 신규 후보 자동 발견 → 사용자 승인 후 사전 편입
- 심층 분석(개념 정리·강의 초안 고도화)은 Claude Code 슬래시 명령으로 수행(별도 API 키 불필요)
- 개인정보·본문 미저장 원칙을 스키마 수준에서 강제
