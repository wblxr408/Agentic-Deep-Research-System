"""Editable widescreen report deck. Long prose is retained in speaker notes."""
from __future__ import annotations

import io
import math
import re
import unicodedata
from typing import Any
from urllib.parse import urlsplit

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_TICK_LABEL_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
from pptx.util import Inches, Pt

from app.report_publication import Block, publication


def _em_width(text: str) -> float:
    return sum(1.05 if unicodedata.east_asian_width(ch) in "WFA" else 0.62 for ch in " ".join(str(text).split()))


def _clip(text: str, width: float) -> str:
    """Budget line width in em units for mixed Chinese and Latin typography."""
    text = " ".join(str(text).split())
    for index, char in enumerate(text):
        width -= 1.05 if unicodedata.east_asian_width(char) in "WFA" else .63
        if width < 0:
            return text[:index].rstrip() + "…"
    return text


def _color(value: str, fallback: str) -> RGBColor:
    return RGBColor.from_string(value[1:] if re.fullmatch("#[0-9a-fA-F]{6}", value or "") else fallback)


def _notes(block: Block) -> str:
    return "\n".join(filter(None, [block.text, *(" | ".join(map(str, row)) for row in block.rows), block.note]))


def _representative_pages(pages, count: int) -> list[int]:
    """Retain the first and final findings and allocate some space to visuals."""
    if count >= len(pages):
        return list(range(len(pages)))
    prose = [i for i, (_, _, visual, _) in enumerate(pages) if visual is None]
    figures = [i for i, (_, _, visual, _) in enumerate(pages) if visual is not None]
    nfig = min(len(figures), max(count - len(prose), count // 3))

    def evenly(items, limit):
        if limit <= 1:
            return items[:limit]
        return [items[round(i * (len(items) - 1) / (limit - 1))] for i in range(limit)]

    return sorted(evenly(prose, count - nfig) + evenly(figures, nfig))


def export_report_pptx(
    report_view: dict[str, Any],
    *,
    layout: dict[str, Any] | None = None,
    figure_assets: list[dict[str, Any]] | None = None,
    max_slides: int = 32,
) -> bytes:
    if not isinstance(report_view, dict) or report_view.get("delivery_complete") is False:
        raise ValueError("pptx_report_view_invalid")
    doc = publication(report_view, figure_assets=figure_assets)
    if max_slides < 2 + bool(doc.sources):
        raise ValueError("pptx_slide_limit")
    tokens = (layout or {}).get("tokens") or {}
    ink = _color(tokens.get("foreground"), "18252E")
    accent = _color(tokens.get("accent"), "0E7C6B")
    paper = _color(tokens.get("background"), "FAF9F6")
    coral = RGBColor.from_string("E5484D")
    mist = RGBColor.from_string("A8DCD0")
    night = RGBColor.from_string("0F0E15")
    card_bg = RGBColor.from_string("F2F1EC")
    border_col = RGBColor.from_string("D8DFE2")
    muted = RGBColor.from_string("5A6B75")
    white = RGBColor.from_string("FFFFFF")
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    prs.core_properties.title = doc.title[:255]
    prs.core_properties.author = "ADRS"
    is_zh = getattr(doc, "language", "zh") != "en"
    slide_font = "Microsoft YaHei" if is_zh else "Calibri"

    def rect(slide, x, y, w, h, fill_rgb, *, line_rgb=None):
        shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
        shape.fill.solid()
        shape.fill.fore_color.rgb = fill_rgb
        if line_rgb is not None:
            shape.line.color.rgb = line_rgb
            shape.line.width = Pt(0.75)
        else:
            shape.line.fill.background()
        return shape

    def text(slide, value, x, y, w, h, size, color, *, bold=False, url=None, anchor=MSO_ANCHOR.MIDDLE):
        box = slide.shapes.add_textbox(*[Inches(v) for v in (x, y, w, h)])
        frame = box.text_frame
        frame.word_wrap = True
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.vertical_anchor = anchor
        frame.margin_top = frame.margin_bottom = frame.margin_left = frame.margin_right = 0
        p = frame.paragraphs[0]
        p.line_spacing = 1.15
        run = p.add_run()
        run.text = str(value)
        if url:
            run.hyperlink.address = url
        run.font.name = slide_font
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = color

    def slide_for(title, section, notes):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = paper
        rect(slide, 0, 0, 13.333, 0.06, accent)
        text(slide, f"ADRS   /   {_clip(section, 42)}", .75, .32, 10.6, .34, 11.5, accent, bold=True)
        text(slide, f"{len(prs.slides):02}", 12.0, .32, .6, .34, 12.5, coral, bold=True)
        text(slide, _clip(title, 30), .72, .76, 11.9, .78, 26, ink, bold=True)
        rect(slide, .75, 1.60, 11.83, 0.018, border_col)
        text(slide, _clip(doc.title, 62), .75, 6.92, 10.4, .28, 10, muted)
        slide.notes_slide.notes_text_frame.text = notes
        return slide

    # Layout 1: Dark Obsidian Cover Hero Slide (#0f0e15) with coral accent rule
    cover = prs.slides.add_slide(prs.slide_layouts[6])
    cover.background.fill.solid()
    cover.background.fill.fore_color.rgb = night
    rect(cover, .86, .58, 1.35, .07, coral)
    text(cover, "ADRS   //   EXECUTIVE RESEARCH BRIEF", .86, .80, 11, .38, 13.5, mist, bold=True)
    text(cover, _clip(doc.title, 54), .84, 1.42, 11.6, 2.75, 38, white, bold=True)
    crawl_sum = doc.crawl_summary if isinstance(getattr(doc, "crawl_summary", None), dict) else {}
    if crawl_sum.get("discovered_pages"):
        default_sub = (
            f"{crawl_sum.get('discovered_pages', 0)} 个候选网页   ·   {crawl_sum.get('fetched_pages', 0)} 页取得正文   ·   "
            f"{crawl_sum.get('unique_domains', 0)} 个主机名   ·   {len(doc.sources)} 条来源"
            if is_zh else
            f"{crawl_sum.get('discovered_pages', 0)} Pages Discovered   ·   {crawl_sum.get('fetched_pages', 0)} Fetched   ·   "
            f"{crawl_sum.get('unique_domains', 0)} Hosts   ·   {len(doc.sources)} Citations"
        )
    else:
        default_sub = (
            f"{len(doc.sections)} 个核心章节    ·    {len(doc.sources)} 条引用资料"
            if is_zh else
            f"{len(doc.sections)} Core Sections    ·    {len(doc.sources)} Grounded References"
        )
    subtitle = report_view.get("subtitle") or default_sub
    text(cover, _clip(subtitle, 60), .86, 4.30, 11.6, .55, 16, mist)
    rect(cover, .86, 5.18, 11.6, .015, RGBColor.from_string("292836"))
    for i, section in enumerate(doc.sections[:3]):
        left = .86 + 3.97 * i
        text(cover, f"{i+1:02}", left, 5.45, .68, .35, 12, coral, bold=True)
        text(cover, _clip(section.title, 16), left, 5.88, 3.72, .75, 14.5, white, bold=True, anchor=MSO_ANCHOR.TOP)
    cover.notes_slide.notes_text_frame.text = doc.title

    # Layout 2: Executive KPI & Crawl-Scale Dashboard Slide
    has_dashboard = max_slides >= 5 and (bool(crawl_sum.get("discovered_pages")) or len(doc.sections) >= 2)
    if has_dashboard:
        ver_sum = doc.verification_summary if isinstance(getattr(doc, "verification_summary", None), dict) else {}
        total_visuals = sum(1 for s in doc.sections for b in s.blocks if b.png or b.rows)
        if crawl_sum.get("discovered_pages"):
            kpi_tiles = [
                (str(crawl_sum.get("discovered_pages", 0)), "全网扫源网页" if is_zh else "Pages Discovered", coral),
                (str(crawl_sum.get("fetched_pages", 0)), "并发精读全文" if is_zh else "Pages Read Full-Text", accent),
                (str(crawl_sum.get("unique_domains", 0)), "独立覆盖域名" if is_zh else "Unique Domains", night),
                (str(crawl_sum.get("cited_sources", len(doc.sources))), "报告引用来源" if is_zh else "Grounded Citations", accent),
            ]
        else:
            ver_val = (
                f"{ver_sum.get('supported_claims', 0)}/{ver_sum.get('total_claims', 0)}"
                if ver_sum.get("total_claims") else str(len(doc.sources))
            )
            kpi_tiles = [
                (str(len(doc.sections)), "研究章节" if is_zh else "Report Sections", coral),
                (str(len(doc.sources)), "引用来源" if is_zh else "Cited Sources", accent),
                (str(total_visuals), "图表与数据矩阵" if is_zh else "Charts & Tables", night),
                (ver_val, "声明核验通过" if (ver_sum.get("total_claims") and is_zh) else ("Verified Claims" if ver_sum.get("total_claims") else ("参考来源" if is_zh else "Sources")), accent),
            ]
        lead_summary = next(
            (b.text for s in doc.sections for b in s.blocks if b.kind in {"blockquote", "paragraph"} and len(b.text) > 20),
            doc.title,
        )
        lead_summary = re.sub(r"==(.+?)==", r"\1", lead_summary)
        dash = slide_for("研究规模与核心概览" if is_zh else "Executive Scope & Telemetry", "执行概览" if is_zh else "KPI DASHBOARD", lead_summary)
        for idx_k, (metric_val, metric_lbl, bar_col) in enumerate(kpi_tiles):
            kx = .75 + idx_k * 3.01
            rect(dash, kx, 1.92, 2.80, 1.72, card_bg, line_rgb=border_col)
            rect(dash, kx, 1.92, 2.80, .08, bar_col)
            text(dash, metric_val, kx + .22, 2.15, 2.36, .78, 34, night, bold=True)
            text(dash, metric_lbl, kx + .22, 3.02, 2.36, .42, 12.5, muted, bold=True)
        # Key Finding Callout panel underneath KPI tiles
        rect(dash, .75, 4.02, 11.83, 2.42, card_bg, line_rgb=border_col)
        rect(dash, .75, 4.02, .10, 2.42, coral)
        text(dash, "核心结论摘要" if is_zh else "EXECUTIVE TAKEAWAY", 1.12, 4.22, 5.0, .35, 11.5, coral, bold=True)
        text(dash, _clip(lead_summary, 130), 1.12, 4.65, 11.15, 1.55, 16.5, ink, anchor=MSO_ANCHOR.TOP)

    def _draw_auto_table(slide, block, *, top_y: float, avail_h: float, lead=None):
        rows = block.rows[:7]
        n = min(6, len(rows[0]))
        if lead:
            rect(slide, .75, 1.80, 11.83, 1.12, card_bg, line_rgb=border_col)
            rect(slide, .75, 1.80, .08, 1.12, accent)
            text(slide, _clip(lead, 92), 1.02, 1.88, 11.35, .96, 15.5, ink, bold=True)
            top_y = 3.12
            avail_h = 3.45
        # Compute content-proportional column widths from visual CJK/ASCII width
        col_scores = []
        for c in range(n):
            ws = sorted(_em_width(row[c]) for row in rows if c < len(row))
            p85 = ws[min(len(ws) - 1, int(len(ws) * 0.85))] if ws else 6.0
            col_scores.append(max(5.0, min(42.0, p85)))
        total_score = sum(col_scores) or 1.0
        min_frac = max(0.10, min(0.15, 0.72 / n))
        fracs = [max(min_frac, min(0.46, s / total_score)) for s in col_scores]
        fsum = sum(fracs) or 1.0
        table_w_in = 11.83
        col_widths_in = [table_w_in * (f / fsum) for f in fracs]

        row_height = min(.68, avail_h / max(1, len(rows)))
        table = slide.shapes.add_table(
            len(rows), n, Inches(.75), Inches(top_y), Inches(table_w_in), Inches(row_height * len(rows))
        ).table
        for c_idx, w_in in enumerate(col_widths_in):
            table.columns[c_idx].width = Inches(w_in)
        cell_font_pt = 12.5 if n <= 3 else (11.0 if n == 4 else 10.0)
        for i, row in enumerate(rows):
            for j, value in enumerate(row[:n]):
                cell = table.cell(i, j)
                cell.fill.solid()
                cell.fill.fore_color.rgb = night if i == 0 else (paper if i % 2 else card_bg)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                cell.margin_left = Inches(0.08)
                cell.margin_right = Inches(0.08)
                cell.margin_top = Inches(0.04)
                cell.margin_bottom = Inches(0.04)
                cell.text_frame.word_wrap = True
                # Proportional character budget (never 7-char clipping!)
                col_char_budget = max(22.0, col_widths_in[j] * 14.5)
                cell.text = _clip(value, col_char_budget)
                p = cell.text_frame.paragraphs[0]
                p.font.name = slide_font
                p.font.size = Pt(cell_font_pt)
                p.font.color.rgb = white if i == 0 else ink
                p.font.bold = (i == 0 or j == 0)
        if len(block.rows) > len(rows) or len(rows[0]) > n:
            notes_hint = "完整表格见备注" if is_zh else "Full table in notes"
            text(slide, notes_hint, 10.35, 6.92, 2.3, .28, 10, accent)

    def illustrate(slide, block, lead=None, *, extra_paras=None):
        editable = block.series and len(block.series) <= 12 and all(len(label) < 70 for label, _ in block.series)
        has_split = bool(lead) and (bool(block.png) or editable)
        # Layout 3: 2-Column Insight + High-DPI Chart Split
        if has_split:
            rect(slide, .75, 1.85, 4.35, 4.68, card_bg, line_rgb=border_col)
            rect(slide, .75, 1.85, .08, 4.68, coral)
            text(slide, "关键洞察" if is_zh else "KEY INSIGHT", 1.02, 2.02, 3.85, .32, 11, coral, bold=True)
            text(slide, _clip(lead, 66), 1.02, 2.42, 3.85, 2.05, 15.5, ink, bold=True, anchor=MSO_ANCHOR.TOP)
            for idx_p, pt_txt in enumerate((extra_paras or [])[:2]):
                text(slide, f"• {_clip(pt_txt, 46)}", 1.02, 4.55 + idx_p * .92, 3.85, .86, 12, muted, anchor=MSO_ANCHOR.TOP)
            chart_x, chart_y, chart_w, chart_h = 5.35, 1.88, 7.22, 4.55
        else:
            chart_x, chart_y, chart_w, chart_h = .75, 1.88, 11.83, 4.35

        if block.png and not editable:
            with Image.open(io.BytesIO(block.png)) as image:
                scale = min(chart_w / image.width, chart_h / image.height)
                w, h = image.width * scale, image.height * scale
            slide.shapes.add_picture(
                io.BytesIO(block.png),
                Inches(chart_x + (chart_w - w) / 2),
                Inches(chart_y + (chart_h - h) / 2),
                Inches(w),
                Inches(h),
            )
        elif editable:
            series = CategoryChartData()
            series.categories = [label for label, _ in block.series]
            series.add_series(block.rows[0][1], [value for _, value in block.series])
            kind = XL_CHART_TYPE.LINE_MARKERS if block.kind == "line" else XL_CHART_TYPE.BAR_CLUSTERED
            chart = slide.shapes.add_chart(kind, Inches(chart_x), Inches(chart_y), Inches(chart_w), Inches(chart_h), series).chart
            chart.has_legend = False
            chart.has_title = True
            chart.chart_title.text_frame.text = _clip(block.rows[0][1], 35)
            chart.chart_title.text_frame.paragraphs[0].font.size = Pt(13.5)
            chart.font.name = slide_font
            chart.font.size = Pt(12)
            chart.font.color.rgb = ink
            chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
            chart.value_axis.has_major_gridlines = True
            chart.plots[0].has_data_labels = True
            chart.plots[0].data_labels.font.size = Pt(12)
            chart.plots[0].data_labels.font.color.rgb = ink
            fmt = chart.series[0].format
            fmt.fill.solid()
            fmt.fill.fore_color.rgb = accent
            fmt.line.color.rgb = accent
        elif block.rows:
            _draw_auto_table(slide, block, top_y=1.92, avail_h=4.28, lead=lead)
        if block.note:
            text(slide, _clip(block.note, 68), .75, 6.42, 11.8, .38, 11, muted)

    pages = []
    for section in doc.sections:
        paragraphs = []
        for block in section.blocks:
            if block.kind in {"list_bullet", "list_ordered"}:
                for index, (item, _) in enumerate(block.items, 1):
                    marker = "•" if block.kind == "list_bullet" else f"{index}."
                    paragraphs.append(f"{marker} {item}")
            elif block.kind == "code" and block.visual_summary:
                paragraphs.append(block.visual_summary)
            elif block.kind in {"paragraph", "blockquote", "subtitle", "code"} and block.text:
                paragraphs.append(block.text if block.kind == "code" else block.text.replace("==", ""))
        visuals = [b for b in section.blocks if b.rows or b.png]
        links = "\n".join(f"{name} {url}" for url, name in section.links.items())
        # Pair the first visual with the section's lead insight for rich 2-column executive slides
        if paragraphs and visuals:
            v0 = visuals[0]
            # Plain tables have room for only one lead. Keep the other items on slides.
            paired_paras = paragraphs[:3 if v0.png or v0.series else 1]
            pages.append((section.title, paired_paras, v0, "\n\n".join([*paired_paras, _notes(v0), links])))
            for start in range(len(paired_paras), len(paragraphs), 3):
                chunk = paragraphs[start:start + 3]
                pages.append((f"{section.title}  ·  {start//3 + 1}", chunk, None, "\n\n".join(chunk)))
            for block in visuals[1:]:
                pages.append((block.text or section.title, [], block, _notes(block)))
            continue
        for start in range(0, len(paragraphs), 3):
            chunk = paragraphs[start:start + 3]
            title = section.title + (f"  ·  {start//3 + 1}" if start else "")
            pages.append((title, chunk, None, "\n\n".join([*chunk, links if not start else ""])))
        for block in visuals:
            extra = links if not paragraphs and block is visuals[0] else ""
            pages.append((block.text or section.title, [], block, _notes(block) + "\n" + extra))
    source_pages = min(math.ceil(len(doc.sources) / 6), max(1, (max_slides - 2) // 5)) if doc.sources else 0
    reserved_intro = 1 + int(has_dashboard)
    count = min(len(pages), max(1, max_slides - reserved_intro - source_pages))
    selected = _representative_pages(pages, count)
    start = 0
    for i, index in enumerate(selected):
        stop = (index + selected[i+1]) // 2 + 1 if i+1 < count else len(pages)
        group = pages[start:stop]
        start = stop
        title, paras, visual, _ = pages[index]
        notes = "\n\n".join(f"{name}\n{note}" for name, _, _, note in group)
        sec_tag = ("数据与图表" if visual else "研究发现") if is_zh else ("DATA & VISUALS" if visual else "KEY FINDINGS")
        slide = slide_for(title, sec_tag, notes)
        if visual:
            illustrate(slide, visual, paras[0] if paras else None, extra_paras=paras[1:3] if paras else None)
        else:
            lead = _clip(paras[0], 86)
            rect(slide, .75, 1.88, 11.83, 1.56, card_bg, line_rgb=border_col)
            rect(slide, .75, 1.88, .10, 1.56, accent)
            size = 22 if _clip(lead, 38) == lead else 18.5
            text(slide, lead, 1.06, 1.98, 11.25, 1.36, size, ink, bold=True)
            for j, paragraph in enumerate(paras[1:3]):
                y = 3.74 + j * 1.32
                text(slide, f"{j+1:02}", .77, y, .58, 1.1, 14, coral, bold=True)
                text(slide, _clip(paragraph, 84), 1.48, y, 11.0, 1.15, 16, ink, anchor=MSO_ANCHOR.TOP)
            if len(paras) == 1:
                refs = dict.fromkeys(re.findall(r"\[(?:citation:)?([0-9]+)\]", paras[0]))
                for j, num in enumerate([n for n in refs if n in doc.sources][:3]):
                    name, url = doc.sources[num]
                    y = 4.10 + j * .68
                    text(slide, f"[{num}]", .75, y, .8, .48, 13.5, accent, bold=True)
                    text(slide, _clip(name, 50), 1.65, y, 10.6, .48, 13.5, ink, url=url)
        if len(group) > 1:
            text(slide, (f"另 {len(group)-1} 项见备注" if is_zh else f"+{len(group)-1} more in notes"), 10.55, 6.52, 2.1, .28, 10, accent)

    sources = list(doc.sources.items())
    for i in range(source_pages):
        items = sources[i*len(sources)//source_pages:(i+1)*len(sources)//source_pages]
        notes = "\n".join(f"[{num}] {name} {url}" for num, (name, url) in items)
        slide = slide_for("参考资料" if is_zh else "References", "来源索引" if is_zh else "SOURCES", notes)
        for j, (num, (name, url)) in enumerate(items[:6]):
            y = 1.88 + j * .76
            rect(slide, .75, y, 11.83, .64, card_bg if j % 2 == 0 else paper, line_rgb=border_col)
            text(slide, f"[{num}]", .92, y + .05, .75, .54, 13.5, coral, bold=True)
            text(slide, _clip(name, 38), 1.72, y + .05, 7.65, .54, 14.5, ink, bold=True, url=url)
            if url:
                text(slide, _clip(urlsplit(url).hostname, 18), 9.55, y + .05, 2.85, .54, 11.5, accent)
        if len(items) > 6:
            text(slide, (f"共 {len(items)} 项，完整索引见备注" if is_zh else f"{len(items)} total; full list in notes"), .75, 6.52, 9, .3, 10.5, muted)
    output = io.BytesIO()
    prs.save(output)
    return output.getvalue()
