# -*- coding: utf-8 -*-
"""서버 렌더 SVG 차트.

- 색은 하드코딩하지 않고 CSS 변수 클래스(s1~s4, ink 등)로 지정 → 라이트/다크 자동 전환
- 검증된 팔레트(라이트 #2a78d6/#1baf7a/#eda100/#008300, 다크 스텝)는 base.html CSS에 정의
- 마크: 라인 2px, 마커 hover 히트존 확대, 데이터 끝 4px 라운드 바, 헤어라인 그리드
- 모든 데이터 마크에 data-tip 속성 → base.html의 공용 툴팁 레이어가 표시
"""
from __future__ import annotations

import html
import math


def _nice_max(v: float) -> float:
    """축 상한을 1/2/5×10^k로 스냅 — 눈금이 항상 깔끔한 정수가 되게."""
    if v <= 0:
        return 1
    exp = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 5, 10):
        if v <= m * exp:
            return m * exp
    return 10 * exp


def _esc(s: str) -> str:
    return html.escape(str(s), quote=True)


def line_chart(series: list[dict], width: int = 860, height: int = 300) -> str:
    """series: [{label, points:[(xlabel, value), ...]}] — 모든 시리즈 동일 x축."""
    if not series or not series[0]["points"]:
        return "<p class='muted'>데이터가 부족합니다.</p>"
    xlabels = [p[0] for p in series[0]["points"]]
    n = len(xlabels)
    pad_l, pad_r, pad_t, pad_b = 44, 150, 14, 30
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b
    ymax = _nice_max(max(v for s in series for _, v in s["points"]))
    xs = [pad_l + (pw * i / max(n - 1, 1)) for i in range(n)]

    def y(v: float) -> float:
        return pad_t + ph * (1 - v / ymax)

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">']
    # 그리드 + y눈금 (4단)
    for i in range(5):
        gy = pad_t + ph * i / 4
        val = ymax * (4 - i) / 4
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + pw}" y2="{gy:.1f}" class="grid"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" class="tick" text-anchor="end">{val:g}</text>')
    # x눈금(최대 8개만 표기)
    step = max(1, n // 8)
    for i in range(0, n, step):
        parts.append(f'<text x="{xs[i]:.1f}" y="{height - 8}" class="tick" text-anchor="middle">{_esc(xlabels[i])}</text>')
    # 시리즈 (최대 4)
    ends = []
    for si, s in enumerate(series[:4], 1):
        pts = " ".join(f"{xs[i]:.1f},{y(v):.1f}" for i, (_, v) in enumerate(s["points"]))
        parts.append(f'<polyline points="{pts}" class="ln s{si}"/>')
        for i, (xl, v) in enumerate(s["points"]):
            tip = f"{s['label']} · {xl} · {v}건"
            parts.append(
                f'<circle cx="{xs[i]:.1f}" cy="{y(v):.1f}" r="3" class="dot s{si}"/>'
                f'<circle cx="{xs[i]:.1f}" cy="{y(v):.1f}" r="11" class="hit" data-tip="{_esc(tip)}"/>')
        ends.append([y(s["points"][-1][1]), si, s["label"]])
    # 라인 끝 직접 라벨(잉크 텍스트 + 색 칩, 겹침 방지 14px 간격)
    ends.sort()
    for j in range(1, len(ends)):
        if ends[j][0] - ends[j - 1][0] < 14:
            ends[j][0] = ends[j - 1][0] + 14
    for ey, si, label in ends:
        lx = pad_l + pw + 8
        parts.append(f'<rect x="{lx}" y="{ey - 5:.1f}" width="8" height="8" rx="2" class="fill s{si}f"/>')
        parts.append(f'<text x="{lx + 13}" y="{ey + 4:.1f}" class="lbl">{_esc(label)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def hbar_chart(items: list[tuple[str, int]], width: int = 860, bar_h: int = 22, gap: int = 10,
               color_cls: str | list[str] = "s1f") -> str:
    """단일 측정값 순위 바 차트 — 기본은 단일 색(마그니튜드), color_cls에 리스트를 주면
    막대별 카테고리컬 색상(예: 소스 티어)도 가능. 값 직접 라벨."""
    if not items:
        return "<p class='muted'>데이터가 부족합니다.</p>"
    pad_l, pad_r, pad_t = 150, 56, 6
    vmax = max(v for _, v in items) or 1
    pw = width - pad_l - pad_r
    height = pad_t + len(items) * (bar_h + gap)
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">']
    for i, (label, v) in enumerate(items):
        by = pad_t + i * (bar_h + gap)
        bw = max(pw * v / vmax, 2)
        cls = color_cls[i] if isinstance(color_cls, list) else color_cls
        parts.append(f'<text x="{pad_l - 10}" y="{by + bar_h / 2 + 4}" class="lbl" text-anchor="end">{_esc(label)}</text>')
        # 데이터 끝(오른쪽)만 4px 라운드
        r = min(4, bw / 2)
        path = (f"M{pad_l},{by} h{bw - r:.1f} q{r},0 {r},{r} v{bar_h - 2 * r} "
                f"q0,{r} -{r},{r} h-{bw - r:.1f} z")
        parts.append(f'<path d="{path}" class="fill {cls} bar" data-tip="{_esc(label)} · {v}건"/>')
        parts.append(f'<text x="{pad_l + bw + 8:.1f}" y="{by + bar_h / 2 + 4}" class="val">{v}</text>')
    parts.append("</svg>")
    return "".join(parts)


# 소스 티어(T1~T4)를 카테고리컬 색상으로 표시할 때 쓰는 고정 슬롯 —
# 카테고리 그룹 도넛(s1~s4)과 겹치지 않도록 팔레트 후반부(s5~s8)를 사용.
TIER_CLS = {"T1": "s5f", "T2": "s6f", "T3": "s7f", "T4": "s8f"}


def donut_chart(items: list[dict], center_label: str = "", size: int = 240,
                stroke: int = 40, gap_deg: float = 2.5) -> str:
    """부문 비중(part-to-whole) 도넛 — 최대 6~7개 권장, 그 이상은 호출부에서 '기타'로 접어야 함.
    items: [{label, value, slot}] slot은 1~8(고정 카테고리컬 슬롯) 또는 None(기타→회색).
    링은 색상만, 값·비중은 옆 범례에 비율 막대로 직접 라벨링(도넛 안 라벨은 슬라이스가 얇아 생략)."""
    items = [i for i in items if i["value"] > 0]
    if not items:
        return "<p class='muted'>데이터가 부족합니다.</p>"
    total = sum(i["value"] for i in items)
    r = (size - stroke) / 2
    cx = cy = size / 2
    circumference = 2 * math.pi * r
    gap_len = circumference * (gap_deg / 360)
    ring = ['<g transform="rotate(-90 %s %s)">' % (cx, cy)]
    legend = ['<div class="legend">']
    cum = 0.0
    max_frac = max(i["value"] for i in items) / total
    for it in items:
        cls = f"s{it['slot']}" if it.get("slot") else "other"
        clsbg = f"{cls}bg" if cls != "other" else "otherbg"
        frac = it["value"] / total
        seg_len = circumference * frac
        visible = max(seg_len - gap_len, 0.5)
        offset = -(cum + gap_len / 2)
        pct = round(frac * 100)
        # 막대는 최댓값을 기준으로 스케일해 얇은 항목도 눈에 띄게
        bar_w = round(frac / max_frac * 100, 1)
        tip = f"{it['label']} · {it['value']:,}건 ({pct}%)"
        ring.append(
            f'<circle cx="{cx}" cy="{cy}" r="{r:.1f}" fill="none" stroke-width="{stroke}" '
            f'class="{cls}" stroke-dasharray="{visible:.1f} {circumference - visible:.1f}" '
            f'stroke-dashoffset="{offset:.1f}" data-tip="{_esc(tip)}"/>')
        legend.append(
            f'<div class="legend-item" data-tip="{_esc(tip)}">'
            f'<span class="legend-swatch {clsbg}"></span>'
            f'<span class="legend-label">{_esc(it["label"])}</span>'
            f'<span class="legend-bar"><span class="legend-bar-fill {clsbg}" '
            f'style="width:{bar_w}%"></span></span>'
            f'<span class="legend-val"><b>{pct}%</b> <span class="muted">{it["value"]:,}건</span></span>'
            f'</div>')
        cum += seg_len
    ring.append("</g>")
    legend.append("</div>")
    svg = [f'<svg viewBox="0 0 {size} {size}" role="img" class="chart donut">']
    svg += ring
    svg.append(f'<text x="{cx}" y="{cy - 4}" text-anchor="middle" class="donut-total">{total:,}</text>')
    if center_label:
        svg.append(f'<text x="{cx}" y="{cy + 18}" text-anchor="middle" class="donut-sub">{_esc(center_label)}</text>')
    svg.append("</svg>")
    return f'<div class="donut-wrap">{"".join(svg)}{"".join(legend)}</div>'


def heatmap(rows: list[dict], xlabels: list[str], width: int = 860,
            cell_h: int = 22, gap: int = 2) -> str:
    """키워드×일 히트맵 — 단일 색상(시퀀셜) fill-opacity 스케일, 셀 툴팁.
    rows: [{label, values:[int], url?}] — 모든 행은 xlabels와 같은 길이.
    url이 있으면 행 라벨이 해당 주소로 링크된다."""
    if not rows or not xlabels:
        return "<p class='muted'>데이터가 부족합니다.</p>"
    pad_l, pad_r, pad_t, pad_b = 150, 10, 4, 24
    n = len(xlabels)
    pw = width - pad_l - pad_r
    cell_w = (pw - gap * (n - 1)) / n
    vmax = max((v for r in rows for v in r["values"]), default=0) or 1
    height = pad_t + len(rows) * (cell_h + gap) + pad_b
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">']
    for ri, r in enumerate(rows):
        cy = pad_t + ri * (cell_h + gap)
        label = (f'<text x="{pad_l - 10}" y="{cy + cell_h / 2 + 4:.1f}" class="lbl" '
                 f'text-anchor="end">{_esc(r["label"])}</text>')
        if r.get("url"):
            label = f'<a href="{_esc(r["url"])}" class="svglink">{label}</a>'
        parts.append(label)
        for ci, v in enumerate(r["values"]):
            cx = pad_l + ci * (cell_w + gap)
            # 0은 표면 한 단계 어두운 빈 셀, 값은 밝기 스케일(0.15~1.0)
            if v <= 0:
                parts.append(f'<rect x="{cx:.1f}" y="{cy}" width="{cell_w:.1f}" height="{cell_h}" '
                             f'rx="3" class="cell0"/>')
            else:
                op = 0.15 + 0.85 * (v / vmax)
                parts.append(f'<rect x="{cx:.1f}" y="{cy}" width="{cell_w:.1f}" height="{cell_h}" '
                             f'rx="3" class="s1f" fill-opacity="{op:.2f}"/>')
            tip = f"{r['label']} · {xlabels[ci]} · {v}건"
            parts.append(f'<rect x="{cx:.1f}" y="{cy}" width="{cell_w + gap:.1f}" height="{cell_h + gap}" '
                         f'class="hit" data-tip="{_esc(tip)}"/>')
    step = max(1, n // 8)
    for ci in range(0, n, step):
        cx = pad_l + ci * (cell_w + gap) + cell_w / 2
        parts.append(f'<text x="{cx:.1f}" y="{height - 6}" class="tick" '
                     f'text-anchor="middle">{_esc(xlabels[ci][5:])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def mini_spark(values: list[int], width: int = 120, height: int = 26) -> str:
    """표 셀 안 미니 스파크라인 — 축·눈금 없음, 끝점 도트만. 값은 행의 다른 열이 담당."""
    if not values or max(values) <= 0:
        return ""
    pad = 3
    pw, ph = width - pad * 2, height - pad * 2
    vmax = max(values)
    n = len(values)
    xs = [pad + (pw * i / max(n - 1, 1)) for i in range(n)]
    ys = [pad + ph * (1 - v / vmax) for v in values]
    pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    return (f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
            f'role="img" aria-hidden="true">'
            f'<polyline points="{pts}" class="ln s1"/>'
            f'<circle cx="{xs[-1]:.1f}" cy="{ys[-1]:.1f}" r="3" class="dot s1"/></svg>')


def sparkline(points: list[tuple[str, int]], width: int = 640, height: int = 140) -> str:
    """단일 시리즈 일별 추이."""
    if not points:
        return "<p class='muted'>데이터가 부족합니다.</p>"
    pad_l, pad_r, pad_t, pad_b = 36, 16, 10, 24
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b
    ymax = _nice_max(max(v for _, v in points))
    n = len(points)
    xs = [pad_l + (pw * i / max(n - 1, 1)) for i in range(n)]

    def y(v: float) -> float:
        return pad_t + ph * (1 - v / ymax)

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">']
    for i in range(3):
        gy = pad_t + ph * i / 2
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + pw}" y2="{gy:.1f}" class="grid"/>')
        parts.append(f'<text x="{pad_l - 6}" y="{gy + 4:.1f}" class="tick" text-anchor="end">{ymax * (2 - i) / 2:g}</text>')
    step = max(1, n // 6)
    for i in range(0, n, step):
        parts.append(f'<text x="{xs[i]:.1f}" y="{height - 6}" class="tick" text-anchor="middle">{_esc(points[i][0][5:])}</text>')
    pts = " ".join(f"{xs[i]:.1f},{y(v):.1f}" for i, (_, v) in enumerate(points))
    parts.append(f'<polyline points="{pts}" class="ln s1"/>')
    for i, (xl, v) in enumerate(points):
        parts.append(
            f'<circle cx="{xs[i]:.1f}" cy="{y(v):.1f}" r="2.5" class="dot s1"/>'
            f'<circle cx="{xs[i]:.1f}" cy="{y(v):.1f}" r="10" class="hit" data-tip="{_esc(xl)} · {v}건"/>')
    parts.append("</svg>")
    return "".join(parts)
