# -*- coding: utf-8 -*-
"""목차 초안 마크다운 → DOCX/HWPX 변환 (웹 다운로드용).

- DOCX: python-docx 사용 (제목 스타일·하이퍼링크 반영)
- HWPX: 외부 라이브러리 없이 OWPML(KS X 6101) 최소 구조를 zipfile로 직접 생성
  (한글 2014 이상에서 열림 — 서식은 글자 크기·굵기 수준의 초안 품질)
"""
from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

# 링크 표시 텍스트는 이스케이프(\[ \])와 한 겹의 대괄호쌍([제목])을 허용 —
# LLM이 [[뉴스프레소] 제목](url), [\[1\]](url) 같은 형태를 만들기 때문.
_LINK_RE = re.compile(r"\[((?:[^\[\]\\]|\\.|\[[^\]]*\])*)\]\((https?://[^)\s]+)\)")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")

# 각주형 인용 표기 정리(clean mode) — 본문에 남으면 지저분함.
#   [\[1\]](url), [15](url) 등 숫자 각주 링크 → 통째로 제거(표시 텍스트도 각주번호라 무의미)
_CITE_LINK_RE = re.compile(r"\s*\[\\?\[?\s*\d+(?:\s*,\s*\d+)*\s*\\?\]?\]\(https?://[^)\s]+\)")
#   [10, 15], [3, 8] 같은 URL 없는 각주 마커
_CITE_BARE_RE = re.compile(r"\s*\[\s*\d+(?:\s*,\s*\d+)*\s*\]")
_UNESCAPE_BRACKET_RE = re.compile(r"\\([\[\]])")


def _declutter(text: str) -> str:
    """각주형 인용 링크·마커를 제거하고 남은 이스케이프/공백을 정리."""
    text = _CITE_LINK_RE.sub("", text)
    text = _CITE_BARE_RE.sub("", text)
    text = _UNESCAPE_BRACKET_RE.sub(r"\1", text)          # \[ \] → [ ]
    text = re.sub(r"\s+([.,);])", r"\1", text)            # 마커 제거로 생긴 " ." → "."
    return re.sub(r"[ \t]{2,}", " ", text).strip()


# ---------------------------------------------------------------- 마크다운 파싱

def _bold_segs(text: str) -> list[tuple[str, bool, str | None]]:
    segs, pos = [], 0
    for m in _BOLD_RE.finditer(text):
        if m.start() > pos:
            segs.append((text[pos:m.start()], False, None))
        segs.append((m.group(1), True, None))
        pos = m.end()
    if pos < len(text):
        segs.append((text[pos:], False, None))
    return segs


def _inline(text: str, keep_links: bool = True) -> list[tuple[str, bool, str | None]]:
    """텍스트를 (문자열, 굵게, 링크URL) 세그먼트 목록으로 분해.
    keep_links=False면 각주형 인용을 걷어내고 남은 링크는 표시 텍스트만 남긴다."""
    if not keep_links:
        text = _declutter(text)
    segs, pos = [], 0
    for m in _LINK_RE.finditer(text):
        if m.start() > pos:
            segs += _bold_segs(text[pos:m.start()])
        if keep_links:
            segs.append((m.group(1), False, m.group(2)))
        else:
            segs += _bold_segs(m.group(1))
        pos = m.end()
    if pos < len(text):
        segs += _bold_segs(text[pos:])
    return segs


def parse_outline_md(md_text: str) -> list[tuple[str, str]]:
    """(종류, 텍스트) 블록 목록. 종류: h1/h2/h3/bullet/check/quote/text"""
    lines = md_text.splitlines()
    start = 0
    if lines and lines[0].strip() == "---":  # 프론트매터 제거
        for j in range(1, len(lines)):
            if lines[j].strip() == "---":
                start = j + 1
                break
    blocks: list[tuple[str, str]] = []
    for line in lines[start:]:
        t = line.strip()
        if not t or t.startswith("<!--"):
            continue
        m = re.match(r"^(#{1,3})\s+(.*)", t)
        if m:
            blocks.append((f"h{len(m.group(1))}", m.group(2)))
            continue
        if t.startswith("> "):
            blocks.append(("quote", t[2:]))
            continue
        m = re.match(r"^-\s+\[( |x)\]\s*(.*)", t)
        if m:
            blocks.append(("check", ("☑ " if m.group(1) == "x" else "☐ ") + m.group(2)))
            continue
        if t.startswith("- "):
            blocks.append(("bullet", t[2:]))
            continue
        blocks.append(("text", t))
    return blocks


