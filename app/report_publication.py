"""Publication data derives solely from the reviewed reader view, never the run log."""
from __future__ import annotations

import base64
import io
import json
import re
from dataclasses import dataclass, field
from math import isfinite
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from PIL import Image, UnidentifiedImageError


@dataclass
class InlineRun:
    kind: str  # 'text' | 'strong' | 'em' | 'code' | 'link'
    text: str
    href: str = ""


@dataclass
class Block:
    kind: str
    text: str = ""
    rows: list[list[str]] = field(default_factory=list)
    png: bytes | None = None
    series: list[tuple[str, float | int]] = field(default_factory=list)
    note: str = ""
    runs: list[InlineRun] = field(default_factory=list)
    items: list[tuple[str, list[InlineRun]]] = field(default_factory=list)
    language: str = ""
    visual_summary: str = ""


@dataclass
class Section:
    title: str
    blocks: list[Block] = field(default_factory=list)
    links: dict[str, str] = field(default_factory=dict)


@dataclass
class Publication:
    title: str
    sections: list[Section]
    sources: dict[str, tuple[str, str]]
    language: str = "zh"
    crawl_summary: dict = field(default_factory=dict)
    verification_summary: dict = field(default_factory=dict)
    generated_at: str = ""
    subtitle: str = ""


def safe_url(url: str) -> str:
    try:
        target = urlsplit(url)
        if (target.scheme in {"https", "http"} and target.hostname and target.username is None
                and not any(ord(c) < 33 or c in '<>"\\' for c in url)):
            return url
    except (TypeError, ValueError):
        pass
    return ""


def _inline_with_runs(node) -> tuple[str, list[InlineRun]]:
    """Extract both plain visible text and safe structured inline AST runs (strong/em/code/link)."""
    runs: list[InlineRun] = []
    plain_parts: list[str] = []
    strong = 0
    em = 0
    href = ""
    for child in node.children or []:
        ctype = child.type
        if ctype == "strong_open":
            strong += 1
        elif ctype == "strong_close":
            strong = max(0, strong - 1)
        elif ctype == "em_open":
            em += 1
        elif ctype == "em_close":
            em = max(0, em - 1)
        elif ctype == "link_open":
            href = safe_url(child.attrGet("href") or "")
        elif ctype == "link_close":
            href = ""
        elif ctype == "code_inline":
            val = child.content
            if val:
                plain_parts.append(val)
                runs.append(InlineRun("code", val))
        elif ctype in {"hardbreak", "softbreak"}:
            plain_parts.append(" ")
            runs.append(InlineRun("text", " "))
        elif ctype == "text":
            val = re.sub(r"\[citation:(\d+)\]", r"[\1]", child.content)
            if not val:
                continue
            plain_parts.append(val)
            kind = "link" if href else ("strong" if strong else ("em" if em else "text"))
            runs.append(InlineRun(kind, val, href=href if kind == "link" else ""))
        elif child.content:
            val = child.content
            plain_parts.append(val)
            runs.append(InlineRun("text", val))
    return "".join(plain_parts).strip(), runs


def _inline(node) -> str:
    """Emit visible text, ignoring raw input image paths and embedded directives."""
    return _inline_with_runs(node)[0]


def _detect_language(title: str, body: str) -> str:
    sample = f"{title}\n{body[:2000]}"
    return "zh" if re.search(r"[\u3400-\u9fff]", sample) else "en"


