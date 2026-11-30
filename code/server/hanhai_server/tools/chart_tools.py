"""图表产物工具插件（F-A⑤⑦，D97）：原生图表——chart XML 真对象（查看端可编辑
数据、可改样式），非贴图。v1 载体 pptx（对话流内以产物卡可见可下载）；样式包的
chart_palette 为后续着色预留参数位。"""
import json

from .registry import tool

_CHART_KINDS = ("bar", "line", "pie")

_PALETTE = ["1F5AA8", "2E75B6", "8EAADB", "C55A11", "70AD47", "7B60A7"]


def _esc(s) -> str:
    """SVG 文本转义（自产 SVG 进 v-html 的安全底线：全部文本经此函数）。"""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def svg_chart(kind: str, title: str, cats: list, series: list, note: str = "") -> str:
    """F-A⑦（D99）：服务端零依赖 SVG 图（对话内联渲染，免前端图表库）。
    与 pptx 原生图表同数据源——SVG 供对话流内联预览，pptx 供编辑复用。"""
    import math
    W, H = 560, 320
    L, R, T, B = 46, 12, 34, 40
    pw, ph = W - L - R, H - T - B
    n = len(cats)
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
         f'style="width:100%;max-width:560px;background:#fff;'
         f'border:1px solid #e4e7ee;border-radius:8px">',
         f'<text x="{L}" y="22" font-size="14" font-weight="600" fill="#262626">{_esc(title)}</text>']
    vals = [v for s in series for v in s["values"]]
    vmax = max(vals + [1e-9])
    vmin = min(vals + [0.0])
    if kind == "pie":
        vals0 = series[0]["values"]
        tot = sum(vals0) or 1.0
        cx, cy = W / 2, (T + H - B) / 2 + 6
        r = min(pw, ph) / 2 - 8
        ang = -90.0
        for i, v in enumerate(vals0[:8]):
            a2 = ang + 360.0 * v / tot
            x1 = cx + r * math.cos(math.radians(ang))
            y1 = cy + r * math.sin(math.radians(ang))
            x2 = cx + r * math.cos(math.radians(a2))
            y2 = cy + r * math.sin(math.radians(a2))
            large = 1 if (a2 - ang) > 180 else 0
            p.append(f'<path d="M{cx:.1f},{cy:.1f} L{x1:.1f},{y1:.1f} '
                     f'A{r:.1f},{r:.1f} 0 {large} 1 {x2:.1f},{y2:.1f} Z" '
                     f'fill="#{_PALETTE[i % len(_PALETTE)]}" stroke="#fff"/>')
            mid = math.radians((ang + a2) / 2)
            p.append(f'<text x="{cx + r * 0.6 * math.cos(mid):.1f}" '
                     f'y="{cy + r * 0.6 * math.sin(mid) + 4:.1f}" font-size="10" '
                     f'fill="#fff" text-anchor="middle">'
                     f'{_esc(str(cats[i]) if i < n else i)} {v / tot * 100:.0f}%</text>')
            ang = a2
    else:
        p.append(f'<line x1="{L}" y1="{T}" x2="{L}" y2="{T + ph}" stroke="#c9ced8"/>')
        p.append(f'<line x1="{L}" y1="{T + ph}" x2="{L + pw}" y2="{T + ph}" stroke="#c9ced8"/>')
        for g in range(5):
            y = T + ph * g / 4
            val = vmax - (vmax - vmin) * g / 4
            p.append(f'<line x1="{L}" y1="{y:.1f}" x2="{L + pw}" y2="{y:.1f}" stroke="#eef0f4"/>')
            p.append(f'<text x="{L - 6}" y="{y + 3:.1f}" font-size="9" fill="#8a919e" '
                     f'text-anchor="end">{val:.4g}</text>')
        bw = pw / max(n, 1)
        for i, c in enumerate(cats):
            p.append(f'<text x="{L + bw * i + bw / 2:.1f}" y="{T + ph + 14}" font-size="9" '
                     f'fill="#5c6470" text-anchor="middle">{_esc(str(c)[:8])}</text>')
        for si, s in enumerate(series[:6]):
            color = _PALETTE[si % len(_PALETTE)]
            if kind == "bar":
                w = bw * 0.7 / max(len(series), 1)
                for i, v in enumerate(s["values"]):
                    h = ph * (v - vmin) / max(vmax - vmin, 1e-9)
                    x = L + bw * i + (bw - w * len(series)) / 2 + w * si
                    p.append(f'<rect x="{x:.1f}" y="{T + ph - h:.1f}" width="{w:.1f}" '
                             f'height="{max(h, 0.5):.1f}" rx="2" fill="#{color}"/>')
            else:
                pts = " ".join(
                    f"{L + bw * i + bw / 2:.1f},"
                    f"{T + ph - ph * (v - vmin) / max(vmax - vmin, 1e-9):.1f}"
                    for i, v in enumerate(s["values"]))
                p.append(f'<polyline points="{pts}" fill="none" stroke="#{color}" stroke-width="2"/>')
        for si, s in enumerate(series[:6]):
            lx = L + si * 120
            p.append(f'<rect x="{lx}" y="{H - 14}" width="9" height="9" rx="2" '
                     f'fill="#{_PALETTE[si % len(_PALETTE)]}"/>')
            p.append(f'<text x="{lx + 13}" y="{H - 6}" font-size="10" '
                     f'fill="#5c6470">{_esc(s["name"][:12])}</text>')
    if note:
        p.append(f'<text x="{W - 10}" y="22" font-size="9" fill="#8a919e" '
                 f'text-anchor="end">{_esc(note[:40])}</text>')
    p.append("</svg>")
    return "".join(p)


