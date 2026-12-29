"""Deterministic views of an owned, frozen report; no model, IO or new authority."""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from copy import deepcopy
from urllib.parse import urlsplit

from app.query_understanding import identity

VERSION = 'adrs-research-delivery-v1'
MODULE_LABELS = {'landscape': '研究全景', 'evolution': '技术演进', 'relationships': '组织与学者关系',
    'deep_dive': '代表成果深读', 'validation': '资料对照与比较', 'actions': '建议与后续行动'}
SECTION_WORDS = {'landscape': ('全景', '布局', 'landscape', 'overview', '统计'),
    'evolution': ('演进', '趋势', 'evolution', 'trend'),
    'relationships': ('关系', '合作', '学者', 'relationship', 'network'),
    'deep_dive': ('深读', '机制', '专题', 'deep dive', 'technical'),
    'validation': ('核验', '验证', '缺口', '资料对照', 'audit', 'validation', 'verification'),
    'actions': ('行动', '建议', 'recommendation', 'action')}
PRESET_MODULES = {'organization-development-v1': ('landscape', 'evolution', 'deep_dive', 'validation', 'actions'),
    'technology-comparison-v1': ('landscape', 'deep_dive', 'evolution', 'validation', 'actions'),
    'cooperation-matching-v1': ('relationships', 'landscape', 'deep_dive', 'validation', 'actions'),
    'field-trends-v1': ('landscape', 'evolution', 'deep_dive', 'validation', 'actions'),
    'research-map-v1': ('relationships', 'evolution', 'landscape', 'deep_dive', 'validation', 'actions')}


def _sections(markdown: str) -> list[dict]:
    """Split only actual H2 headings, ignoring headings inside fenced code."""
    sections, title, lines, fence = [], '报告概览', [], None
    heading_line = None
    for number, line in enumerate(markdown.splitlines(keepends=True), 1):
        match = re.match(r'^\s{0,3}(`{3,}|~{3,})(.*)$', line)
        if match:
            marker = match[1]
            if fence is None:
                fence = (marker[0], len(marker))
            elif marker[0] == fence[0] and len(marker) >= fence[1] and not match[2].strip():
                fence = None
        heading = re.match(r'^##\s+(.+?)\s*#*\s*$', line) if fence is None else None
        if heading:
            if lines:
                sections.append({'title': title, 'markdown': ''.join(lines).strip(), 'heading_line':heading_line})
            title, lines, heading_line = heading[1], [], number
        else:
            lines.append(line)
    if lines:
        sections.append({'title': title, 'markdown': ''.join(lines).strip(), 'heading_line':heading_line})
    return sections


def _heading_key(value: str) -> str:
    return re.sub(r'^[\d一二三四五六七八九十.、()（）\s]+', '', value).casefold().strip()


def _body_citations(text):
    # Appended Markdown link definitions declare URLs for the whole report.
    body = re.sub(r'(?m)^\s*\[(?:citation:)?\d+\]:[^\n]*', '', text)
    return {'citation:' + n for n in re.findall(r'\[(?:citation:)?(\d+)\]', body)}


def _difference_notes(changes, citations, zh):
    available = {row["display_number"] for row in citations}
    notes = []
    for entry in changes or ():
        ids = [i for i in entry.get("citation_ids", []) if type(i) is int and i in available]
        values = [entry.get(k) for k in ("high", "low", "stated", "calculated")]
        unit = entry.get("unit")
        if not (ids and isinstance(unit, str) and re.fullmatch(r"[\w/]{1,16}", unit)
                and all(isinstance(n, str) and re.fullmatch(r"\d{1,12}(?:\.\d{1,12})?", n) for n in values)):
            continue
        high, low, stated, calculated = (f"{n} {unit}" for n in values)
        refs = "".join(f"[citation:{n}]" for n in dict.fromkeys(ids))
        note = (
            f"按显示精度计算，{high} − {low} = {calculated}，与列出的差值 {stated} 不一致。"
            "舍入可能影响差值，需用未取整数据复核。"
            if zh else
            f"At the displayed precision, {high} − {low} = {calculated}. The reported change is {stated}. "
            "Rounding may affect the difference. Check the unrounded data."
        ) + " " + refs
        if note not in notes:
            notes.append(note)
    if not notes:
        return ""
    return ("## 数值核对（系统计算）" if zh else "## Calculated differences") + "\n\n" + "\n\n".join(notes)


def report_for_reading(report: str, citations: list[dict] | None = None, *, reader_notes="") -> str:
    """Project legacy program-added records out of prose; keep the stored text.

    These exact headings and prefixes were produced by ADRS itself. This is
    deliberately not a general caveat/sentence filter for research content.
    """
    sections = []
    for section in _sections(report):
        title = section['title'].strip()
        if title == '研究对象、口径与冻结配置':
            break  # Start of the old root's deterministic record appendices.
        if title in {'核验结果', '本次保留依据定位'}:
            continue
        body = section['markdown']
        if title.casefold() in {'references','参考文献','参考资料'} and citations is not None:
            # The research ledger retains every discovered source. The reader
            # bibliography contains the references actually used in this view,
            # preserving original source numbers rather than renumbering.
            body='\n\n'.join('['+row['citation_id'].replace('citation:','')+'] '+
                str(row.get('source_title') or '')+' — '+str(row.get('source_url') or '')
                for row in citations if re.fullmatch(r'citation:\d+',row.get('citation_id','')))
        for label in ('来源摘述（待审核）', '分析判断（待复核）', '证据缺口'):
            body = re.sub(r'(?m)^\*\*' + re.escape(label) + r'\*\*：', '', body)
        body = '\n'.join(line for line in body.splitlines()
            if not line.startswith(('> 按本次所选研究模块组织；', '> 模块交付存在缺口：')))
        if title == '报告概览':
            sections.append(body.strip())
        elif body.strip():
            sections.append(f'## {title}\n\n{body.strip()}')
    if reader_notes:
        sections.append(reader_notes)
    from app.claim_verification import canonicalize_report_citations
    reader = canonicalize_report_citations('\n\n'.join(sections).strip(), reader=True)
    references = []
    for citation in citations or []:
        match = re.fullmatch(r'citation:(\d+)', citation.get('citation_id', ''))
        url = citation.get('source_url') or ''
        try:
            valid = urlsplit(url).scheme in {'http', 'https'} and bool(urlsplit(url).hostname)
        except ValueError:
            valid = False
        if match and valid and not any(ord(char) < 32 for char in url):
            references.append(f"[{match[1]}]: <{url.replace('<','%3C').replace('>','%3E')}>")
    return reader + '\n\n' + '\n'.join(references) + '\n'