def summarize_visual(language: str, body: str) -> str:
    """Render data as plain text. An unrecognized fence remains literal code."""
    if language not in {"diagram", "chart"}:
        return ""
    try:
        spec = json.loads(body)
    except (ValueError, RecursionError):
        return ""
    if not isinstance(spec, dict):
        return ""

    def label(value):
        if isinstance(value, dict):
            return str(value.get("label") or value.get("name") or value.get("title") or value.get("id") or "")
        return str(value) if isinstance(value, (int, float, str)) else ""

    def items(key):
        return spec[key] if isinstance(spec.get(key), list) else []

    lines = [label(spec.get("title")) or language.title()]
    if language == "diagram":
        nodes = {str(n.get("id")): label(n) for n in items("nodes") if isinstance(n, dict)}
        names = [label(n) for n in items("nodes") if label(n)]
        if names:
            lines.append(" · ".join(names))
        for edge in items("edges") + items("links"):
            if isinstance(edge, dict):
                pair = edge.get("from", edge.get("source")), edge.get("to", edge.get("target"))
            elif isinstance(edge, list) and len(edge) >= 2:
                pair = edge[:2]
            else:
                continue
            lines.append(" → ".join(nodes.get(str(k), label(k)) for k in pair))
        for layer in items("layers"):
            if isinstance(layer, dict):
                members = layer.get("nodes") or layer.get("items") or []
                if isinstance(members, list):
                    lines.append(label(layer) + "   " + " · ".join(map(label, members)))
    else:
        labels = items("labels") or items("categories")
        unit = label(spec.get("unit"))
        for series in [spec, *items("series"), *items("datasets")]:
            if not isinstance(series, dict):
                continue
            values = series.get("values") or series.get("data")
            if not isinstance(values, list):
                continue
            if series is not spec and label(series):
                lines.append(label(series))
            for i, value in enumerate(values):
                name = label(labels[i]) if i < len(labels) else str(i+1)
                if isinstance(value, dict):
                    name, value = label(value) or name, value.get("value")
                lines.append(f"{name}   {label(value)} {label(series.get('unit')) or unit}".rstrip())
        for kpi in items("kpis") + items("metrics"):
            if isinstance(kpi, dict):
                lines.append(f"{label(kpi)}   {label(kpi.get('value'))} {label(kpi.get('unit')) or unit}".rstrip())
    if len(lines) == 1:
        return ""
    for field_name in ("note", "footnote", "source"):
        if label(spec.get(field_name)):
            lines.append(label(spec[field_name]))
    return "\n".join(lines)


def _parse(markdown: str, title: str, *, language: str = "zh") -> list[Section]:
    # Reader URLs are supplied by retained citations. Ignore Markdown link definitions
    # when parsing numbers so adjacent references [7][8] retain both labels.
    parser = MarkdownIt("js-default").disable("reference")
    markdown = re.sub(r"(?m)^[ \t]*\[(?:citation:)?\d+\]:[ \t]*<https?://[^>\n]+>[ \t]*$", "", markdown)
    tokens = parser.parse(markdown)
    overview_title = "报告概览" if language == "zh" else "Overview"
    sections = [Section(overview_title)]
    heading = None
    table = None
    blockquote_depth = 0
    list_stack: list[Block] = []
    for token in tokens:
        kind = token.type
        if kind == "heading_open":
            heading = token.tag
        elif kind == "blockquote_open":
            blockquote_depth += 1
        elif kind == "blockquote_close":
            blockquote_depth = max(0, blockquote_depth - 1)
        elif kind == "table_open":
            table = Block("table")
        elif kind == "tr_open":
            table.rows.append([])
        elif kind == "table_close":
            sections[-1].blocks.append(table)
            table = None
        elif kind in {"ordered_list_open", "bullet_list_open"}:
            list_block = Block("list_ordered" if kind == "ordered_list_open" else "list_bullet")
            list_stack.append(list_block)
        elif kind in {"ordered_list_close", "bullet_list_close"}:
            if list_stack:
                finished = list_stack.pop()
                if finished.items:
                    if list_stack:
                        list_stack[-1].items.extend(finished.items)
                    else:
                        finished.text = "\n".join(item_text for item_text, _ in finished.items)
                        sections[-1].blocks.append(finished)
        elif kind in {"fence", "code_block"}:
            info = token.info.strip().split()
            lang = info[0] if info and re.fullmatch(r"[\w.+#-]+", info[0]) else ""
            literal = token.content.removesuffix("\n")
            sections[-1].blocks.append(Block("code", literal, language=lang,
                                            visual_summary=summarize_visual(lang, literal)))
        elif kind == "inline":
            text, runs = _inline_with_runs(token)
            if heading:
                if heading in {"h1", "h2"}:
                    if heading != "h1" or text != title:
                        sections.append(Section(text))
                else:
                    sections[-1].blocks.append(Block("subtitle", text, runs=runs))
                heading = None
            elif table is not None:
                table.rows[-1].append(text)
            elif text:
                if list_stack:
                    list_stack[-1].items.append((text, runs))
                elif blockquote_depth > 0:
                    sections[-1].blocks.append(Block("blockquote", text, runs=runs))
                else:
                    sections[-1].blocks.append(Block("paragraph", text, runs=runs))
            label, target = [], ""
            for child in token.children or []:
                if child.type == "link_open":
                    label, target = [], safe_url(child.attrGet("href") or "")
                elif child.type == "link_close" and target:
                    sections[-1].links.setdefault(target, "".join(label) or target)
                    target = ""
                elif target:
                    label.append(child.content)
    return [s for s in sections if s.blocks]


