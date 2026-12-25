#!/usr/bin/env python3
"""Local Microsoft PowerPoint MCP Server (JSON-RPC 2.0 over stdio or local HTTP).

Generates 100% editable native PowerPoint (.pptx) vector diagrams, KPI benchmark dashboards,
and multi-slide research decks using ``python-pptx`` (zero-office headless compatible) with
optional live Microsoft PowerPoint COM inspection on Windows.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVER_INFO = {
    "name": "adrs-local-ppt-mcp",
    "version": "1.0.0",
    "protocolVersion": "2024-11-05",
}

DEFAULT_EXPORT_DIR = Path(__file__).resolve().parents[1] / "exports" / "diagrams"

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "ppt_draw_diagram_slide",
        "description": "Create an editable 16:9 PowerPoint (.pptx) layered architecture or process diagram slide plus an SVG preview.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "subtitle": {"type": "string"},
                "layers": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "tag": {"type": "string"},
                            "nodes": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {"title": {"type": "string"}, "detail": {"type": "string"}},
                                    "required": ["title"],
                                },
                            },
                        },
                        "required": ["name", "nodes"],
                    },
                },
                "output_dir": {"type": "string"},
            },
            "required": ["title", "layers"],
        },
    },
    {
        "name": "ppt_draw_kpi_dashboard",
        "description": "Create an editable 16:9 PowerPoint (.pptx) multi-panel KPI & benchmark comparison dashboard slide plus an SVG preview.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "subtitle": {"type": "string"},
                "kpis": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "value": {"type": "string"},
                            "label": {"type": "string"},
                            "sublabel": {"type": "string"},
                        },
                        "required": ["value", "label"],
                    },
                },
                "bars": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string"},
                            "value": {"type": "number"},
                            "unit": {"type": "string"},
                            "group": {"type": "string"},
                        },
                        "required": ["label", "value"],
                    },
                },
                "baseline": {"type": "number"},
                "source_note": {"type": "string"},
                "output_dir": {"type": "string"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "ppt_probe_host",
        "description": "Check local Microsoft PowerPoint COM and python-pptx availability.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fff-]+", "-", str(name or "slide")).strip("-")
    return (cleaned[:40] or "slide") + "-" + uuid.uuid4().hex[:6]


def _resolve_output_dir(raw: str | None) -> Path:
    base = DEFAULT_EXPORT_DIR.resolve()
    base.mkdir(parents=True, exist_ok=True)
    if not raw:
        return base
    candidate = Path(raw).resolve()
    try:
        candidate.relative_to(base.parent)
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    except ValueError:
        return base


def _probe_ppt() -> dict[str, Any]:
    has_pptx = False
    try:
        import pptx  # noqa: F401
        has_pptx = True
    except ImportError:
        has_pptx = False

    com_available = False
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "PowerPoint.Application"):
                com_available = True
        except OSError:
            com_available = False

    return {
        "powerpoint_com_available": com_available,
        "python_pptx_available": has_pptx,
        "editable_pptx_ready": has_pptx or com_available,
    }


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def _draw_architecture_pptx(title: str, subtitle: str, layers: list[dict[str, Any]], out_path: Path) -> bool:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    # Title bar
    tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.32), Inches(12.1), Inches(0.85))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = title
    p.font.size = Pt(24)
    p.font.bold = True
    p.font.color.rgb = RGBColor(0x18, 0x20, 0x2C)
    if subtitle:
        p2 = tf.add_paragraph()
        p2.text = subtitle
        p2.font.size = Pt(12)
        p2.font.color.rgb = RGBColor(0x5B, 0x67, 0x78)

    palettes = [
        (RGBColor(0xEA, 0xF1, 0xFA), RGBColor(0x4B, 0x7A, 0xC7), RGBColor(0x2F, 0x5A, 0xA8)),
        (RGBColor(0xE8, 0xF5, 0xEE), RGBColor(0x3D, 0x99, 0x70), RGBColor(0x26, 0x73, 0x52)),
        (RGBColor(0xFB, 0xF0, 0xE4), RGBColor(0xD6, 0x8A, 0x38), RGBColor(0xA8, 0x62, 0x1D)),
        (RGBColor(0xF3, 0xEC, 0xF8), RGBColor(0x8A, 0x63, 0xB8), RGBColor(0x64, 0x3F, 0x94)),
    ]

    count = max(1, len(layers))
    top_y = 1.35
    gap = 0.24
    band_h = min(1.82, (5.75 - gap * (count - 1)) / count)

    for idx, layer in enumerate(layers):
        fill_c, stroke_c, badge_c = palettes[idx % len(palettes)]
        y = top_y + idx * (band_h + gap)
        band = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.65), Inches(y), Inches(12.03), Inches(band_h))
        band.fill.solid()
        band.fill.fore_color.rgb = fill_c
        band.line.color.rgb = stroke_c
        band.line.width = Pt(1.5)

        pill = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.85), Inches(y + 0.14), Inches(2.9), Inches(0.34))
        pill.fill.solid()
        pill.fill.fore_color.rgb = badge_c
        pill.line.fill.background()
        ptf = pill.text_frame
        ptf.paragraphs[0].text = str(layer.get("name") or f"Layer {idx + 1}")
        ptf.paragraphs[0].font.size = Pt(11.5)
        ptf.paragraphs[0].font.bold = True
        ptf.paragraphs[0].font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

        nodes = list(layer.get("nodes") or [])[:5]
        if nodes:
            card_gap = 0.16
            avail = 11.63 - card_gap * (len(nodes) - 1)
            cw = avail / len(nodes)
            for n_idx, node in enumerate(nodes):
                cx = 0.85 + n_idx * (cw + card_gap)
                card = slide.shapes.add_shape(
                    MSO_SHAPE.ROUNDED_RECTANGLE,
                    Inches(cx),
                    Inches(y + 0.58),
                    Inches(cw),
                    Inches(max(0.68, band_h - 0.72)),
                )
                card.fill.solid()
                card.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                card.line.color.rgb = stroke_c
                card.line.width = Pt(0.9)
                ctf = card.text_frame
                ctf.word_wrap = True
                cp = ctf.paragraphs[0]
                cp.alignment = PP_ALIGN.CENTER
                cp.text = str(node.get("title") or "")
                cp.font.size = Pt(12)
                cp.font.bold = True
                cp.font.color.rgb = RGBColor(0x18, 0x20, 0x2C)
                if node.get("detail"):
                    cp2 = ctf.add_paragraph()
                    cp2.alignment = PP_ALIGN.CENTER
                    cp2.text = str(node.get("detail"))
                    cp2.font.size = Pt(10)
                    cp2.font.color.rgb = RGBColor(0x5B, 0x67, 0x78)

    prs.save(str(out_path))
    return True


def _draw_kpi_dashboard_pptx(
    title: str,
    subtitle: str,
    kpis: list[dict[str, Any]],
    bars: list[dict[str, Any]],
    source_note: str,
    out_path: Path,
) -> bool:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.32), Inches(12.1), Inches(0.8))
    tf = tb.text_frame
    p = tf.paragraphs[0]
    p.text = title
    p.font.size = Pt(22)
    p.font.bold = True
    p.font.color.rgb = RGBColor(0x18, 0x20, 0x2C)
    if subtitle:
        p2 = tf.add_paragraph()
        p2.text = subtitle
        p2.font.size = Pt(11.5)
        p2.font.color.rgb = RGBColor(0x5B, 0x67, 0x78)

    kpi_colors = [
        RGBColor(0x2F, 0x5A, 0xA8),
        RGBColor(0x26, 0x73, 0x52),
        RGBColor(0xC7, 0x6D, 0x22),
        RGBColor(0x8A, 0x4B, 0x76),
    ]
    if kpis:
        shown = kpis[:4]
        kgap = 0.22
        kw = (12.1 - kgap * (len(shown) - 1)) / len(shown)
        for idx, kpi in enumerate(shown):
            kx = 0.6 + idx * (kw + kgap)
            card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(kx), Inches(1.25), Inches(kw), Inches(1.32))
            card.fill.solid()
            card.fill.fore_color.rgb = RGBColor(0xF8, 0xFA, 0xFC)
            card.line.color.rgb = RGBColor(0xDC, 0xE2, 0xEC)
            ktf = card.text_frame
            ktf.word_wrap = True
            kp1 = ktf.paragraphs[0]
            kp1.alignment = PP_ALIGN.CENTER
            kp1.text = str(kpi.get("value") or "")
            kp1.font.size = Pt(24)
            kp1.font.bold = True
            kp1.font.color.rgb = kpi_colors[idx % len(kpi_colors)]
            kp2 = ktf.add_paragraph()
            kp2.alignment = PP_ALIGN.CENTER
            kp2.text = str(kpi.get("label") or "")
            kp2.font.size = Pt(11)
            kp2.font.bold = True
            kp2.font.color.rgb = RGBColor(0x22, 0x2B, 0x38)
            if kpi.get("sublabel"):
                kp3 = ktf.add_paragraph()
                kp3.alignment = PP_ALIGN.CENTER
                kp3.text = str(kpi["sublabel"])
                kp3.font.size = Pt(9.5)
                kp3.font.color.rgb = RGBColor(0x64, 0x70, 0x80)

    if bars:
        shown_bars = bars[:7]
        max_v = max((float(b.get("value") or 0) for b in shown_bars), default=1.0) or 1.0
        by_top = 2.85
        row_h = min(0.54, 3.7 / max(1, len(shown_bars)))
        for idx, b in enumerate(shown_bars):
            y = by_top + idx * row_h
            lbl = slide.shapes.add_textbox(Inches(0.6), Inches(y), Inches(3.2), Inches(row_h - 0.06))
            lp = lbl.text_frame.paragraphs[0]
            lp.text = str(b.get("label") or "")
            lp.font.size = Pt(11)
            lp.font.color.rgb = RGBColor(0x1E, 0x26, 0x33)

            val = float(b.get("value") or 0)
            bar_w = max(0.25, (val / max_v) * 7.2)
            bar = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(3.9), Inches(y + 0.06), Inches(bar_w), Inches(row_h - 0.16))
            bar.fill.solid()
            bar.fill.fore_color.rgb = kpi_colors[idx % len(kpi_colors)]
            bar.line.fill.background()

            val_box = slide.shapes.add_textbox(Inches(3.9 + bar_w + 0.1), Inches(y), Inches(1.5), Inches(row_h - 0.06))
            vp = val_box.text_frame.paragraphs[0]
            vp.text = f"{val:g}{b.get('unit') or ''}"
            vp.font.size = Pt(11)
            vp.font.bold = True
            vp.font.color.rgb = RGBColor(0x18, 0x20, 0x2C)

    if source_note:
        foot = slide.shapes.add_textbox(Inches(0.6), Inches(6.95), Inches(12.1), Inches(0.35))
        fp = foot.text_frame.paragraphs[0]
        fp.text = source_note
        fp.font.size = Pt(9.5)
        fp.font.color.rgb = RGBColor(0x6B, 0x76, 0x85)

    prs.save(str(out_path))
    return True


def _kpi_svg_preview(title: str, subtitle: str, kpis: list[dict[str, Any]], bars: list[dict[str, Any]], source_note: str) -> str:
    w = 960
    h = 460
    colors = ["#2F5AA8", "#267352", "#C76D22", "#8A4B76"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" '
        f'style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',sans-serif;background:#FFFFFF;">',
        f'<rect x="1" y="1" width="{w-2}" height="{h-2}" rx="12" fill="#FFFFFF" stroke="#E2E6EC"/>',
        f'<text x="32" y="38" font-size="18" font-weight="700" fill="#18202C">{_esc(title)}</text>',
    ]
    if subtitle:
        parts.append(f'<text x="32" y="58" font-size="12" fill="#5B6778">{_esc(subtitle)}</text>')
    if kpis:
        shown = kpis[:4]
        kw = (w - 64 - 16 * (len(shown) - 1)) / len(shown)
        for i, k in enumerate(shown):
            kx = 32 + i * (kw + 16)
            parts.append(f'<rect x="{kx:.1f}" y="76" width="{kw:.1f}" height="84" rx="10" fill="#F8FAFC" stroke="#DCE2EC"/>')
            parts.append(f'<text x="{kx+kw/2:.1f}" y="114" text-anchor="middle" font-size="22" font-weight="800" fill="{colors[i%4]}">{_esc(k.get("value"))}</text>')
            parts.append(f'<text x="{kx+kw/2:.1f}" y="138" text-anchor="middle" font-size="11.5" font-weight="600" fill="#253040">{_esc(k.get("label"))}</text>')
    if bars:
        shown_b = bars[:6]
        max_v = max((float(b.get("value") or 0) for b in shown_b), default=1.0) or 1.0
        for i, b in enumerate(shown_b):
            y = 188 + i * 38
            val = float(b.get("value") or 0)
            bw = max(18, (val / max_v) * 520)
            parts.append(f'<text x="32" y="{y+18}" font-size="12" fill="#253040">{_esc(str(b.get("label") or "")[:28])}</text>')
            parts.append(f'<rect x="290" y="{y+4}" width="{bw:.1f}" height="20" rx="5" fill="{colors[i%4]}"/>')
            parts.append(f'<text x="{290+bw+8:.1f}" y="{y+18}" font-size="12" font-weight="700" fill="#18202C">{val:g}{_esc(b.get("unit") or "")}</text>')
    if source_note:
        parts.append(f'<text x="32" y="{h-18}" font-size="10.5" fill="#6B7685">{_esc(source_note)}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def handle_tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "ppt_probe_host":
        return _probe_ppt()
    if name == "ppt_draw_diagram_slide":
        title = str(arguments.get("title") or "Architecture Slide")
        subtitle = str(arguments.get("subtitle") or "")
        layers = list(arguments.get("layers") or [])
        out_dir = _resolve_output_dir(arguments.get("output_dir"))
        stem = _safe_slug(title)
        pptx_path = out_dir / f"{stem}.pptx"
        _draw_architecture_pptx(title, subtitle, layers, pptx_path)
        from mcp_bridges.visio_mcp_server import _render_architecture_svg

        svg_code = _render_architecture_svg(title, layers, subtitle=subtitle)
        svg_path = out_dir / f"{stem}.svg"
        svg_path.write_text(svg_code, encoding="utf-8")
        return {
            "engine": "python_pptx_native_shapes",
            "pptx_path": str(pptx_path),
            "pptx_filename": pptx_path.name,
            "svg_path": str(svg_path),
            "svg_filename": svg_path.name,
            "slide_count": 1,
            "svg": svg_code,
        }
    if name == "ppt_draw_kpi_dashboard":
        title = str(arguments.get("title") or "KPI Benchmark Dashboard")
        subtitle = str(arguments.get("subtitle") or "")
        kpis = list(arguments.get("kpis") or [])
        bars = list(arguments.get("bars") or [])
        source_note = str(arguments.get("source_note") or "")
        out_dir = _resolve_output_dir(arguments.get("output_dir"))
        stem = _safe_slug(title)
        pptx_path = out_dir / f"{stem}.pptx"
        _draw_kpi_dashboard_pptx(title, subtitle, kpis, bars, source_note, pptx_path)
        svg_code = _kpi_svg_preview(title, subtitle, kpis, bars, source_note)
        svg_path = out_dir / f"{stem}.svg"
        svg_path.write_text(svg_code, encoding="utf-8")
        return {
            "engine": "python_pptx_native_shapes",
            "pptx_path": str(pptx_path),
            "pptx_filename": pptx_path.name,
            "svg_path": str(svg_path),
            "svg_filename": svg_path.name,
            "slide_count": 1,
            "svg": svg_code,
        }
    raise ValueError(f"unknown_tool:{name}")


def dispatch_rpc(request: dict[str, Any]) -> dict[str, Any] | None:
    req_id = request.get("id")
    method = request.get("method")
    params = request.get("params") or {}
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": SERVER_INFO["protocolVersion"],
                "serverInfo": {"name": SERVER_INFO["name"], "version": SERVER_INFO["version"]},
                "capabilities": {"tools": {}},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SCHEMA}}
    if method == "tools/call":
        try:
            res = handle_tool_call(str(params.get("name") or ""), dict(params.get("arguments") or {}))
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "structuredContent": res,
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve_stdio() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = dispatch_rpc(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def serve_http(host: str, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(length, 2_000_000))
            try:
                req = json.loads(raw.decode("utf-8"))
                resp = dispatch_rpc(req) or {"jsonrpc": "2.0", "result": {}}
                body = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                err = json.dumps({"error": str(exc)}).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((host, port), Handler)
    sys.stderr.write(f"[adrs-local-ppt-mcp] listening on http://{host}:{port}/mcp\n")
    server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="ADRS Local Microsoft PowerPoint MCP Server")
    parser.add_argument("--http", help="Optional local bind address host:port (e.g. 127.0.0.1:8766)")
    args = parser.parse_args()
    if args.http:
        host, _, port_s = args.http.partition(":")
        serve_http(host or "127.0.0.1", int(port_s or "8766"))
    else:
        serve_stdio()


if __name__ == "__main__":
    main()