# ---------------------------------------------------------------------- DOCX

def _docx_hyperlink(paragraph, url: str, text: str):
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    r_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    u = OxmlElement("w:u")
    u.set(qn("w:val"), "single")
    rpr.append(color)
    rpr.append(u)
    run.append(rpr)
    t = OxmlElement("w:t")
    t.set(qn("xml:space"), "preserve")
    t.text = text
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


_DOCX_STYLES = {"h1": "Heading 1", "h2": "Heading 2", "h3": "Heading 3",
                "quote": "Quote", "bullet": "List Bullet", "check": "List Bullet",
                "text": None}


def to_docx(md_text: str, keep_links: bool = False) -> bytes:
    from docx import Document

    doc = Document()
    for kind, text in parse_outline_md(md_text):
        p = doc.add_paragraph(style=_DOCX_STYLES[kind])
        for seg, bold, url in _inline(text, keep_links):
            if url:
                _docx_hyperlink(p, url, seg)
            else:
                run = p.add_run(seg)
                if bold:
                    run.bold = True
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------- HWPX
# charPr id: 0=본문 1=본문굵게 2=제목1 3=제목2 4=제목3 5=인용(회색)

def _hwpx_char_pr(cid: int, height: int, bold: bool, color: str = "#000000") -> str:
    return (
        f'<hh:charPr id="{cid}" height="{height}" textColor="{color}" shadeColor="none" '
        'useFontSpace="0" useKerning="0" symMark="NONE" borderFillIDRef="1">'
        '<hh:fontRef hangul="0" latin="0" hanja="0" japanese="0" other="0" symbol="0" user="0"/>'
        '<hh:ratio hangul="100" latin="100" hanja="100" japanese="100" other="100" symbol="100" user="100"/>'
        '<hh:spacing hangul="0" latin="0" hanja="0" japanese="0" other="0" symbol="0" user="0"/>'
        '<hh:relSz hangul="100" latin="100" hanja="100" japanese="100" other="100" symbol="100" user="100"/>'
        '<hh:offset hangul="0" latin="0" hanja="0" japanese="0" other="0" symbol="0" user="0"/>'
        + ("<hh:bold/>" if bold else "")
        + "</hh:charPr>")