def _apply_surface_corrections(charts,corrections):
    from app.report_surface_review import surface_binding
    if not corrections or corrections.get('base_binding')!=surface_binding(charts,None):return
    by_chart={row['chart_id']:row for row in charts}
    for correction in corrections.get('cells',[]):
        parts=correction['cell_id'].rsplit(':',2)
        if len(parts)!=3 or not parts[1].isdigit() or not parts[2].isdigit():continue
        chart=by_chart.get(parts[0]);row_index,column=int(parts[1]),int(parts[2])
        if (chart and chart.get('kind') in {'table','matrix'} and row_index<len(chart.get('rows',[]))
                and 0<column<len(chart['rows'][row_index]['values'])):
            chart['rows'][row_index]['values'][column]=correction['text']


def _finite(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def report_digest(report):
    return hashlib.sha256((report or "").encode("utf-8")).hexdigest()


MANUAL_DRAFT = "manually_edited_unaudited"
DRAFT_NOTICE = "人工修订草稿 · 未经自动核验 / Manually Edited Draft — Unaudited"


def draft_render_input(view: dict) -> dict:
    """Build a disposable renderer payload. Never persist or publish this as a delivery view."""
    # The renderers require a complete input. Supply only the disclosed draft surfaces,
    # with the notice as the visible first-page title (also fits the slide title limit).
    return {
        "delivery_complete": True,
        "audit_status": MANUAL_DRAFT,
        "title": DRAFT_NOTICE,
        "subtitle": view.get("title"),
        **{key: view[key] for key in (
            "report_markdown", "main_report_markdown", "appendix_markdown", "citations",
            "pages", "charts", "drawing", "template", "layout_binding", "source_media", "pdf_chart_policy",
        ) if key in view},
    }


def audited_revision(report, audit):
    """A2AB-06/18. Approval is scoped to one exact report and its accepted receipts."""
    if not report or not audit or audit.get("report_sha256") != report_digest(report):
        return False
    if (audit.get("needs_review", True) or audit.get("audit_incomplete") or audit.get("budget_incomplete")
            or (audit.get("numeric_audit") or {}).get("mismatch_count")):
        return False
    from app.claim_verification import report_cited_ids
    receipts = audit.get("tool_receipt_reconciliation") or audit.get("receipt_reconciliation") or {}
    return (not receipts.get("unreceipted_citations")
            and report_cited_ids(report) <= set(receipts.get("verified_ids") or []))


def arxiv_identifier_month(url):
    """Month of the arXiv identifier, independent of journal publication or version date."""
    try:
        parsed = urlsplit(url or '')
        if parsed.hostname not in {'arxiv.org', 'www.arxiv.org', 'export.arxiv.org'}:
            return None
    except ValueError:
        return None
    match = re.fullmatch(r'/(?:abs|pdf|html)/(\d{2})(0[1-9]|1[0-2])\.(\d{4,5})(?:v[1-9]\d*)?(?:\.pdf)?', parsed.path)
    if not match:
        return None
    year, month, number = match.groups()
    if year + month < '0704' or len(number) != (5 if year >= '15' else 4) or not int(number):
        return None
    return f'20{year}-{month}'


_MONTHS = {m: n for n, m in enumerate((
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december"), 1)}


def _publication_date(content, meta):
    """Read explicit publication fields, never a cited event or a copyright year."""
    from datetime import date

    head = " ".join((content or "")[:1700].split())
    if meta.get("source_kind") == "rfc":
        stamp = re.match(r"^.{0,150}?Request for Comments: \d{1,6}\b.{0,240}?\b"
                         r"([A-Za-z]{3,9}) ((?:19|20)\d\d)\b", head, re.I)
        if stamp and (month := _MONTHS.get(stamp[1].lower())):
            return f"{stamp[2]}-{month:02d}"
    if meta.get("pdf_pages"):
        # Require distinct first-page layouts for journal front matter.
        head = re.sub(r"^\[Page 1\] ", "", head, count=1)
        if head.startswith(("Citation:", "Academic Editor:", "Academic Editors:")):
            stamp = re.search(r"\bPublished: (\d{1,2}) ([A-Za-z]{3,9}) ((?:19|20)\d\d)\b", head)
            if not stamp:
                return None
            day, name, year = stamp.groups()
        else:
            stamp = re.match(r"^Received\b.{1,250}?\bdate of publication ([A-Za-z]{3,9}) "
                             r"(\d{1,2}), ((?:19|20)\d\d)\b", head, re.I)
            if not stamp:
                return None
            name, day, year = stamp.groups()
    else:
        stamp = re.match(r"^Posted on ([A-Za-z]{3,9}) (\d{1,2}), ((?:19|20)\d\d)\b", head, re.I)
        if not stamp:
            return None
        name, day, year = stamp.groups()
    try:
        return date(int(year), _MONTHS[name.lower()], int(day)).isoformat()
    except (KeyError, ValueError):
        return None


LEGACY_DATE_MARKER_POLICY = "publication-v1"
DATE_MARKER_POLICY = "publication-v2"


def document_date_span(source):
    """Return a literal web header's date and character offsets, never an inferred event date."""
    from datetime import date

    meta = source.acquisition or {}
    if (meta.get("pdf_pages") or meta.get("source_kind") in ("community", "rfc")
            or meta.get("coverage") in ("snippet_only", "discovery_only")):
        return None
    content = source.content or ""
    head = content[:900]
    if len(content) > len(head):
        head = head[:head.rfind("\n") + 1]
    # A bare date belongs only on its own first line. Keep line boundaries:
    # flattening the document would also accept dates embedded in body prose.
    match = re.match(r"[\s\ufeff]*(?P<stamp>(?P<month>[a-z]{3,9})[ \t]+(?P<day>\d{1,2}),"
                     r"[ \t]+(?P<year>(?:19|20)\d\d))(?=[ \t]*\r?\n)", head, re.I)
    if not match:
        # Internet-Drafts repeat an expiry in the running header. Only the
        # explicit Published field in the front matter describes publication.
        match = re.search(r"(?im)^[ \t]*(?P<stamp>Published:[ \t]*(?:\r?\n[ \t]*)?"
                          r"(?P<day>\d{1,2})[ \t]+(?P<month>[a-z]{3,9})[ \t]+"
                          r"(?P<year>(?:19|20)\d\d))(?=[ \t]*(?:\r?\n|\Z))", head)
        if not match:
            return None
        prefix = head[:match.start()].strip()
        if prefix and not (re.match(r"(?i)^Internet-Draft\b", prefix)
                           or prefix == (getattr(source, "source_title", "") or "").strip()):
            return None
        if re.search(r"(?im)\b(?:abstract|references|bibliography|copyright|status of this memo)\b"
                     r"|©|^\s*\[\d+\]", prefix):
            return None
    if len(match["stamp"]) > 100:
        return None
    try:
        value = date(int(match["year"]), _MONTHS[match["month"].lower()], int(match["day"])).isoformat()
    except (KeyError, ValueError):
        return None
    return value, *match.span("stamp")


def source_date_marker(source, *, include_publication=True, include_document_dates=True):
    """Return a bounded date hint for scope, never an inferred experiment date."""
    month = arxiv_identifier_month(source.source_url)
    if month:
        return {"basis": "arxiv_identifier", "value": month}
    meta = source.acquisition or {}
    if meta.get("pdf_pages"):
        # Only recognize dated front matter, not years in prose or a bibliography.
        opening = " ".join((source.content or "")[:420].split())
        issue = re.match(
            r"^(?:\[Page 1\] )?第\s*\d+\s*卷\s*第\s*\d+\s*期\s*((?:19|20)\d\d)\s*年\s*(0?[1-9]|1[0-2])\s*月",
            opening,
        )
        if issue:
            return {"basis": "issue", "value": f"{issue[1]}-{int(issue[2]):02d}"}
        conference = re.match(
            r"^(?:\[Page 1\] )?This paper is included in the Proceedings of .{1,200}?"
            r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December) "
            r"\d{1,2}(?:\s*[–—-]\s*\d{1,2})?, ((?:19|20)\d\d)\b", opening, re.I,
        )
        if conference:
            return {"basis": "conference", "value": conference[1]}
    if include_publication and (published := _publication_date(source.content, meta)):
        return {"basis": "publication", "value": published}
    if include_publication and include_document_dates and (header := document_date_span(source)):
        return {"basis": "publication", "value": header[0]}
    indexed = str(meta.get("indexed_date") or "")
    if re.fullmatch(r"(?:19|20)\d\d", indexed):
        return {"basis": "index", "value": indexed}
    if re.fullmatch(r"(?:19|20)\d\d-\d\d-\d\d(?:[T ]\d{2}:\d{2}[\d:Z.+-]*)?", indexed):
        try:
            from datetime import datetime
            return {"basis": "index", "value": datetime.fromisoformat(indexed.replace("Z", "+00:00")).date().isoformat()}
        except ValueError:
            pass
    return None


def review_date_hint(marker, window):
    """Compare at the precision recorded. Overlap alone cannot establish timeliness."""
    if not (isinstance(window, dict) and isinstance(marker, dict)):
        return None
    value, basis = marker.get("value"), marker.get("basis")
    if (basis not in ("arxiv_identifier", "issue", "conference", "publication", "index") or not isinstance(value, str)
            or not re.fullmatch(r"(?:19|20)\d\d(?:-\d\d(?:-\d\d)?)?", value)):
        return None
    start = str(window.get("start_date") or "")[:len(value)]
    end = str(window.get("end_date") or "")[:len(value)]
    if not (start or end):
        return None
    scope = "before" if start and value < start else "after" if end and value > end else "overlap"
    return {"basis": basis, "value": value, "scope": scope}


def _source_date_label(citation, window, zh):
    # Preserve the identifier label for older reports without a stored marker.
    month = arxiv_identifier_month(citation.get("source_url"))
    loc = citation.get("locator") or {}
    marker = ({"basis": "arxiv_identifier", "value": month} if month else
              loc.get("date_marker") if isinstance(loc, dict) else None)
    hint = review_date_hint(marker, window)
    if not hint:
        return ""
    labels = {"arxiv_identifier": "arXiv", "issue": "刊期" if zh else "Issue",
              "publication": "发布日期" if zh else "Publication date",
              "conference": "会议年份" if zh else "Conference year", "index": "索引日期" if zh else "Index date"}
    note = labels[hint["basis"]] + " " + hint["value"]
    if hint["scope"] == "before":
        note += " · 早于研究时段" if zh else " · before review period"
    elif hint["scope"] == "after":
        note += " · 晚于研究时段" if zh else " · after review period"
    return f"（{note}）" if zh else f" ({note})"


def build_delivery_view(*, task_id: str, execution_id: str | None, query: str, report: str,
        citations: list[dict], understanding: dict | None, organization_result: dict | None,
        audit: dict | None, source_media: dict | None = None) -> dict:
    """Caller authenticates the actual session owner before supplying any data."""
    from app.claim_verification import report_cited_ids
    digest = report_digest(report)
    cited_ids = report_cited_ids(report)
    if not audited_revision(report, audit):
        audit = None
    frozen = (understanding or {}).get('delivery') or {}
    template, theme = frozen.get('template', 'markdown-v1'), frozen.get('theme', 'plain-v1')
    result = organization_result or {}
    from app.source_figure_extraction import MEDIA_POLICY as FIGURE_MEDIA_POLICY
    figure_media_required=frozen.get('source_figure_policy') is not None
    actual_media=source_media if source_media is not None else result.get('source_media') or {}
    figure_media_ok=(not figure_media_required or frozen.get('source_figure_policy')==FIGURE_MEDIA_POLICY
        and actual_media.get('policy')==FIGURE_MEDIA_POLICY
        and actual_media.get('status') in {'rendered','no_located_pages'}
        and all(page.get('figures') for page in actual_media.get('pages') or []))
    pdf_projection=bool(frozen.get('pdf_chart_policy') and frozen.get('drawing_mode','builtin')=='builtin'
        and frozen.get('layout') is None and ('pdf' in (frozen.get('formats') or [])
            or result.get('delivery_target')=='main_and_appendix_pdf'))
    pdf_issues=[]
    from app.report_quality import reader_quality_satisfied
    summary = result.get('report_summary') or {}
    reader_quality_ok=reader_quality_satisfied(result.get('module_report'),audit,report_summary=summary)
    statistics = result.get('statistics') or summary.get('statistics') or {}
    relationships = result.get('relationship_view') or summary.get('relationships') or {}
    stats_id = statistics.get('snapshot_id')
    all_sources = deepcopy(summary.get('sources') or [])
    from app.claim_verification import canonicalize_report_citations
    report = canonicalize_report_citations(report or '')
    used = {f"citation:{number}" for number in cited_ids}
    if figure_media_required:
        illustrated={key for page in actual_media.get('pages') or [] for key in page.get('evidence_ids') or []}
        used.update(row['citation_id'] for row in citations if (row.get('locator') or {}).get('evidence_id') in illustrated)
    timeline=None;visual_issues=[];missing_events=[]
    from app.report_timeline import POLICY as EVENT_POLICY,build_timeline
    timeline_enabled=(frozen.get('event_timeline_policy')==EVENT_POLICY
        and frozen.get('drawing_mode','builtin')=='builtin' and frozen.get('layout') is None
        and 'evolution' in (((understanding or {}).get('slots') or {}).get('modules') or [])
        and (template!='custom' or any(page.get('module')=='evolution'
            and page.get('chart_kind','auto') in {'auto','timeline','table'} for page in frozen.get('pages') or [])))
    if timeline_enabled:
        timeline,missing_events=build_timeline(result,citations,used)
        visual_issues=[{'location':row['output_id'],'reason':row['reason']} for row in missing_events]
        if timeline:used.update(timeline['citation_ids'])
    from app.report_mechanisms import POLICY as MECHANISM_POLICY,SUPPORTED_POLICIES as MECHANISM_POLICIES,build_mechanism_charts
    mechanism_requested=frozen.get('mechanism_graph_policy') is not None
    mechanism_enabled=(frozen.get('mechanism_graph_policy') in MECHANISM_POLICIES
        and frozen.get('drawing_mode','builtin')=='builtin' and frozen.get('layout') is None
        and 'deep_dive' in (((understanding or {}).get('slots') or {}).get('modules') or []))
    mechanisms=[];visual_requirements=[]
    if mechanism_requested and frozen['mechanism_graph_policy'] not in MECHANISM_POLICIES:
        visual_issues.append({'location':'mechanisms','reason':'mechanism_policy_unsupported'})
    if mechanism_enabled:
        quality=(audit or {}).get('reader_quality') or {}
        mechanisms,visual_requirements=build_mechanism_charts(result,citations,used,quality,actual_media,configuration=frozen)
        for chart in mechanisms:used.update(chart['citation_ids'])
        for requirement in visual_requirements:used.update(requirement.get('citation_ids') or [])
        if quality.get('coverage_complete') is not True:
            visual_issues.append({'location':'mechanisms','reason':'mechanism_reader_scope_unavailable'})
    citations = deepcopy([row for row in citations if row.get('citation_id') in used
                          and not (row.get("locator") or {}).get("discovery_only")])
    window = ((understanding or {}).get('slots') or {}).get('time_window')
    zh = bool(re.search(r'[\u3400-\u9fff]', report[:600]))
    for cit in citations:
        # Keep old receipts and their stored URLs intact. Normalize only
        # literal path/query spaces in the presentation copy for all editions.
        url = cit.get("source_url") or ""
        if " " in url:
            try:
                parsed = urlsplit(url)
                if (parsed.scheme in {"https", "http"} and parsed.hostname and not url.startswith(" ")
                        and not any(ch.isspace() for ch in parsed.netloc) and not parsed.username
                        and not any(ord(ch) < 32 for ch in url)):
                    cit["source_url"] = url.replace(" ", "%20")
            except ValueError:
                pass
        cit['audit_citation_id'] = cit.get('citation_id')
        cit['display_number'] = int(cit['citation_id'].removeprefix('citation:'))
        label = _source_date_label(cit, window, zh)
        if label:
            cit['source_title'] = (cit.get('source_title') or cit.get('title') or cit['source_url']) + label
        loc = cit.get('locator') if isinstance(cit.get('locator'), dict) else {}
        for mkey in ('authors', 'year', 'venue', 'doi', 'cited_by_count', 'coverage_kind'):
            if mkey not in cit and loc.get(mkey) is not None:
                cit[mkey] = loc[mkey]
    changes = ((audit or {}).get("numeric_audit") or {}).get("displayed_differences")
    reader_notes = [_difference_notes(changes, citations, zh)]
    crawl_summary = dict(result.get("crawl_summary") or (audit or {}).get("crawl_summary") or {})
    if crawl_summary.get("fetched_pages"):
        from app.web_focus import unmentioned_teams
        missing = unmentioned_teams(query, report)
        crawl_summary["unmentioned_teams"] = missing
        if missing:
            reader_notes.append(
                "## 团队覆盖范围\n\n正文未提到 " + "、".join(missing) +
                "。这些团队的研究和部署情况仍待核实。" if zh else
                "## Team coverage\n\nThe text does not mention " + ", ".join(missing) +
                ". Their research and deployments remain unassessed here."
            )
    reader_report = report_for_reading(report, citations, reader_notes="\n\n".join(filter(None, reader_notes)))
    sections = _sections(reader_report)
    main_sections, appendix_sections, in_appendix = [], [], False
    for section in sections:
        if section['title'] == '技术附录':
            in_appendix = True
        if section['title'].strip().casefold() in {'references', '参考文献', '参考资料'}:
            continue
        (appendix_sections if in_appendix else main_sections).append(section)
    def reading_markdown(items):
        return '\n\n'.join(row['markdown'] if row['title'] == '报告概览'
            else f"## {row['title']}\n\n{row['markdown']}" for row in items)
    main_report = reading_markdown(main_sections)
    section_ends = {}
    offset = 0
    for section in main_sections:
        offset += len(reading_markdown([section]))
        section_ends[id(section)] = offset
        offset += 2  # Markdown separator between the original sections.
    appendix_report = reading_markdown(appendix_sections)
    aliases = report_for_reading('', citations).strip()
    if aliases:
        main_report += '\n\n'+aliases+'\n'
        if appendix_report:
            appendix_report += '\n\n'+aliases+'\n'
    if appendix_sections:
        sections = main_sections
    narrative = []
    for section in sections:
        if section['title'].strip().casefold() in {'核验结果','references','参考文献','本次保留依据定位','研究对象、口径与冻结配置'}:
            break
        narrative.append(section)
    available_citations = {item['citation_id'] for item in citations if item.get('citation_id')}
    evidence_citations = {item.get('locator', {}).get('evidence_id'): item['citation_id'] for item in citations
        if item.get('citation_id') and isinstance(item.get('locator'), dict)}
    # Provenance of a chart dataset is not an assertion that every citation
    # independently supports every bar. Metric member IDs remain authoritative.
    charts = []
    if timeline:
        charts.append(timeline)
    else:
        # Wire multi-event timeline automatically when dated events are present in result
        try:
            from app.report_timeline import build_multi_event_timeline
            raw_events = result.get('timeline_events') or []
            if len(raw_events) >= 2:
                mt = build_multi_event_timeline(raw_events, available_citations=available_citations)
                if mt:
                    charts.append(mt)
        except Exception:
            pass
    charts.extend(mechanisms)
    # Wire structured source-bound scientific charts (experiment_comparison, scatter, heatmap, radar, multi_panel)
    from app.research_figures import SUPPORTED_CHART_KINDS, build_experiment_comparison_chart
    for extra_chart in result.get('scientific_charts') or []:
        if isinstance(extra_chart, dict) and extra_chart.get('kind') in SUPPORTED_CHART_KINDS:
            cits = set(extra_chart.get('citation_ids') or [])
            if not available_citations or not cits or cits <= available_citations:
                charts.append(deepcopy(extra_chart))
    exp_groups = result.get('experiment_comparison_groups') or []
    if exp_groups and not any(c.get('kind') == 'experiment_comparison' for c in charts):
        try:
            charts.append(build_experiment_comparison_chart(
                '可比实验指标对照', exp_groups, available_citations=available_citations or None))
        except ValueError:
            pass
    technical_rows = []
    fields = [('problem', '问题'), ('mechanism', '机制'), ('conditions', '实验条件'), ('results', '来源结果')]
    for card in (result.get('technical_reading') or {}).get('cards', [])[:20]:
        values, refs = [card.get('title') or card.get('output_id', '')], []
        cell_refs={}
        for key, _ in fields:
            source_fields=card.get('fields') or {}
            members=[source_fields.get(name) or {} for name in
                (('conditions','experimental_design','baselines') if key=='conditions' else (key,))]
            members=[field for field in members if field.get('text') and field.get('proofs')]
            field_refs=[evidence_citations[p['evidence_id']] for field in members for p in field.get('proofs', [])
                if p.get('evidence_id') in evidence_citations]
            values.append('\n'.join(dict.fromkeys(field['text'] for field in members)) if field_refs else '—')
            cell_refs[str(len(values)-1)]=list(dict.fromkeys(field_refs))
            refs.extend(field_refs)
        if refs and any(value != '—' for value in values[1:]):
            technical_rows.append({'values': values, 'citation_ids': list(dict.fromkeys(refs)),
                'cell_citation_ids':cell_refs})
    if len(technical_rows)>1:
        charts.append({'chart_id': 'technical_comparison', 'title': '问题、机制与实验条件对照',
            'module': 'deep_dive', 'kind': 'table', 'unit_label': '来源中的技术说明',
            'columns': ['成果', *[label for _, label in fields]], 'rows': technical_rows,
            'note': '按取得的原文摘要对照机制与条件；不同实验的结果不作为性能排名。',
            'citation_ids': list(dict.fromkeys(ref for row in technical_rows for ref in row['citation_ids']))})
    for key, title, module, kind in [
        ('annual_publications', '已采纳样本的年度发表', 'evolution', 'line'),
        ('classification_publications', '已采纳样本的技术分类', 'landscape', 'bar')]:
        rows = (statistics.get('series') or {}).get(key) or []
        if rows:
            points = [{'label': str(row.get('x', '未知')), 'value': _finite(row.get('y')),
                'metric_id': row.get('metric_id'), 'missing': row.get('y') is None} for row in rows]
            charts.append({'chart_id': key, 'title': title, 'module': module, 'kind': kind,
                'unit': 'publication', 'unit_label': '采纳发表记录（篇）', 'snapshot_id': stats_id,
                'points': points[:200], 'total_points': len(points), 'truncated': len(points) > 200,
                'metric_ids': [row['metric_id'] for row in points if row['metric_id']],
                'citation_ids': [], 'source_binding': 'statistical_snapshot_metric_members_and_dataset_sources',
                'note': '按本报告纳入的发表记录统计；空白年份表示未覆盖，技术分类采用多标签计数。'})
    object_rows = statistics.get('object_rows') or []
    if object_rows:
        charts.append({'chart_id': 'object_publications', 'title': '研究对象的采纳发表样本', 'module': 'landscape',
            'kind': 'bar', 'unit': 'publication', 'unit_label': '采纳发表记录（篇）', 'snapshot_id': stats_id,
            'points': [{'label': row.get('name', row['entity_id']), 'value': _finite(row.get('publication_count')),
                'metric_id': row.get('publication_metric_id')} for row in object_rows[:200]],
            'total_points': len(object_rows), 'truncated': len(object_rows) > 200,
            'metric_ids': [row.get('publication_metric_id') for row in object_rows if row.get('publication_metric_id')],
            'citation_ids': [], 'source_binding': 'statistical_snapshot_metric_members_and_dataset_sources',
            'note': '按各对象的成果署名计数，同一成果可计入多个对象。'})
    entities = {row['entity_id']: row for row in relationships.get('entities', []) if row.get('entity_id')}
    edges = []
    for row in relationships.get('records', []):
        ids = [key for key in row.get('entity_ids', []) if key in entities]
        if len(ids) < 2:
            continue
        proofs = row.get('proofs') or []
        for other in ids[1:]:
            edges.append({'source': ids[0], 'target': other, 'label': row.get('name') or row.get('kind'),
                'kind': row.get('kind'), 'relationship_id': row.get('relationship_id'), 'status': row.get('status'),
                'proofs': deepcopy(proofs), 'event_time': deepcopy(row.get('event_time')),
                'citation_ids': list(dict.fromkeys(evidence_citations[p['evidence_id']] for p in proofs
                    if p.get('evidence_id') in evidence_citations))})
    if edges:
        retained_edges = edges[:100]
        nodes = {key for edge in retained_edges for key in (edge['source'], edge['target'])}
        charts.append({'chart_id': 'source_relationships', 'title': '有来源的关系观察', 'module': 'relationships',
            'kind': 'network', 'unit': 'source_relationship_observation', 'unit_label': '来源关系观察',
            'nodes': [{'id': key, 'label': entities[key].get('name', key)} for key in sorted(nodes)],
            'edges': retained_edges, 'total_edges': len(edges), 'truncated': len(edges) > 100,
            'snapshot_id': relationships.get('schema_version'),
            'note': '连线表示同一来源记录中的参与方；关系种类见数据表。'})
    domains = Counter()
    for citation in {row['citation_id']: row for row in citations if row.get('citation_id')}.values():
        try:
            host = urlsplit(citation.get('source_url', '')).hostname or '内部/未提供域名'
        except ValueError:
            host = '未提供有效域名'
        domains[host] += 1
    if domains:
        charts.append({'chart_id': 'citation_sources', 'title': '本次引用的来源分布', 'module': 'validation',
            'kind': 'bar', 'unit': 'citation', 'unit_label': '引用条目（条）', 'snapshot_id': None,
            'points': [{'label': name, 'value': value, 'metric_id': None} for name, value in domains.most_common(200)],
            'total_points': len(domains), 'truncated': len(domains) > 200,
            'citation_ids': sorted(available_citations), 'source_binding': 'retained_citation_ids',
            'note': '按参考资料所属域名统计引用条目。'})
    corrections=result.get('surface_corrections') or {}
    if not pdf_projection:_apply_surface_corrections(charts,corrections)
    if result.get('delivery_target')=='main_and_appendix_pdf' and not pdf_projection:
        from app.report_pdf import printed_charts
        charts=printed_charts(charts)
    selected_modules = ((understanding or {}).get('slots') or {}).get('modules') or []
    if template == 'custom':
        specs = frozen.get('pages') or []
    elif template == 'markdown-v1':
        specs = [{'page_id': f'section-{index+1}', 'title': section['title'],
            '_section': index, 'chart_kind': 'none'} for index, section in enumerate(sections)]
        if pdf_projection or timeline_enabled or mechanism_enabled:
            from app.organization_purpose import MODULES
            owned={_heading_key(MODULES[row['module_id']][0]):row['module_id']
                for row in (result.get('module_report') or {}).get('modules',[]) if row['module_id'] in MODULES}
            for spec in specs:
                module=owned.get(_heading_key(spec['title']))
                if module and (pdf_projection or module=='evolution' and timeline_enabled or module=='deep_dive' and mechanism_enabled):
                    spec.update(module=module,chart_kind='auto')
    else:
        ordering = PRESET_MODULES.get(template, tuple(MODULE_LABELS))
        ordered_modules = [module for module in ordering if module in selected_modules]
        ordered_modules += [module for module in selected_modules if module not in ordered_modules]
        specs = [{'page_id': module, 'title': MODULE_LABELS[module], 'module': module,
            'chart_kind': 'auto'} for module in ordered_modules if module in MODULE_LABELS]
        if not specs:
            specs = [{'page_id': f'section-{index+1}', 'title': section['title'],
                '_section': index, 'chart_kind': 'auto'} for index, section in enumerate(sections)]
        elif any(section['title'] == '核心判断' for section in sections):
            index = next(i for i, section in enumerate(sections) if section['title'] == '核心判断')
            specs.insert(0, {'page_id': 'core-judgements', 'title': '核心判断', '_section': index, 'chart_kind': 'none'})
        # Generic research has no organization modules, yet can show real
        # citation provenance without inventing a publication corpus.
        if not selected_modules and charts:
            specs.append({'page_id': 'source-coverage', 'title': '证据来源与覆盖', 'module': 'validation', 'chart_kind': 'auto'})
    pages = []
    source_requirements = [row for row in visual_requirements if row.get('source_figure_id')
                           and frozen.get('mechanism_graph_policy') == MECHANISM_POLICY]
    unavailable_originals = {citation for row in visual_requirements
                             if row.get('reason') == 'mechanism_original_figure_unavailable'
                             for citation in row.get('citation_ids') or []}
    work_titles = {card['output_id']:card.get('title') or card['output_id'] for card in
                   (result.get('technical_reading') or {}).get('cards') or []}
    for index, spec in enumerate(specs):
        module, gaps = spec.get('module'), []
        exact = [row for row in sections if _heading_key(row['title']) == _heading_key(spec.get('title', ''))]
        matched = [sections[spec['_section']]] if '_section' in spec else exact
        match_basis = 'original_section' if '_section' in spec else 'exact_title' if exact else 'module_heading_match'
        if not matched and module:
            matched = [row for row in narrative if any(word in row['title'].casefold() for word in SECTION_WORDS.get(module, ()))]
        fragments = [row['markdown'] if len(matched) == 1
            else f"### {row['title']}\n\n{row['markdown']}" for row in matched]
        markdown = '\n\n'.join(fragments)
        if not markdown:
            gaps.append('本次报告未找到该页对应章节；请查看完整报告或修改问题后重新研究。')
        if spec.get('question') and not exact:
            gaps.append('尚无与自定义页面标题精确对应的回答；模块片段仅供参考，未证明已回答本页问题。')
        applicable = [chart for chart in charts if chart.get('module') == module] if module else []
        requested_kind = spec.get('chart_kind', 'auto')
        page_citations = _body_citations(markdown[:16000]) & available_citations
        page_figures = []
        if module == 'deep_dive' and requested_kind in {'auto','flow'} and source_requirements:
            remaining = 16000
            citation_positions = {}
            for section, fragment in zip(matched, fragments):
                if id(section) in section_ends:
                    for citation in _body_citations(fragment[:max(remaining,0)]):
                        citation_positions.setdefault(citation, (section_ends[id(section)],section['title']))
                remaining -= len(fragment) + 2
            for requirement in source_requirements:
                citation = requirement['citation_ids'][0]
                if citation not in citation_positions:
                    continue
                end, title = citation_positions[citation]
                placement = {'page_id':f'page-{index+1}', 'declared_page_id':spec.get('page_id'),
                             'section_title':title, 'after_offset':end}
                requirement.setdefault('main_placements', []).append(placement)
                page_figures.append({**placement, 'requirement_id':requirement['requirement_id'],
                    'output_id':requirement['output_id'], 'title': work_titles[requirement['output_id']],
                    'asset_id':requirement['asset_id'], 'page':requirement['page'],
                    'evidence_id':requirement['original_reference']['proof']['evidence_id'],
                    'figure_id':requirement['source_figure_id'], 'citation_ids':[citation]})
        if (source_requirements or unavailable_originals) and module == 'deep_dive':
            applicable = [chart for chart in applicable if chart.get('kind') != 'flow'
                          or page_citations.intersection(chart.get('citation_ids') or [])]
        if ((result.get('module_report') or {}).get('reader_quality_policy')=='adrs-reader-quality-v1'
                and requested_kind=='auto' and template!='custom' and frozen.get('layout') is None):
            report_module=next((row for row in (result.get('module_report') or {}).get('modules',[])
                if row.get('module_id')==module),{})
            used_metrics={binding['metric_id'] for paragraph in [*report_module.get('paragraphs',[]),
                *report_module.get('appendix',[])] for binding in paragraph.get('statistic_bindings',[])}
            applicable=[chart for chart in applicable if chart['kind'] in {'table','matrix','network','flow','experiment_comparison','multi_panel','heatmap','scatter','radar'}
                or chart.get('kind')=='timeline' or used_metrics.intersection(chart.get('metric_ids',[]))]
        chosen = []
        timeline_gap = None
        if requested_kind != 'none':
            if requested_kind in ('auto', 'table'):
                chosen = applicable
            elif requested_kind=='timeline' and timeline_enabled:
                chosen=[chart for chart in applicable if chart['kind']=='timeline']
            elif requested_kind=='flow' and mechanism_enabled:
                chosen=[chart for chart in applicable if chart['kind']=='flow']
            elif requested_kind in ('experiment_comparison','multi_panel','heatmap','scatter','radar'):
                chosen=[chart for chart in applicable if chart['kind']==requested_kind]
            elif requested_kind in ('bar', 'line', 'timeline'):
                chosen = [chart for chart in applicable if chart['kind'] != 'network'
                    and chart['kind'] not in {'timeline','flow','experiment_comparison','multi_panel','heatmap','scatter','radar'}
                    and (requested_kind == 'bar' or chart['chart_id'] == 'annual_publications' or chart['kind'] == requested_kind)]
            elif requested_kind == 'network':
                chosen = [chart for chart in applicable if chart['kind'] == 'network']
            else:
                gaps.append('此图型尚无内置适配器；请明确改选表格、条形、折线、关系、热力图、散点、雷达或实验对比图。')
            if not chosen and not page_figures and (requested_kind!='auto' or template=='custom'):
                if timeline_enabled and module == 'evolution' and requested_kind == 'timeline':
                    if missing_events:
                        reason = 'requested_timeline_event_evidence_unavailable'
                        timeline_gap = '已引用的成果缺少可核对的发表事件依据，暂时无法绘制时间轴。'
                    else:
                        reason = 'requested_timeline_no_cited_works'
                        timeline_gap = '正文没有引用可用于时间轴的成果。'
                    visual_issues.append({'location':spec['page_id'],'reason':reason})
                gaps.append(timeline_gap or '本页没有匹配图型的可追溯数据，不从正文猜测数值或生成装饰图。')
                if (frozen.get('mechanism_graph_policy')==MECHANISM_POLICY and module=='deep_dive'
                        and requested_kind=='flow'):
                    visual_issues.append({'location':spec['page_id'],'reason':'explicit_mechanism_page_not_fulfilled'})
        chart_refs = []
        for chart in chosen:
            kind = chart['kind'] if requested_kind == 'auto' else requested_kind
            override=(frozen.get('chart_skill_ids') or {}).get(chart['chart_id'])
            chart_refs.append({'chart_id': chart['chart_id'], 'kind': kind,
                **({'drawing_skill_id':override} if override else {})})
        page_md = markdown
        if len(markdown) > 16000:
            cut = markdown.rfind('\n\n', 0, 16000)
            if cut < 10000:
                cut = markdown.rfind('\n', 0, 16000)
            page_md = markdown[:cut if cut >= 8000 else 16000].rstrip()
            gaps.append('页面片段按段落边界显示前约16000字符；完整正文和JSON保留全部内容。')
        source_gap = (frozen.get('mechanism_graph_policy') == MECHANISM_POLICY and module == 'deep_dive'
                      and requested_kind in {'auto','flow'} and (bool(page_citations & unavailable_originals)
                      or requested_kind == 'flow' and not (chosen or page_figures)))
        pages.append({'page_id': f'page-{index+1}', 'declared_page_id': spec.get('page_id'),
            'title': spec.get('title', f'第{index+1}页'), 'question': spec.get('question', ''), 'module': module,
            'markdown': page_md, 'content_match': match_basis if matched else 'not_found',
            'citation_ids': sorted({'citation:'+n for n in re.findall(r'\[(?:citation:)?(\d+)\]',markdown)} & available_citations),
            'charts': chart_refs, 'gaps': gaps,
            **({'source_figures':page_figures} if page_figures else {}),
            **({'source_figure_heading_line':matched[0]['heading_line']} if template == 'markdown-v1'
               and (page_figures or source_gap) and len(matched) == 1 else {}),
            **({'source_figure_gap':True} if source_gap else {}),
            **({'timeline_gap':timeline_gap} if timeline_gap else {}),
            **({'chart_heading_line':matched[0]['heading_line']} if template == 'markdown-v1' and chart_refs
               and len(matched) == 1 and (pdf_projection or timeline_enabled or frozen.get('mechanism_graph_policy') == MECHANISM_POLICY) else {}),
            **({'requested_chart_kind':requested_kind} if pdf_projection else {}),
            'semantics': 'report_excerpt_not_new_facts_or_independent_answer_verification'})
    layout_binding = None
    if frozen.get('layout') is not None:
        from app.report_layout_binding import bind_layout
        # The layout supplies its own cover title; do not repeat the Markdown
        # document heading inside its first narrative slot.
        layout_narrative = deepcopy(narrative)
        if layout_narrative and layout_narrative[0]['title'] == '报告概览':
            layout_narrative[0]['markdown'] = re.sub(r'^\s*#\s+[^\n]+\n?', '', layout_narrative[0]['markdown'], count=1)
        layout_binding, pages, charts = bind_layout(frozen['layout'], narrative=layout_narrative, charts=charts,
            statistics=statistics, citations=citations, result=result, slots=(understanding or {}).get('slots') or {},
            task_id=task_id, execution_id=execution_id, descriptor_id=frozen.get('descriptor_id'),
            chart_skill_ids=frozen.get('chart_skill_ids') or {})
    if pdf_projection:
        from app.report_pdf import project_pdf_view
        charts,pages,pdf_issues=project_pdf_view(charts,pages,frozen['pdf_chart_policy'])
        _apply_surface_corrections(charts,corrections)
    for requirement in visual_requirements:
        if requirement.get('required') is None:
            visual_issues.append({'location':requirement['requirement_id'],
                'reason':requirement.get('reason') or 'mechanism_reader_need_not_assessed'})
            continue
        if requirement.get('source_figure_id'):
            if (frozen.get('mechanism_graph_policy') == MECHANISM_POLICY and not requirement.get('main_placements')
                    and any(row.get('destination') == 'main' and row.get('output_id') == requirement['output_id']
                            for row in (audit or {}).get('reader_quality',{}).get('work_coverage',[]))):
                visual_issues.append({'location':requirement['requirement_id'],'reason':'required_mechanism_not_referenced'})
            continue
        actual=next((row for row in charts if row.get('source_chart_id',row['chart_id'])==requirement.get('chart_id')),None)
        placed=bool(actual and any(ref['chart_id']==actual['chart_id'] and ref['kind']=='flow'
            for page in pages for ref in page.get('charts') or []))
        if placed:requirement.update(status='source_descriptor_referenced_pending_semantic_and_visual_review',chart_id=actual['chart_id'])
        elif requirement['required']:
            visual_issues.append({'location':requirement['requirement_id'],
                'reason':requirement.get('reason') or 'required_mechanism_not_referenced'})
    drawing_mode = frozen.get('drawing_mode', 'builtin')
    formats = frozen.get('formats') or ['markdown']
    drawing = {'requested_mode': drawing_mode, 'requested_skill_ids': frozen.get('drawing_skill_ids') or [],
        'skill_versions': frozen.get('skill_versions') or [], 'renderer': VERSION if drawing_mode == 'builtin' else None,
        'status': 'ready' if drawing_mode == 'builtin' else 'blocked_adapter_unavailable',
        'reason': None if drawing_mode == 'builtin' else '所选Skill尚无受信绘图执行适配器；未执行该Skill、未静默换用内置图。请改选内置后重新研究。'}
    if drawing_mode!='builtin':
        from app.research_figures import VERSION as FIGURE_VERSION, _drawing_data, figure_requests
        execution=result.get('chart_rendering') or {}
        requests=figure_requests(charts,pages)
        used={item['chart_id'] for item in requests}
        data_identity=identity(_drawing_data(requests))
        policy=frozen.get('drawing_policy') or {}
        bound=(execution.get('version')==FIGURE_VERSION and execution.get('status')=='rendered'
            and execution.get('task_id')==task_id and execution.get('execution_id')==execution_id
            and execution.get('descriptor_id')==frozen.get('descriptor_id')
            and execution.get('data_identity')==data_identity and execution.get('skills')==policy.get('skills'))
        assets=execution.get('assets') or []
        request_by_id={item['chart_id']:item for item in requests}
        valid_assets=(bound and {item.get('chart_id') for item in assets}==used and len(assets)==len(used)
            and all(str(item.get('svg','')).startswith('data:image/svg+xml;base64,')
                and str(item.get('png','')).startswith('data:image/png;base64,')
                and item.get('source_chart_id')==request_by_id[item['chart_id']]['source_chart_id']
                and item.get('presentation')==request_by_id[item['chart_id']]['presentation']
                and item.get('drawing_skill_id')==request_by_id[item['chart_id']].get('drawing_skill_id') for item in assets))
        no_figures=bool(layout_binding is not None and not requests and not layout_binding['required_missing'])
        drawing.update(renderer=execution.get('adapter'),status='not_needed' if no_figures else 'rendered' if valid_assets else 'blocked',
            reason=None if valid_assets or no_figures else execution.get('reason') or 'drawing_not_rendered_or_input_changed',
            skills=policy.get('skills',[]),visual_review=execution.get('visual_review','not_run'))
        if valid_assets:
            for chart in charts:
                matches=[item for item in assets if item.get('source_chart_id')==chart['chart_id']]
                if matches:chart['rendered_assets']=deepcopy(matches)
    surface_ok=True
    if (result.get('module_report') or {}).get('surface_review_policy')=='adrs-report-surfaces-v1':
        from app.report_surface_review import surface_binding
        surface_review=(audit or {}).get('surface_review') or {}
        surface_ok=(surface_review.get('passed') is True and surface_review.get('binding')==
            surface_binding(charts,source_media if source_media is not None else result.get('source_media'),
                visual_requirements if mechanism_requested else None))
    references_complete = cited_ids <= {cit["display_number"] for cit in citations}
    crawl_summary["cited_sources"] = len(cited_ids)
    from app.evidence_selection import cited_site_summary
    crawl_summary.update(cited_site_summary(
        cit.get("source_url") for cit in citations if cit["display_number"] in cited_ids
    ))
    view = {'schema_version': VERSION, 'task_id': task_id, 'execution_id': execution_id,
        'report_sha256': digest, 'cited_ids': sorted(cited_ids), 'crawl_summary': crawl_summary,
        'delivery_complete': references_complete and surface_ok and reader_quality_ok and not bool((result.get('module_report') or {}).get('issues'))
            and not pdf_issues and not visual_issues and figure_media_ok
            and drawing['status'] in {'ready','rendered','not_needed'}
            and not (layout_binding and layout_binding['required_missing'])
            and bool(audit) and not audit.get('needs_review',True) and not audit.get('audit_incomplete',False),
        'template': template, 'theme': theme, 'descriptor_id': frozen.get('descriptor_id'),
        'configuration_origin': 'frozen_task' if frozen else 'legacy_report_readonly_compatibility',
        **({'template_revision':deepcopy(frozen['template_revision'])} if frozen.get('template_revision') else {}),
        'title': (re.search(r'^#\s+(.+)$', report, re.M).group(1)[:180]
            if re.search(r'^#\s+(.+)$', report, re.M) else query[:180]),
        'question':query, 'report_markdown': reader_report,
        'main_report_markdown': main_report, 'appendix_markdown': appendix_report,
        'review_status':'draft_needs_review' if pdf_issues or visual_issues or not figure_media_ok or not surface_ok or not reader_quality_ok or not audit or audit.get('needs_review',True) else 'automatic_review_completed_human_review_pending',
        'pages': pages, 'charts': charts, 'drawing': drawing,
        **({'pdf_chart_policy':frozen['pdf_chart_policy'],'pdf_projection_issues':pdf_issues} if pdf_projection else {}),
        **({'event_timeline_policy':EVENT_POLICY,'visualization_issues':visual_issues} if timeline_enabled else {}),
        **({'mechanism_graph_policy':frozen['mechanism_graph_policy'],'visual_requirements':visual_requirements,
            'visualization_issues':visual_issues} if mechanism_requested else {}),
        'source_media':deepcopy(actual_media if figure_media_required else source_media or {'status':'not_loaded','pages':[]}),
        **({'layout_binding':layout_binding} if layout_binding is not None else {}),
        'sources': all_sources, 'citations': citations, 'audit': deepcopy(audit),
        'statistics': deepcopy(statistics), 'module_results': {key: deepcopy(result.get(field)) for key, field in
            [('relationships', 'relationship_view'), ('deep_dive', 'technical_reading'), ('evolution', 'trend_view'), ('actions', 'actions')]},
        'gaps': list(dict.fromkeys(str(gap) for gap in [*(summary.get('gaps') or []), *(result.get('gaps') or []),
            *(['未保存正文来源支持审核，不能把已生成报告标为已核实。'] if not audit else []),
            *(['所需图表尚无可用的PDF表示，报告图文交付未完成。'] if pdf_issues else []),
            *(['所需可视化仍有来源或呈现缺口。'] if visual_issues else []),
            *(['所需论文图块未完成，不能用整页预览替代。'] if not figure_media_ok else [])])),
        'formats': [{'format': name, 'status': 'compile_on_demand' if name == 'tex_pdf' else
            'ready' if name in {'markdown', 'html', 'json', 'pdf', 'pptx', 'tex'} else 'adapter_unavailable',
            'alternative': {'pdf':'browser_print_to_pdf', 'tex_pdf':'tex'}.get(name),
            'presentation': {'pdf':'server_pdf_from_same_reviewed_report', 'html':'standalone_interactive',
                'markdown':'source_text', 'json':'structured_data', 'pptx':'editable_slides',
                'tex':'xelatex_source', 'tex_pdf':'xelatex_pdf'}.get(name)} for name in formats],
        'full_report_available': True, 'effects': {'model_calls': 0, 'network_calls': 0, 'permissions_changed': False}}
    if source_media and source_media.get('status')=='blocked':view['delivery_complete']=False
    view['artifact_id'] = identity({'view': view, 'report': report})
    return view