def _image(uri: str) -> bytes:
    """Only normalized, bounded, in-memory PNGs may enter an offline publication."""
    prefix = "data:image/png;base64,"
    if not isinstance(uri, str) or not uri.startswith(prefix) or len(uri) > 7_000_000:
        raise ValueError("publication_image_invalid")
    try:
        raw = base64.b64decode(uri[len(prefix):], validate=True)
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as image:
            if image.width * image.height > 12_000_000:
                raise Image.DecompressionBombError
            output = io.BytesIO()
            image.convert("RGBA").save(output, "PNG")
            return output.getvalue()
    except Image.DecompressionBombError:
        raise ValueError("publication_image_limit") from None
    except (ValueError, OSError, UnidentifiedImageError):
        raise ValueError("publication_image_invalid") from None


def _refs(ids) -> str:
    return " ".join(f"[{ref[9:]}]" for ref in ids if re.fullmatch(r"citation:\d+", ref))


def _chart(chart: dict) -> Block:
    block = Block(chart.get("kind", "table"), chart.get("title") or "研究数据")
    block.note = " ".join(filter(None, [chart.get("note"), _refs(chart.get("citation_ids") or [])]))
    if chart.get("rows") and chart.get("columns"):
        block.rows = [chart["columns"]]
        for row in chart["rows"]:
            refs = row.get("cell_citation_ids") or {}
            block.rows.append([
                f"{value} {_refs(refs.get(str(i), []))}".strip()
                for i, value in enumerate(row["values"])
            ])
    elif chart.get("points"):
        points = chart["points"]
        block.rows = [["项目", chart.get("unit_label") or "数值"]]
        for pt in points:
            label = str(pt.get("label") or "")
            value = pt.get("value")
            if block.kind == "scatter":
                block.rows[0] = ["项目", chart.get("x_label", "X"), chart.get("y_label", "Y")]
                block.rows.append([label, str(pt.get("x")), str(pt.get("y"))])
            else:
                block.rows.append([label, str(value) if value is not None else "—"])
                if type(value) in (float, int) and isfinite(value):
                    block.series.append((label, value))
        if len(block.series) != len(points) or block.kind not in {"line", "bar"}:
            block.series = []
    elif chart.get("events"):
        block.rows = [["时间", "事件", "来源"]] + [
            [item.get("date_label", ""), item.get("label", ""), _refs(item.get("citation_ids", []))]
            for item in chart["events"]]
    elif chart.get("edges"):
        labels = {n["id"]: n.get("label", n["id"]) for n in chart["nodes"]}
        block.rows = [["起点", "关系", "终点"]] + [
            [labels.get(e["source"], e["source"]), e.get("label") or e.get("kind", "—"),
             labels.get(e["target"], e["target"])] for e in chart["edges"]]
    elif chart.get("matrix_values"):
        col_labels = chart.get("col_labels") or chart.get("column_labels") or []
        row_labels = chart.get("row_labels") or []
        block.rows = [["项目", *col_labels]] + [
            [label, *(str(x) if x is not None else "—" for x in values)]
            for label, values in zip(row_labels, chart["matrix_values"])]
    elif chart.get("axes") and chart.get("series"):
        block.rows = [["项目", *chart["axes"]]] + [
            [s.get("label", ""), *(str(v) for v in s["values"])] for s in chart["series"]]
    elif chart.get("groups"):
        block.rows = [["条件", "项目", "数值", "单位"]] + [
            [g.get("condition_summary", ""), item["label"], str(item["value"]), g.get("unit", "")]
            for g in chart["groups"] for item in g["entries"]]
    if chart.get("truncated"):
        block.note += " 仅展示报告中保留的部分数据。"
    return block