@tool("gen_chart",
      desc="用数据生成原生图表产物（PPT 图表页，图表为可编辑对象非贴图）：柱状/折线/饼。"
           "用户要图表、可视化、占比或趋势对比时调用；categories 与每个 series 的 values 须等长。",
      params={"type": "object", "properties": {
          "title": {"type": "string", "description": "图表标题"},
          "chart_type": {"type": "string", "enum": list(_CHART_KINDS),
                         "description": "图表类型：bar 柱状 / line 折线 / pie 饼（饼仅取第一系列）"},
          "categories": {"type": "array", "items": {"type": "string"},   # D129：原写了两遍 type，后者 number 生效——分类标签被声明成数字
                         "description": "分类轴标签"},
          "series": {"type": "array", "items": {"type": "object"}, "description":
                     "数据系列列表 [{name, values:[数字...]}]，饼图只取第一个"},
          "note": {"type": "string", "description": "图表下附注（可选）"}},
          "required": ["title", "chart_type", "categories", "series"]},
      label="生成图表", timeout=60)
async def gen_chart(args: dict, ctx) -> dict:
    from ..sandbox import spawn_chatppt
    title = str(args.get("title", "")).strip()[:40] or "数据图表"
    kind = str(args.get("chart_type", "bar")).lower()
    if kind not in _CHART_KINDS:
        kind = "bar"
    cats = [str(c)[:40] for c in (args.get("categories") or [])][:60]
    series = []
    for s in (args.get("series") or [])[:6]:
        if not isinstance(s, dict):
            continue
        vals = []
        for v in (s.get("values") or [])[:60]:
            try:
                vals.append(round(float(v), 4))
            except (TypeError, ValueError):
                vals.append(0)
        if vals:
            series.append({"name": str(s.get("name") or "系列")[:30], "values": vals})
    if not cats or not series:
        return {"result": json.dumps(
            {"error": "categories 与 series.values 不能为空"}, ensure_ascii=False)}
    chart = {"type": kind, "title": title, "categories": cats, "series": series,
             "note": str(args.get("note", ""))[:120]}
    art = await spawn_chatppt(ctx.user.username, title, content="",
                              charts=[chart])
    return {"label": f"生成图表《{title}》",
            "result": json.dumps({"ok": True, "name": art["name"], "chart_type": kind,
                                  "series": len(series), "categories": len(cats)},
                                 ensure_ascii=False),
            "chart_svg": svg_chart(kind, title, cats, series,
                                   str(args.get("note", ""))[:120]),
            "artifact": {"id": art["id"], "name": art["name"], "ext": "pptx"}}
