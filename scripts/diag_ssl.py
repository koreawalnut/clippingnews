# -*- coding: utf-8 -*-
"""SSL 장애 진단: 수집 대상 호스트가 실제로 내미는 인증서의 발급자(issuer)를 출력.

사용법(프로젝트 루트에서):  python scripts\\diag_ssl.py

읽는 법:
- issuer가 Let's Encrypt·DigiCert·Sectigo·GlobalSign 등 공인 CA
  → 사이트는 정상. 그런데도 수집이 검증 실패였다면 서버 OS 루트 저장소에
    해당 루트가 없는 것 (config/certs/cacert.pem 번들 추가로 해결됨).
- issuer에 회사명·보안장비명(예: SECUI, AhnLab, Fortinet, *SSL Inspection*)
  → 보안장비가 TLS를 재서명 중. 그 장비의 루트 CA(PEM)를 config/certs/에 넣어야 함.
"""
import os
import ssl
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HOSTS = [
    "www.aitimes.com",
    "www.technologyreview.com",
    "rss.mt.co.kr",
    "www.boannews.com",
    "rss.etnews.com",
    "rss.arxiv.org",
    "hnrss.org",
    "news.einfomax.co.kr",
    "www.mk.co.kr",  # 정상 동작 중인 비교군
]


def _name(rdns) -> str:
    return ", ".join(f"{k}={v}" for rdn in rdns for k, v in rdn)


for host in HOSTS:
    try:
        # 진단 목적: 검증 없이 상대가 내미는 인증서만 받아온다(ca_certs 미지정 → CERT_NONE)
        pem = ssl.get_server_certificate((host, 443), timeout=15)
        fd, path = tempfile.mkstemp(suffix=".pem")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(pem)
            info = ssl._ssl._test_decode_cert(path)  # PEM → getpeercert() 형식 dict
        finally:
            os.unlink(path)
        print(f"{host}\n  subject: {_name(info.get('subject', []))}\n  issuer : {_name(info.get('issuer', []))}")
    except Exception as e:
        print(f"{host}\n  접속 실패: {type(e).__name__}: {e}")
    print()