def _hwpx_header() -> str:
    fontfaces = "".join(
        f'<hh:fontface lang="{lang}" fontCnt="1">'
        '<hh:font id="0" face="함초롬바탕" type="TTF" isEmbedded="0"/></hh:fontface>'
        for lang in ("HANGUL", "LATIN", "HANJA", "JAPANESE", "OTHER", "SYMBOL", "USER"))
    charprs = (
        _hwpx_char_pr(0, 1000, False) + _hwpx_char_pr(1, 1000, True)
        + _hwpx_char_pr(2, 1600, True) + _hwpx_char_pr(3, 1300, True)
        + _hwpx_char_pr(4, 1100, True) + _hwpx_char_pr(5, 1000, False, "#555555"))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" '
        'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core" version="1.4" secCnt="1">'
        '<hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1" equation="1"/>'
        '<hh:refList>'
        f'<hh:fontfaces itemCnt="7">{fontfaces}</hh:fontfaces>'
        '<hh:borderFills itemCnt="1">'
        '<hh:borderFill id="1" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0">'
        '<hh:slash type="NONE" Crooked="0" isCounter="0"/>'
        '<hh:backSlash type="NONE" Crooked="0" isCounter="0"/>'
        '<hh:leftBorder type="NONE" width="0.1 mm" color="#000000"/>'
        '<hh:rightBorder type="NONE" width="0.1 mm" color="#000000"/>'
        '<hh:topBorder type="NONE" width="0.1 mm" color="#000000"/>'
        '<hh:bottomBorder type="NONE" width="0.1 mm" color="#000000"/>'
        '<hh:diagonal type="SOLID" width="0.1 mm" color="#000000"/>'
        '</hh:borderFill></hh:borderFills>'
        f'<hh:charProperties itemCnt="6">{charprs}</hh:charProperties>'
        '<hh:tabProperties itemCnt="1"><hh:tabPr id="0" autoTabLeft="0" autoTabRight="0"/></hh:tabProperties>'
        '<hh:paraProperties itemCnt="1">'
        '<hh:paraPr id="0" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" '
        'suppressLineNumbers="0" checked="0">'
        '<hh:align horizontal="JUSTIFY" vertical="BASELINE"/>'
        '<hh:heading type="NONE" idRef="0" level="0"/>'
        '<hh:breakSetting breakLatinWord="KEEP_WORD" breakNonLatinWord="KEEP_WORD" widowOrphan="0" '
        'keepWithNext="0" keepLines="0" pageBreakBefore="0" lineWrap="BREAK"/>'
        '<hh:autoSpacing eAsianEng="0" eAsianNum="0"/>'
        '<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/>'
        '<hc:right value="0" unit="HWPUNIT"/><hc:prev value="0" unit="HWPUNIT"/>'
        '<hc:next value="0" unit="HWPUNIT"/></hh:margin>'
        '<hh:lineSpacing type="PERCENT" value="160" unit="HWPUNIT"/>'
        '<hh:border borderFillIDRef="1" offsetLeft="0" offsetRight="0" offsetTop="0" offsetBottom="0" '
        'connect="0" ignoreMargin="0"/>'
        '</hh:paraPr></hh:paraProperties>'
        '<hh:styles itemCnt="1">'
        '<hh:style id="0" type="PARA" name="바탕글" engName="Normal" paraPrIDRef="0" charPrIDRef="0" '
        'nextStyleIDRef="0" langID="1042" lockForm="0"/></hh:styles>'
        '</hh:refList></hh:head>')


_HWPX_SECPR = (
    '<hp:secPr id="" textDirection="HORIZONTAL" spaceColumns="1134" tabStop="8000" tabStopVal="4000" '
    'tabStopUnit="HWPUNIT" outlineShapeIDRef="1" memoShapeIDRef="0" textVerticalWidthHead="0" masterPageCnt="0">'
    '<hp:grid lineGrid="0" charGrid="0" wonggojiFormat="0"/>'
    '<hp:startNum pageStartsOn="BOTH" page="0" pic="0" tbl="0" equation="0"/>'
    '<hp:visibility hideFirstHeader="0" hideFirstFooter="0" hideFirstMasterPage="0" border="SHOW_ALL" '
    'fill="SHOW_ALL" hideFirstPageNum="0" hideFirstEmptyLine="0" showLineNumber="0"/>'
    '<hp:lineNumberShape restartType="0" countBy="0" distance="0" startNumber="0"/>'
    '<hp:pagePr landscape="WIDELY" width="59528" height="84188" gutterType="LEFT_ONLY">'
    '<hp:margin header="4252" footer="4252" gutter="0" left="8504" right="8504" top="5668" bottom="4252"/>'
    '</hp:pagePr>'
    '<hp:footNotePr>'
    '<hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/>'
    '<hp:noteLine length="-1" type="SOLID" width="0.12 mm" color="#000000"/>'
    '<hp:noteSpacing betweenNotes="283" belowLine="567" aboveLine="850"/>'
    '<hp:numbering type="CONTINUOUS" newNum="1"/>'
    '<hp:placement place="EACH_COLUMN" beneathText="0"/>'
    '</hp:footNotePr>'
    '<hp:endNotePr>'
    '<hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/>'
    '<hp:noteLine length="14692344" type="SOLID" width="0.12 mm" color="#000000"/>'
    '<hp:noteSpacing betweenNotes="0" belowLine="567" aboveLine="850"/>'
    '<hp:numbering type="CONTINUOUS" newNum="1"/>'
    '<hp:placement place="END_OF_DOCUMENT" beneathText="0"/>'
    '</hp:endNotePr>'
    '<hp:pageBorderFill type="BOTH" borderFillIDRef="1" textBorder="PAPER" headerInside="0" '
    'footerInside="0" fillArea="PAPER"><hp:offset left="1417" right="1417" top="1417" bottom="1417"/>'
    '</hp:pageBorderFill></hp:secPr>'
    '<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/></hp:ctrl>')

