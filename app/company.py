# -*- coding: utf-8 -*-
"""자사(한국금융연수원, KBI) 사이트에 해당 키워드 콘텐츠가 이미 있는지 확인.

키워드 상세 화면에서 '자사 콘텐츠 확인' 버튼으로 KBI 통합검색 결과를 새 탭에 연다.
통합검색 결과는 JS·세션 기반이라 서버에서 긁어오면 실제로 콘텐츠가 있어도 0건으로
오탐하는 경우가 있어(검색 백엔드가 세션/보안장비로 보호됨), 항상 정확한 실시간
결과를 보장하도록 서버 스크래핑 대신 링크(새 탭)로 제공한다.
"""
from __future__ import annotations

from urllib.parse import quote_plus

# 자사 통합검색(연수·KBI-Tube·자격·도서·금융지식톡·공지 등 통합).
# totalSearchWord=검색어(공백은 +). 사용자가 준 예시 URL과 동일 포맷.
KBI_SEARCH_BASE = "https://www.kbi.or.kr/platformWeb/itgSearch.do?cmd=openPage&pageName=itgSearch"


def kbi_search_url(term: str) -> str:
    """키워드로 KBI 통합검색 결과 페이지 URL을 만든다."""
    return f"{KBI_SEARCH_BASE}&totalSearchWord={quote_plus(term.strip())}"
