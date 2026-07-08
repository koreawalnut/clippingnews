# -*- coding: utf-8 -*-
"""서버 렌더 SVG 차트.

- 색은 하드코딩하지 않고 CSS 변수 클래스(s1~s4, ink 등)로 지정 → 라이트/다크 자동 전환
- 검증된 팔레트(라이트 #2a78d6/#1baf7a/#eda100/#008300, 다크 스텝)는 base.html CSS에 정의
- 마크: 라인 2px, 마커 hover 히트존 확대, 데이터 끝 4px 라운드 바, 헤어라인 그리드
- 모든 데이터 마크에 data-tip 속성 → base.html의 공용 툴팁 레이어가 표시
"""
from __future__ import annotations

import html


def _nice_max(v: float) -> float:
    if v <= 0:
        return 1
    for base in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000):
        if v <= base:
            return base
    return float(int(v * 1.2) + 1)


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


def hbar_chart(items: list[tuple[str, int]], width: int = 860, bar_h: int = 22, gap: int = 10) -> str:
    """단일 측정값 순위 바 차트 — 단일 색(마그니튜드), 값 직접 라벨."""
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
        parts.append(f'<text x="{pad_l - 10}" y="{by + bar_h / 2 + 4}" class="lbl" text-anchor="end">{_esc(label)}</text>')
        # 데이터 끝(오른쪽)만 4px 라운드
        r = min(4, bw / 2)
        path = (f"M{pad_l},{by} h{bw - r:.1f} q{r},0 {r},{r} v{bar_h - 2 * r} "
                f"q0,{r} -{r},{r} h-{bw - r:.1f} z")
        parts.append(f'<path d="{path}" class="fill s1f bar" data-tip="{_esc(label)} · {v}건"/>')
        parts.append(f'<text x="{pad_l + bw + 8:.1f}" y="{by + bar_h / 2 + 4}" class="val">{v}</text>')
    parts.append("</svg>")
    return "".join(parts)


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
