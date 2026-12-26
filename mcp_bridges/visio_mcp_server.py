#!/usr/bin/env python3
"""Local Windows Microsoft Visio MCP Server (JSON-RPC 2.0 over stdio or local HTTP).

Supports:
- Native Microsoft Visio COM automation via ``win32com.client`` when Visio is installed on Windows.
- Deterministic publication-grade SVG vector diagram generation when Visio is absent or headless.

Tools exposed:
- ``visio_draw_architecture``: Multi-layer co-design architecture diagram (editable .vsdx + .svg).
- ``visio_draw_flowchart``: Process / workflow / research pipeline flowchart (SVG only).
- ``visio_list_stencils``: Probes local Microsoft Visio COM availability and stencil catalog.
- ``visio_export_svg``: Exports a local .vsdx drawing inside the workspace export directory to SVG.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import threading
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVER_INFO = {
    "name": "adrs-local-visio-mcp",
    "version": "1.0.0",
    "protocolVersion": "2024-11-05",
}

DEFAULT_EXPORT_DIR = Path(__file__).resolve().parents[1] / "exports" / "diagrams"

LAYER_PALETTES = [
    {"fill": "#EAF1FA", "stroke": "#4B7AC7", "badge": "#2F5AA8", "card": "#FFFFFF", "text": "#17253B"},
    {"fill": "#E8F5EE", "stroke": "#3D9970", "badge": "#267352", "card": "#FFFFFF", "text": "#143025"},
    {"fill": "#FBF0E4", "stroke": "#D68A38", "badge": "#A8621D", "card": "#FFFFFF", "text": "#3A2311"},
    {"fill": "#F3ECF8", "stroke": "#8A63B8", "badge": "#643F94", "card": "#FFFFFF", "text": "#2A1B3D"},
]

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "visio_draw_architecture",
        "description": "Draw a publication-grade layered architecture diagram in local Microsoft Visio (.vsdx) and/or vector SVG.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Diagram headline."},
                "subtitle": {"type": "string", "description": "Optional sub-caption or scope note."},
                "layers": {
                    "type": "array",
                    "description": "Ordered top-to-bottom architecture layers.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "tag": {"type": "string"},
                            "nodes": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "title": {"type": "string"},
                                        "detail": {"type": "string"},
                                    },
                                    "required": ["title"],
                                },
                            },
                        },
                        "required": ["name", "nodes"],
                    },
                },
                "side_notes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional [left, right] vertical co-design / feedback annotations.",
                },
                "prefer_com": {"type": "boolean", "default": True},
                "output_dir": {"type": "string"},
            },
            "required": ["title", "layers"],
        },
    },
    {
        "name": "visio_draw_flowchart",
        "description": "Draw a directed workflow as vector SVG only. Native Visio flowcharts are unavailable.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "subtitle": {"type": "string"},
                "nodes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "label": {"type": "string"},
                            "detail": {"type": "string"},
                            "kind": {"type": "string", "enum": ["start", "process", "decision", "data", "end"]},
                        },
                        "required": ["id", "label"],
                    },
                },
                "edges": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "source": {"type": "string"},
                            "target": {"type": "string"},
                            "label": {"type": "string"},
                        },
                        "required": ["source", "target"],
                    },
                },
                "output_dir": {"type": "string"},
            },
            "required": ["title", "nodes"],
        },
    },
    {
        "name": "visio_list_stencils",
        "description": "Check local Microsoft Visio COM availability, version, and recommended diagram stencils.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "visio_export_svg",
        "description": "Export a .vsdx file inside the diagram export folder to SVG using local Microsoft Visio COM.",
        "inputSchema": {
            "type": "object",
            "properties": {"vsdx_path": {"type": "string"}},
            "required": ["vsdx_path"],
        },
    },
]


def _safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fff-]+", "-", str(name or "diagram")).strip("-")
    return (cleaned[:40] or "diagram") + "-" + uuid.uuid4().hex


def _resolve_output_dir(raw: str | None) -> Path:
    base = DEFAULT_EXPORT_DIR.resolve()
    candidate = Path(raw).resolve() if raw else base
    if not candidate.is_relative_to(base):
        raise ValueError("output_dir_outside_diagram_root")
    candidate.mkdir(mode=0o700, parents=True, exist_ok=True)
    return candidate


def _architecture_layout(layers, *, max_layers=6):
    if not layers:
        raise ValueError("architecture_layers_required")
    shown = [{**layer, "nodes": list(layer.get("nodes") or [])[:5]} for layer in layers[:max_layers]]
    count = sum(len(layer["nodes"]) for layer in shown)
    dropped = sum(len(layer.get("nodes") or []) for layer in layers) - count
    return shown, {
        "layer_count": len(shown), "node_count": count,
        "truncated_items": {"layers": len(layers) - len(shown), "nodes": dropped},
    }


def _flow_layout(nodes, edges):
    ids = {str(n.get("id") or "") for n in nodes}
    if not nodes or "" in ids or len(ids) != len(nodes) or any(not n.get("label") for n in nodes):
        raise ValueError("flowchart_requires_unique_ids_and_labels")
    if not edges:
        edges = [{"source": a["id"], "target": b["id"]} for a, b in zip(nodes, nodes[1:])]
    for edge in edges:
        source, target = str(edge.get("source")), str(edge.get("target"))
        if source not in ids or target not in ids or source == target:
            raise ValueError("unsupported_flowchart_edge")
    return edges


_COM_LOCK = threading.Lock()


@contextmanager
def _com_apartment():
    import pythoncom

    with _COM_LOCK:
        pythoncom.CoInitialize()
        try:
            yield
        finally:
            pythoncom.CoUninitialize()


@contextmanager
def _visio_document(source: Path | None = None):
    # Use an independent instance. Never close a user's active document or application.
    with _com_apartment():
        import win32com.client

        app = win32com.client.DispatchEx("Visio.Application")
        try:
            app.Visible = False
            doc = app.Documents.Open(str(source)) if source else app.Documents.Add("")
            try:
                yield doc
            finally:
                try:
                    if source is None:
                        doc.Saved = True  # Discard incomplete drawings without a save prompt.
                finally:
                    doc.Close()
        finally:
            app.Quit()


def _probe_visio_com() -> dict[str, Any]:
    if sys.platform != "win32":
        return {
            "visio_com_available": False,
            "reason": "non_windows_host",
            "fallback": "native_vector_svg",
            "recommended_stencils": ["BASIC_M.VSSX", "BASFLO_M.VSSX", "PERIPH_M.VSSX"],
        }
    try:
        import win32com.client  # type: ignore
        import winreg

        installed = False
        for root in (winreg.HKEY_CLASSES_ROOT,):
            try:
                with winreg.OpenKey(root, "Visio.Application"):
                    installed = True
                    break
            except OSError:
                continue
        if not installed:
            return {
                "visio_com_available": False,
                "pywin32_installed": True,
                "reason": "visio_not_registered",
                "fallback": "native_vector_svg",
                "recommended_stencils": ["BASIC_M.VSSX", "BASFLO_M.VSSX", "NETW_M.VSSX"],
            }
        # Only inspect running instance or confirm COM ProgID without forcefully opening UI windows
        version = None
        try:
            with _com_apartment():
                running = win32com.client.GetActiveObject("Visio.Application")
                version = str(getattr(running, "Version", "installed"))
                del running
        except Exception:
            version = "registered (cold start)"
        return {
            "visio_com_available": True,
            "pywin32_installed": True,
            "visio_version": version,
            "fallback": "native_vector_svg",
            "recommended_stencils": ["BASIC_M.VSSX", "BASFLO_M.VSSX", "SERVER_M.VSSX", "NETW_M.VSSX"],
        }
    except ImportError:
        return {
            "visio_com_available": False,
            "pywin32_installed": False,
            "reason": "pywin32_missing",
            "fallback": "native_vector_svg",
            "recommended_stencils": ["BASIC_M.VSSX", "BASFLO_M.VSSX"],
        }


def _esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=True)


def _render_architecture_svg(
    title: str,
    layers: list[dict[str, Any]],
    subtitle: str = "",
    side_notes: list[str] | None = None,
) -> str:
    width = 1080
    side_pad = 92 if side_notes else 36
    inner_w = width - side_pad * 2
    header_h = 84 if subtitle else 62
    layer_gap = 20
    layer_h = 114
    total_h = header_h + len(layers) * (layer_h + layer_gap) + 40

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {total_h}" width="100%" '
        f'style="font-family: -apple-system, BlinkMacSystemFont, \'PingFang SC\', \'Microsoft YaHei\', sans-serif; background:#FFFFFF;">',
        "<defs>",
        '<marker id="v-arrow-down" viewBox="0 0 10 10" refX="5" refY="8" markerWidth="7" markerHeight="7" orient="auto">'
        '<path d="M 1 1 L 5 9 L 9 1 z" fill="#5A6C84"/></marker>',
        '<marker id="v-arrow-up" viewBox="0 0 10 10" refX="5" refY="2" markerWidth="7" markerHeight="7" orient="auto">'
        '<path d="M 1 9 L 5 1 L 9 9 z" fill="#5A6C84"/></marker>',
        "</defs>",
        f'<rect x="1" y="1" width="{width-2}" height="{total_h-2}" rx="14" fill="#FFFFFF" stroke="#E2E6EC" stroke-width="1.2"/>',
        f'<text x="{width/2}" y="36" text-anchor="middle" font-size="20" font-weight="700" fill="#18202C">{_esc(title)}</text>',
    ]
    if subtitle:
        parts.append(
            f'<text x="{width/2}" y="58" text-anchor="middle" font-size="12.5" fill="#5B6778">{_esc(subtitle)}</text>'
        )

    y_start = header_h
    for idx, layer in enumerate(layers):
        pal = LAYER_PALETTES[idx % len(LAYER_PALETTES)]
        ly = y_start + idx * (layer_h + layer_gap)
        nodes = layer.get("nodes") or []
        layer_name = str(layer.get("name") or f"Layer {idx + 1}")
        layer_tag = str(layer.get("tag") or "")

        parts.append(
            f'<rect x="{side_pad}" y="{ly}" width="{inner_w}" height="{layer_h}" rx="12" '
            f'fill="{pal["fill"]}" stroke="{pal["stroke"]}" stroke-width="1.5"/>'
        )
        parts.append(
            f'<rect x="{side_pad + 14}" y="{ly + 11}" width="{min(260, max(120, len(layer_name)*14 + 28))}" height="24" '
            f'rx="6" fill="{pal["badge"]}"/>'
        )
        parts.append(
            f'<text x="{side_pad + 26}" y="{ly + 27}" font-size="12.5" font-weight="700" fill="#FFFFFF">{_esc(layer_name)}</text>'
        )
        if layer_tag:
            parts.append(
                f'<text x="{side_pad + inner_w - 16}" y="{ly + 27}" text-anchor="end" font-size="11.5" '
                f'font-weight="600" fill="{pal["badge"]}">{_esc(layer_tag)}</text>'
            )

        if nodes:
            card_gap = 12
            avail_w = inner_w - 28 - card_gap * (len(nodes) - 1)
            card_w = avail_w / len(nodes)
            for n_idx, node in enumerate(nodes):
                cx = side_pad + 14 + n_idx * (card_w + card_gap)
                cy = ly + 44
                ch = 58
                ntitle = str(node.get("title") or "")[:36]
                ndetail = str(node.get("detail") or "")[:44]
                parts.append(
                    f'<rect x="{cx:.1f}" y="{cy}" width="{card_w:.1f}" height="{ch}" rx="8" '
                    f'fill="{pal["card"]}" stroke="{pal["stroke"]}" stroke-opacity="0.42" stroke-width="1"/>'
                )
                parts.append(
                    f'<text x="{cx + card_w/2:.1f}" y="{cy + (25 if ndetail else 34)}" text-anchor="middle" '
                    f'font-size="13" font-weight="700" fill="{pal["text"]}">{_esc(ntitle)}</text>'
                )
                if ndetail:
                    parts.append(
                        f'<text x="{cx + card_w/2:.1f}" y="{cy + 44}" text-anchor="middle" '
                        f'font-size="11" fill="#5A6675">{_esc(ndetail)}</text>'
                    )

        if idx < len(layers) - 1:
            ay1 = ly + layer_h + 2
            ay2 = ly + layer_h + layer_gap - 2
            parts.append(
                f'<line x1="{width/2}" y1="{ay1}" x2="{width/2}" y2="{ay2}" '
                f'stroke="#5A6C84" stroke-width="1.8" marker-end="url(#v-arrow-down)"/>'
            )

    if side_notes and layers:
        rail_top = y_start + 12
        rail_bot = y_start + len(layers) * layer_h + (len(layers) - 1) * layer_gap - 12
        left_note = side_notes[0] if len(side_notes) >= 1 else ""
        right_note = side_notes[1] if len(side_notes) >= 2 else left_note
        if left_note:
            lx = 44
            parts.append(
                f'<line x1="{lx}" y1="{rail_top}" x2="{lx}" y2="{rail_bot}" stroke="#5A6C84" '
                f'stroke-width="2" stroke-dasharray="5 3" marker-start="url(#v-arrow-up)" marker-end="url(#v-arrow-down)"/>'
            )
            mid_y = (rail_top + rail_bot) / 2
            parts.append(
                f'<text x="{lx - 14}" y="{mid_y}" text-anchor="middle" font-size="12" font-weight="600" '
                f'fill="#3A4B63" transform="rotate(-90 {lx - 14} {mid_y})">{_esc(left_note)}</text>'
            )
        if right_note:
            rx = width - 44
            parts.append(
                f'<line x1="{rx}" y1="{rail_top}" x2="{rx}" y2="{rail_bot}" stroke="#5A6C84" '
                f'stroke-width="2" stroke-dasharray="5 3" marker-start="url(#v-arrow-up)" marker-end="url(#v-arrow-down)"/>'
            )
            mid_y = (rail_top + rail_bot) / 2
            parts.append(
                f'<text x="{rx + 18}" y="{mid_y}" text-anchor="middle" font-size="12" font-weight="600" '
                f'fill="#3A4B63" transform="rotate(90 {rx + 18} {mid_y})">{_esc(right_note)}</text>'
            )

    parts.append("</svg>")
    return "\n".join(parts)


def _render_flowchart_svg(
    title: str,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    subtitle: str = "",
) -> str:
    cols = min(4, max(2, len(nodes)))
    rows = (len(nodes) + cols - 1) // cols
    cell_w, cell_h = 240, 118
    pad_x, pad_y = 48, 86
    width = pad_x * 2 + cols * cell_w
    height = pad_y + rows * cell_h + 44

    pos: dict[str, tuple[float, float]] = {}
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" '
        f'style="font-family: -apple-system, BlinkMacSystemFont, \'PingFang SC\', \'Microsoft YaHei\', sans-serif; background:#FFFFFF;">',
        "<defs>"
        '<marker id="f-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#4B6B8A"/></marker>'
        "</defs>",
        f'<rect x="1" y="1" width="{width-2}" height="{height-2}" rx="14" fill="#FFFFFF" stroke="#E2E6EC" stroke-width="1.2"/>',
        f'<text x="{width/2}" y="36" text-anchor="middle" font-size="19" font-weight="700" fill="#18202C">{_esc(title)}</text>',
    ]
    if subtitle:
        parts.append(
            f'<text x="{width/2}" y="58" text-anchor="middle" font-size="12" fill="#5B6778">{_esc(subtitle)}</text>'
        )

    for idx, node in enumerate(nodes):
        r = idx // cols
        c = idx % cols if r % 2 == 0 else (cols - 1 - (idx % cols))
        cx = pad_x + c * cell_w + cell_w / 2
        cy = pad_y + r * cell_h + cell_h / 2 - 8
        pos[str(node["id"])] = (cx, cy)

    eff_edges = edges or [
        {"source": str(nodes[i]["id"]), "target": str(nodes[i + 1]["id"])}
        for i in range(len(nodes) - 1)
    ]
    for edge in eff_edges:
        s = pos.get(str(edge.get("source")))
        t = pos.get(str(edge.get("target")))
        if not s or not t:
            continue
        sx, sy = s
        tx, ty = t
        dx = tx - sx
        dy = ty - sy
        if abs(dx) >= abs(dy):
            x1 = sx + (92 if dx > 0 else -92)
            x2 = tx + (-96 if dx > 0 else 96)
            y1, y2 = sy, ty
        else:
            x1, x2 = sx, tx
            y1 = sy + (30 if dy > 0 else -30)
            y2 = ty + (-34 if dy > 0 else 34)
        parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="#4B6B8A" stroke-width="1.8" marker-end="url(#f-arrow)"/>'
        )
        if edge.get("label"):
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2 - 6
            parts.append(
                f'<text x="{mx:.1f}" y="{my:.1f}" text-anchor="middle" font-size="11" fill="#4B6B8A" font-weight="600">{_esc(edge["label"])}</text>'
            )

    kind_style = {
        "start": ("#E8F5EE", "#2F855A", 28),
        "end": ("#FCEEEE", "#C54A4A", 28),
        "decision": ("#FFF6E5", "#C77D1F", 10),
        "data": ("#F3ECF8", "#7B53AE", 10),
        "process": ("#EAF1FA", "#3B6CB7", 10),
    }
    for node in nodes:
        nid = str(node["id"])
        cx, cy = pos[nid]
        kind = str(node.get("kind") or "process")
        fill, stroke, rx = kind_style.get(kind, kind_style["process"])
        w, h = 184, 58
        parts.append(
            f'<rect x="{cx - w/2:.1f}" y="{cy - h/2:.1f}" width="{w}" height="{h}" rx="{rx}" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>'
        )
        detail = str(node.get("detail") or "")[:28]
        parts.append(
            f'<text x="{cx:.1f}" y="{cy + (-4 if detail else 5):.1f}" text-anchor="middle" '
            f'font-size="13" font-weight="700" fill="#18202C">{_esc(str(node.get("label") or "")[:22])}</text>'
        )
        if detail:
            parts.append(
                f'<text x="{cx:.1f}" y="{cy + 14:.1f}" text-anchor="middle" font-size="10.5" fill="#526070">{_esc(detail)}</text>'
            )
    parts.append("</svg>")
    return "\n".join(parts)


def _try_draw_visio_com_architecture(
    title: str,
    layers: list[dict[str, Any]],
    vsdx_path: Path,
) -> tuple[bool, str | None]:
    if sys.platform != "win32":
        return False, "non_windows"
    probe = _probe_visio_com()
    if not probe.get("visio_com_available"):
        return False, str(probe.get("reason") or "visio_unavailable")
    try:
        with _visio_document() as doc:
            page = doc.Pages.Item(1)
            page_w = 11.0
            page_h = 8.5
            title_shape = page.DrawRectangle(0.6, page_h - 0.85, page_w - 0.6, page_h - 0.35)
            title_shape.Text = title
            title_shape.Cells("LinePattern").FormulaU = "0"
            title_shape.Cells("FillPattern").FormulaU = "0"

            layer_count = max(1, len(layers))
            band_h = min(1.85, (page_h - 1.6) / layer_count - 0.25)
            for idx, layer in enumerate(layers):
                y_top = page_h - 1.15 - idx * (band_h + 0.25)
                y_bot = y_top - band_h
                band = page.DrawRectangle(0.7, y_bot, page_w - 0.7, y_top)
                band.Text = str(layer.get("name") or f"Layer {idx+1}")
                nodes = layer["nodes"]
                if nodes:
                    nw = (page_w - 2.0) / len(nodes)
                    for n_idx, node in enumerate(nodes):
                        x1 = 0.95 + n_idx * nw
                        x2 = x1 + nw - 0.16
                        box = page.DrawRectangle(x1, y_bot + 0.15, x2, y_top - 0.42)
                        box.Text = f"{node.get('title', '')}\n{node.get('detail', '')}".strip()

            doc.SaveAs(str(vsdx_path))
        return True, None
    except Exception as exc:
        return False, type(exc).__name__


def handle_tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "visio_list_stencils":
        return _probe_visio_com()

    if name == "visio_draw_architecture":
        title = str(arguments.get("title") or "Architecture Diagram")
        subtitle = str(arguments.get("subtitle") or "")
        layers, counts = _architecture_layout(list(arguments.get("layers") or []))
        side_notes = list(arguments.get("side_notes") or [])
        counts["truncated_items"]["side_notes"] = max(0, len(side_notes) - 2)
        out_dir = _resolve_output_dir(arguments.get("output_dir"))
        stem = _safe_slug(title)
        svg_path = out_dir / f"{stem}.svg"
        vsdx_path = out_dir / f"{stem}.vsdx"
        svg_code = _render_architecture_svg(title, layers, subtitle=subtitle, side_notes=side_notes)
        svg_path.write_text(svg_code, encoding="utf-8")

        com_ok, com_note = (False, "skipped")
        if arguments.get("prefer_com", True):
            com_ok, com_note = _try_draw_visio_com_architecture(title, layers, vsdx_path)
            com_ok = com_ok and vsdx_path.is_file()
        return {
            "engine": "microsoft_visio_com" if com_ok else "visio_compatible_svg",
            "visio_com_used": com_ok,
            "com_note": com_note,
            "vsdx_path": str(vsdx_path) if com_ok and vsdx_path.exists() else None,
            "svg_path": str(svg_path),
            "svg_filename": svg_path.name,
            "vsdx_filename": vsdx_path.name if com_ok and vsdx_path.exists() else None,
            "editable_vsdx": com_ok,
            **counts,
            "svg": svg_code,
        }

    if name == "visio_draw_flowchart":
        title = str(arguments.get("title") or "Flowchart")
        subtitle = str(arguments.get("subtitle") or "")
        nodes = list(arguments.get("nodes") or [])
        edges = _flow_layout(nodes, list(arguments.get("edges") or []))
        out_dir = _resolve_output_dir(arguments.get("output_dir"))
        stem = _safe_slug(title)
        svg_path = out_dir / f"{stem}.svg"
        svg_code = _render_flowchart_svg(title, nodes, edges, subtitle=subtitle)
        svg_path.write_text(svg_code, encoding="utf-8")
        return {
            "engine": "svg",
            "visio_com_used": False,
            "svg_path": str(svg_path),
            "svg_filename": svg_path.name,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "editable_vsdx": False,
            "com_note": "flowchart_svg_only",
            "truncated_items": {"nodes": 0, "edges": 0},
            "svg": svg_code,
        }

    if name == "visio_export_svg":
        raw_path = Path(str(arguments.get("vsdx_path") or "")).resolve()
        base = DEFAULT_EXPORT_DIR.resolve()
        if not raw_path.is_relative_to(base) or raw_path.suffix.lower() != ".vsdx" or not raw_path.is_file():
            raise ValueError("invalid_diagram_vsdx")
        probe = _probe_visio_com()
        if not probe.get("visio_com_available"):
            raise ValueError(f"visio_com_unavailable:{probe.get('reason')}")
        out_svg = raw_path.with_name(_safe_slug(raw_path.stem) + ".svg")
        with _visio_document(raw_path) as doc:
            doc.Pages.Item(1).Export(str(out_svg))
        return {"svg_path": str(out_svg), "svg_filename": out_svg.name}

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
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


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
    sys.stderr.write(f"[adrs-local-visio-mcp] listening on http://{host}:{port}/mcp\n")
    server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="ADRS Local Microsoft Visio MCP Server")
    parser.add_argument("--http", help="Optional local bind address host:port (e.g. 127.0.0.1:8765)")
    args = parser.parse_args()
    if args.http:
        host, _, port_s = args.http.partition(":")
        serve_http(host or "127.0.0.1", int(port_s or "8765"))
    else:
        serve_stdio()


if __name__ == "__main__":
    main()