def publication(view: dict, *, figure_assets=None) -> Publication:
    title = str(view.get("title") or view.get("query") or "研究报告")
    sources = {}
    for ref in view.get("citations") or []:
        if (ref.get("locator") or {}).get("discovery_only"):
            continue
        number = str(ref.get("audit_citation_id") or ref.get("citation_id")
                     or ref.get("display_number") or "").removeprefix("citation:")
        if number.isascii() and number.isdigit():
            url = safe_url(ref.get("source_url") or ref.get("url") or "")
            loc = ref.get("locator") if isinstance(ref.get("locator"), dict) else {}
            base_title = ref.get("source_title") or ref.get("title") or url or "来源记录"
            authors = ref.get("authors") or loc.get("authors")
            year = ref.get("year") or loc.get("year")
            venue = ref.get("venue") or loc.get("venue")
            meta_bits = []
            if isinstance(authors, list) and authors:
                meta_bits.append(", ".join(str(a) for a in authors[:3]) + (" et al." if len(authors) > 3 else ""))
            if year:
                meta_bits.append(str(year))
            if venue:
                meta_bits.append(str(venue))
            full_label = f"{base_title} ({' · '.join(meta_bits)})" if meta_bits else base_title
            sources[number] = (full_label, url)
    # Prefer the complete report. The layout pages can be excerpts truncated at 16k.
    body = view.get("report_markdown") or view.get("main_report_markdown") or ""
    if not body:
        # Compatibility with the earlier presentation input accepted by report_pptx.
        parts = [x.get("text", "") if isinstance(x, dict) else str(x) for x in view.get("summary") or []]
        for page in view.get("pages") or view.get("modules") or []:
            parts.extend(["## " + (page.get("title") or "研究发现"), page.get("markdown") or ""])
            for para in page.get("paragraphs") or []:
                parts.append((para.get("rendered_text") or para.get("text") or "") + " " +
                             _refs(para.get("citations") or []) if isinstance(para, dict) else str(para))
        body = "\n\n".join(parts)
    if len(body.encode()) > 2_000_000:
        raise ValueError("publication_text_limit")
    language = str(view.get("language") or _detect_language(title, body))
    sections = [s for s in _parse(body, title, language=language)
                if not sources or s.title.casefold() not in {"references", "参考资料", "参考文献"}]
    if not sections:
        raise ValueError("publication_body_missing")
    data = Section("图表与数据" if language == "zh" else "Figures & Data")
    by_title = {s.title: s for s in sections}
    placement = {}
    for page in view.get("pages", []):
        for ref in page.get("charts", []):
            placement.setdefault(ref["chart_id"], by_title.get(page.get("title"), data))
    images = 0

    def bounded_image(png):
        nonlocal images
        raw = _image(png)
        images += len(raw)
        if images > 32_000_000:
            raise ValueError("publication_image_limit")
        return raw

    for chart in view.get("charts") or []:
        key = chart.get("chart_id")
        if (view.get("template") == "custom" or view.get("layout_binding")) and key not in placement:
            continue
        section = placement.get(key, data)
        assets = chart.get("rendered_assets") or []
        for descriptor in chart.get("panels") or [chart]:
            block = _chart(descriptor)
            if assets and descriptor is chart:
                block.png = bounded_image(assets[0]["png"])
                assets = assets[1:]
            if block.rows or block.png:
                section.blocks.append(block)
        for asset in assets:
            section.blocks.append(Block("image", chart.get("title", ""), png=bounded_image(asset["png"]),
                                        note=chart.get("note") or ""))
    for asset in figure_assets or []:
        data.blocks.append(Block("image", asset.get("title") or "研究图表", png=bounded_image(asset.get("png", ""))))
    from app.report_pdf import _main_source_figures
    for ref in _main_source_figures(view):
        section = by_title.get(ref.get("section_title"), data)
        section.blocks.append(Block("image", ref["title"], png=bounded_image(ref["figure"]["png"]),
                                    note=f"原文第 {ref['page']} 页 " + _refs(ref["citation_ids"])))
    if data.blocks:
        sections.append(data)
    crawl_summary = view.get("crawl_summary") if isinstance(view.get("crawl_summary"), dict) else (
        view.get("crawl_telemetry") if isinstance(view.get("crawl_telemetry"), dict) else {}
    )
    audit_raw = view.get("audit") or view.get("claim_verification") or view.get("verification_summary") or {}
    verification_summary = (
        {
            k: audit_raw[k]
            for k in ("supported_claims", "total_claims", "source_support_rate", "quality", "numeric_audit")
            if k in audit_raw
        }
        if isinstance(audit_raw, dict) else {}
    )
    return Publication(
        title,
        sections,
        sources,
        language=language,
        crawl_summary=crawl_summary,
        verification_summary=verification_summary,
        generated_at=str(view.get("generated_at") or view.get("updated_at") or ""),
        subtitle=str(view.get("subtitle") or ""),
    )


def export_publication(view: dict, extension: str, *, style: str = "panorama") -> bytes:
    if style not in {"panorama", "ieee"} or (style == "ieee" and extension in {"md", "html"}):
        raise ValueError("unsupported_publication_style")
    if not view.get("delivery_complete"):
        raise ValueError("publication_incomplete")
    doc = publication(view)
    if extension in {"tex", "tex.pdf", "tex.zip"}:
        from app.report_tex import compile_pdf, render_tex, render_tex_project
        return {"tex": render_tex, "tex.pdf": compile_pdf, "tex.zip": render_tex_project}[extension](doc, style=style)
    from app.report_offline import render_html, render_markdown
    result = {"html": render_html, "md": render_markdown}[extension](doc).encode()
    if len(result) > 48_000_000:
        raise ValueError("publication_output_limit")
    return result