_HWPX_CHAR = {"h1": 2, "h2": 3, "h3": 4, "quote": 5, "bullet": 0, "check": 0, "text": 0}


def _hwpx_para(kind: str, text: str, first: bool = False, keep_links: bool = False) -> str:
    base = _HWPX_CHAR[kind]
    if kind == "bullet":
        text = "• " + text
    runs = []
    if first:  # 첫 문단에 구역 설정(secPr)·단 설정(colPr) 포함 — HWPX 필수 구조
        runs.append(f'<hp:run charPrIDRef="{base}">{_HWPX_SECPR}</hp:run>')
    for seg, bold, url in _inline(text, keep_links):
        cid = 1 if (bold and base == 0) else base
        s = escape(seg) + (f" ({escape(url)})" if url else "")
        runs.append(f'<hp:run charPrIDRef="{cid}"><hp:t>{s}</hp:t></hp:run>')
    if not runs:
        runs.append(f'<hp:run charPrIDRef="{base}"><hp:t></hp:t></hp:run>')
    return ('<hp:p paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
            + "".join(runs) + "</hp:p>")


def to_hwpx(md_text: str, title: str = "강의 목차 초안", keep_links: bool = False) -> bytes:
    blocks = parse_outline_md(md_text) or [("text", "")]
    paras = [_hwpx_para(k, t, first=(i == 0), keep_links=keep_links)
             for i, (k, t) in enumerate(blocks)]
    section = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
        'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
        + "".join(paras) + "</hs:sec>")
    files = {
        "version.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<hv:HCFVersion xmlns:hv="http://www.hancom.co.kr/hwpml/2011/version" '
            'tagetApplication="WORDPROCESSOR" major="5" minor="1" micro="1" buildNumber="0" '
            'os="10" xmlVersion="1.5" application="ClippingNews" appVersion="1.0"/>'),
        "META-INF/manifest.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<odf:manifest xmlns:odf="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
            '<odf:file-entry odf:full-path="/" odf:media-type="application/hwpx"/>'
            '<odf:file-entry odf:full-path="Contents/header.xml" odf:media-type="application/xml"/>'
            '<odf:file-entry odf:full-path="Contents/section0.xml" odf:media-type="application/xml"/>'
            '</odf:manifest>'),
        "META-INF/container.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<ocf:container xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container" '
            'xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf">'
            '<ocf:rootfiles><ocf:rootfile full-path="Contents/content.hpf" '
            'media-type="application/hwpml-package+xml"/></ocf:rootfiles></ocf:container>'),
        "Contents/content.hpf": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<opf:package xmlns:opf="http://www.idpf.org/2007/opf/" version="" unique-identifier="" id="">'
            f'<opf:metadata><opf:title>{escape(title)}</opf:title><opf:language>ko</opf:language></opf:metadata>'
            '<opf:manifest>'
            '<opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>'
            '<opf:item id="section0" href="Contents/section0.xml" media-type="application/xml"/>'
            '<opf:item id="settings" href="settings.xml" media-type="application/xml"/>'
            '</opf:manifest>'
            '<opf:spine><opf:itemref idref="header" linear="yes"/>'
            '<opf:itemref idref="section0" linear="yes"/></opf:spine>'
            '</opf:package>'),
        "Contents/header.xml": _hwpx_header(),
        "Contents/section0.xml": section,
        "settings.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<ha:HWPApplicationSetting xmlns:ha="http://www.hancom.co.kr/hwpml/2011/app">'
            '<ha:CaretPosition listIDRef="0" paraIDRef="0" pos="0"/>'
            '</ha:HWPApplicationSetting>'),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        # OCF 규약: mimetype은 무압축으로 첫 번째 엔트리
        z.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip", compress_type=zipfile.ZIP_STORED)
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()
