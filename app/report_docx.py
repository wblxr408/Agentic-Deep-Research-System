"""Publication-grade Word (.docx) export for DeepIntel research reports."""

from __future__ import annotations

import io
import re
from datetime import datetime, timezone
from typing import Any

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from app.report_publication import safe_url, summarize_visual
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

_INLINE_TOKEN_RE = re.compile(
    r"(==[^=\n]+==|\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*|\[[^\]]+\]\([^)]+\))"
)
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)(?:\s+#+)?$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(.+)$")
_ORDERED_RE = re.compile(r"^\s*\d+[.)]\s+(.+)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")

_INK = RGBColor(0x18, 0x1A, 0x18)
_MUTED = RGBColor(0x5E, 0x64, 0x5E)
_ACCENT = RGBColor(0x2D, 0x5A, 0x43)


def _shade_cell(cell: Any, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_pr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>'))


def _set_paragraph_shading(paragraph: Any, fill_hex: str, border_hex: str = "C8D6CE") -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_pr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>'))
    p_bdr = OxmlElement("w:pBdr")
    for side in ("top", "bottom", "left", "right"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "6" if side == "left" else "4")
        el.set(qn("w:space"), "6")
        el.set(qn("w:color"), border_hex)
        p_bdr.append(el)
    p_pr.append(p_bdr)


def _add_inline_runs(paragraph: Any, text: str, *, base_size: float = 10.5, base_color: RGBColor = _INK) -> None:
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(text):
        if match.start() > pos:
            run = paragraph.add_run(text[pos : match.start()])
            run.font.size = Pt(base_size)
            run.font.color.rgb = base_color
        tok = match.group(0)
        if tok.startswith("=="):
            run = paragraph.add_run(tok[2:-2])
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW
        elif tok.startswith("**") and tok.endswith("**"):
            run = paragraph.add_run(tok[2:-2])
            run.bold = True
            run.font.size = Pt(base_size)
            run.font.color.rgb = base_color
        elif tok.startswith("`") and tok.endswith("`"):
            run = paragraph.add_run(tok[1:-1])
            run.font.name = "Consolas"
            run.font.size = Pt(max(9.0, base_size - 1.0))
            run.font.color.rgb = _ACCENT
        elif tok.startswith("*") and tok.endswith("*"):
            run = paragraph.add_run(tok[1:-1])
            run.italic = True
            run.font.size = Pt(base_size)
            run.font.color.rgb = base_color
        elif tok.startswith("[") and "](" in tok:
            label = tok[1 : tok.index("](")]
            run = paragraph.add_run(label)
            run.font.size = Pt(base_size)
            run.font.color.rgb = _ACCENT
            target = safe_url(tok[tok.index("](")+2:-1].strip("<>"))
            if target:
                run.underline = True
                link = OxmlElement("w:hyperlink")
                link.set(qn("r:id"), paragraph.part.relate_to(target, RT.HYPERLINK, is_external=True))
                link.append(run._r)
                paragraph._p.append(link)
        pos = match.end()
    if pos < len(text):
        run = paragraph.add_run(text[pos:])
        run.font.size = Pt(base_size)
        run.font.color.rgb = base_color


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", stripped)]


def _add_table(doc: Document, rows: list[list[str]]) -> None:
    if not rows:
        return
    cols = max(len(r) for r in rows)
    if cols <= 0:
        return
    table = doc.add_table(rows=len(rows), cols=cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    for r_idx, row in enumerate(rows):
        for c_idx in range(cols):
            cell = table.cell(r_idx, c_idx)
            val = row[c_idx] if c_idx < len(row) else ""
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(3)
            p.paragraph_format.space_after = Pt(3)
            if r_idx == 0:
                _shade_cell(cell, "EAF2EE")
                run = p.add_run(val)
                run.bold = True
                run.font.size = Pt(9.5)
                run.font.color.rgb = _ACCENT
            else:
                if r_idx % 2 == 0:
                    _shade_cell(cell, "F8F7F3")
                _add_inline_runs(p, val, base_size=9.5)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def export_report_docx(
    view_or_markdown: dict[str, Any] | str,
    *,
    title: str | None = None,
    citations: list[dict[str, Any]] | None = None,
) -> bytes:
    """Render a research delivery snapshot or markdown string into a formatted Word .docx."""
    if isinstance(view_or_markdown, dict):
        markdown = str(
            view_or_markdown.get("report_markdown")
            or view_or_markdown.get("main_report_markdown")
            or view_or_markdown.get("report")
            or ""
        )
        doc_title = str(
            title
            or view_or_markdown.get("title")
            or view_or_markdown.get("query")
            or "DeepIntel Research Report"
        ).strip()
        raw_cites = citations if citations is not None else view_or_markdown.get("citations")
        cite_list = raw_cites if isinstance(raw_cites, list) else []
    else:
        markdown = str(view_or_markdown or "")
        doc_title = str(title or "DeepIntel Research Report").strip()
        cite_list = citations or []

    if not markdown.strip():
        raise ValueError("empty_report_markdown")

    cite_list = [cite for cite in cite_list if isinstance(cite, dict)
                 and not (cite.get("locator") or {}).get("discovery_only")]
    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.85)
        section.bottom_margin = Inches(0.85)
        section.left_margin = Inches(0.9)
        section.right_margin = Inches(0.9)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = _INK
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")

    # Cover Masthead
    kicker = doc.add_paragraph()
    kicker.paragraph_format.space_after = Pt(4)
    k_run = kicker.add_run("DEEPINTEL · RESEARCH REPORT")
    k_run.font.size = Pt(8.5)
    k_run.bold = True
    k_run.font.color.rgb = _ACCENT

    title_p = doc.add_paragraph()
    title_p.paragraph_format.space_after = Pt(6)
    t_run = title_p.add_run(doc_title)
    t_run.font.size = Pt(20)
    t_run.bold = True
    t_run.font.color.rgb = _INK

    meta_p = doc.add_paragraph()
    meta_p.paragraph_format.space_after = Pt(14)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    meta_parts = [f"Generated {stamp}"]
    if cite_list:
        meta_parts.append(f"{len(cite_list)} cited sources")
    m_run = meta_p.add_run("  ·  ".join(meta_parts))
    m_run.font.size = Pt(9)
    m_run.font.color.rgb = _MUTED

    lines = markdown.splitlines()
    idx = 0
    fence = ""
    language = ""
    code_buf: list[str] = []

    def flush_code():
        literal = "\n".join(code_buf)
        summary = summarize_visual(language, literal)
        code_p = doc.add_paragraph()
        code_p.paragraph_format.space_after = Pt(8)
        _set_paragraph_shading(code_p, "E9F3EE" if summary else "F3F1EA")
        run = code_p.add_run(summary or literal)
        if not summary:
            run.font.name = "Consolas"
        run.font.size = Pt(10 if summary else 9)
        code_buf.clear()

    skipped_first_h1 = False

    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()

        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                flush_code()
                fence = ""
            else:
                code_buf.append(line)
            idx += 1
            continue
        opening = re.match(r"^(`{3,}|~{3,})\s*([^\s]*)", stripped)
        if opening:
            fence, language = opening.groups()
            idx += 1
            continue
        if re.match(r"^\[(?:citation:)?\d+\]:\s*<https?://", stripped):
            idx += 1
            continue
        line = re.sub(r"\[citation:(\d+)\]", r"[\1]", line)
        stripped = line.strip()
        if cite_list and re.fullmatch(r"##\s+(?:References|参考文献|参考资料)", stripped, re.I):
            idx += 1
            while idx < len(lines) and not lines[idx].startswith("#"):
                idx += 1
            continue

        if not stripped:
            idx += 1
            continue

        # Markdown Table
        if "|" in line and idx + 1 < len(lines) and _TABLE_SEP_RE.match(lines[idx + 1]):
            table_rows = [_split_table_row(line)]
            idx += 2
            while idx < len(lines) and "|" in lines[idx] and lines[idx].strip():
                table_rows.append(_split_table_row(lines[idx]))
                idx += 1
            _add_table(doc, table_rows)
            continue

        # Headings
        h_match = _HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            heading_text = h_match.group(2).strip()
            if level == 1 and not skipped_first_h1 and heading_text.lower() == doc_title.lower():
                skipped_first_h1 = True
                idx += 1
                continue
            skipped_first_h1 = True
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(14 if level <= 2 else 10)
            p.paragraph_format.space_after = Pt(5)
            p.paragraph_format.keep_with_next = True
            run = p.add_run(heading_text)
            run.bold = True
            run.font.size = Pt({1: 16, 2: 13.5, 3: 11.5, 4: 10.5}[level])
            run.font.color.rgb = _ACCENT if level <= 2 else _INK
            idx += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while idx < len(lines) and lines[idx].strip().startswith(">"):
                quote_lines.append(lines[idx].strip().lstrip(">").strip())
                idx += 1
            qp = doc.add_paragraph()
            qp.paragraph_format.left_indent = Inches(0.2)
            qp.paragraph_format.space_before = Pt(6)
            qp.paragraph_format.space_after = Pt(8)
            _set_paragraph_shading(qp, "F4F7F5", "9BB9AA")
            _add_inline_runs(qp, " ".join(quote_lines), base_size=10, base_color=_MUTED)
            continue

        # Lists
        b_match = _BULLET_RE.match(line)
        if b_match:
            lp = doc.add_paragraph(style="List Bullet")
            lp.paragraph_format.space_after = Pt(3)
            _add_inline_runs(lp, b_match.group(1).strip())
            idx += 1
            continue

        o_match = _ORDERED_RE.match(line)
        if o_match:
            lp = doc.add_paragraph(style="List Number")
            lp.paragraph_format.space_after = Pt(3)
            _add_inline_runs(lp, o_match.group(1).strip())
            idx += 1
            continue

        # Horizontal Rule
        if stripped in {"---", "***", "___"}:
            idx += 1
            continue

        # Normal paragraph (coalesce consecutive non-special lines)
        para_lines = [stripped]
        idx += 1
        while (
            idx < len(lines)
            and lines[idx].strip()
            and not lines[idx].strip().startswith(("#", ">", "```", "~~~", "-", "*", "+"))
            and not _ORDERED_RE.match(lines[idx])
            and not ("|" in lines[idx] and idx + 1 < len(lines) and _TABLE_SEP_RE.match(lines[idx + 1]))
        ):
            para_lines.append(lines[idx].strip())
            idx += 1
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.25
        _add_inline_runs(p, " ".join(para_lines))

    if fence:
        flush_code()

    # References Appendix
    if cite_list:
        ref_h = doc.add_paragraph()
        ref_h.paragraph_format.space_before = Pt(16)
        ref_h.paragraph_format.space_after = Pt(6)
        ref_h.paragraph_format.keep_with_next = True
        r_run = ref_h.add_run("参考文献 / References")
        r_run.bold = True
        r_run.font.size = Pt(13)
        r_run.font.color.rgb = _ACCENT

        for idx_c, cite in enumerate(cite_list, start=1):
            if not isinstance(cite, dict):
                continue
            cid = str(cite.get("audit_citation_id") or cite.get("citation_id") or cite.get("display_number") or idx_c).replace("citation:", "")
            c_title = str(cite.get("source_title") or cite.get("title") or cite.get("source_url") or f"Source {cid}")
            c_url = str(cite.get("source_url") or cite.get("url") or "").strip()
            rp = doc.add_paragraph()
            rp.paragraph_format.space_after = Pt(4)
            rp.alignment = WD_ALIGN_PARAGRAPH.LEFT
            tag = rp.add_run(f"[{cid}] ")
            tag.bold = True
            tag.font.size = Pt(9.5)
            tag.font.color.rgb = _ACCENT
            tit = rp.add_run(c_title)
            tit.font.size = Pt(9.5)
            tit.font.color.rgb = _INK
            if c_url:
                url_r = rp.add_run(f" — {c_url}")
                url_r.font.size = Pt(8.5)
                url_r.font.color.rgb = _MUTED

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
