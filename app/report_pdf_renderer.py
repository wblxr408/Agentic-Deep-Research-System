"""Fixed ReportLab layout; source text is escaped, images are retained PNGs."""
from __future__ import annotations

import base64
import io
import xml.etree.ElementTree as ET
import json
import re
import sys
import unicodedata
from contextlib import redirect_stdout
from datetime import datetime, timezone
from html import escape
from urllib.parse import urlsplit


def inline(text):
    value=escape(re.sub(r'\\([\\`*_{}\[\]()#+\-.!|>])',r'\1',str(text)))
    superscripts=str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾','0123456789+-=()')
    value=re.sub(r'[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾]+',
        lambda match:'<super>'+match[0].translate(superscripts)+'</super>',value)
    value=re.sub(r'\*\*([^*]+)\*\*',r'<b>\1</b>',value)
    value=re.sub(r'`([^`]+)`',r'<font name="Courier">\1</font>',value)
    def link(match):
        url=match[2]
        return f'<a href="{url}">{match[1]}</a>' if urlsplit(url).scheme in {'https','http'} else match[1]
    value=re.sub(r'\[([^\]]+)\]\(([^)]+)\)',link,value)
    # Render safe inline Markdown (**bold**, *italic*, `code`) into ReportLab XML tags after HTML escaping
    value=re.sub(r'`([^`]+)`',r'<font face="Courier">\1</font>',value)
    value=re.sub(r'\*\*([^*]+)\*\*',r'<b>\1</b>',value)
    value=re.sub(r'(?<!\*)\*([^*\n]+)\*(?!\*)',r'<i>\1</i>',value)
    return re.sub(r'\[(?:citation:)?(\d+)\]',r'<a href="#source-\1">[\1]</a>',value)


def prose(markdown):
    blocks=[];paragraph=[];rows=[];code_lines=[];in_code=False
    def flush():
        if paragraph:blocks.append('<p>'+inline(' '.join(paragraph))+'</p>');paragraph.clear()
        if rows:
            blocks.append('<table>'+''.join('<tr>'+''.join('<td>'+inline(cell)+'</td>' for cell in row)+'</tr>' for row in rows)+'</table>')
            rows.clear()
    for line in markdown.splitlines():
        stripped=line.strip()
        if stripped.startswith(('```','~~~')):
            flush()
            if in_code:
                blocks.append('<pre>'+escape('\n'.join(code_lines))+'</pre>')
                code_lines.clear();in_code=False
            else:
                in_code=True
            continue
        if in_code:
            code_lines.append(line)
            continue
        if re.match(r'^\s*\[(?:citation:)?\d+\]:\s*<?https?://',line):
            flush()
            # The numbered source list replaces both the markdown reference
            # definitions and their standalone separator, never code blocks.
            if blocks and blocks[-1] == '<p>---</p>':
                blocks.pop()
            continue
        heading=re.match(r'^(#{1,4})\s+(.+)',line)
        bullet=re.match(r'^\s*[-*•]\s+(.+)',line)
        ordered=re.match(r'^\s*(\d+[.)])\s+(.+)',line)
        quote=re.match(r'^\s*>\s?(.*)',line)
        if not stripped:flush()
        elif heading:
            flush();level=min(len(heading[1]),3)
            blocks.append(f'<h{level}>'+inline(heading[2])+f'</h{level}>')
        elif bullet:
            flush()
            blocks.append('<li_bullet>'+inline(bullet[1])+'</li_bullet>')
        elif ordered:
            flush()
            blocks.append('<li_ordered>'+inline(ordered[1]+' '+ordered[2])+'</li_ordered>')
        elif quote:
            flush()
            if quote[1].strip():
                blocks.append('<blockquote>'+inline(quote[1].strip())+'</blockquote>')
        elif line.startswith('|'):
            if paragraph:flush()
            if not re.fullmatch(r'[| :\-]+',line):rows.append([cell.strip() for cell in line.strip('|').split('|')])
        else:
            if rows:flush()
            paragraph.append(line)
    if in_code and code_lines:
        blocks.append('<pre>'+escape('\n'.join(code_lines))+'</pre>')
    flush()
    return ''.join(blocks)


def referenced_charts(charts,images,figure_refs):
    """Render the same referenced, reviewed descriptors without model calls."""
    from app.figure_renderer import render as render_figures
    body=''
    for index,chart in enumerate(charts):
        kind=chart['pdf_presentation']
        body+='<h3>'+inline(chart['title'])+'</h3>'
        if kind=='timeline':
            from app.report_timeline import PANEL_SIZE
            events=chart.get('events') or []
            if not events or len(events)>1000:raise ValueError('pdf_timeline_event_count_invalid')
            lower=min(event['lower'] for event in events);upper=max(event['upper'] for event in events)
            for offset in range(0,len(events),PANEL_SIZE):
                panel={**chart,'events':events[offset:offset+PANEL_SIZE],'axis_lower':lower,'axis_upper':upper}
                rendered=render_figures({'charts':[panel],'plan':{'figures':[{
                    'chart_id':chart['chart_id'],'kind':'timeline','width':8,'height':6,'dpi':180,'palette':'colorblind'}]}})
                asset=rendered['assets'][0];name=f'chart-{index}-events-{offset}.png'
                images[name]=base64.b64decode(asset['png'].split(',',1)[1],validate=True)
                body+=f'<img src="{name}" width="470" height="352.5"/>'
                body+='<p>'+inline(f'事件{offset+1}—{min(offset+PANEL_SIZE,len(events))}／{len(events)}；所有分面使用同一时间范围。')+'</p>'
                for event in panel['events']:
                    date_kind='预印本版本日期' if event['date_kind']=='preprint_version' else '发表日期'
                    refs=' '.join('['+ref.replace('citation:','')+']' for ref in event['citation_ids'])
                    body+='<p>'+inline(event['label']+'；'+date_kind+'：'+event['date_label']+'。 '+refs)+'</p>'
                    if event.get('detail'):body+='<p>'+inline('机制：'+event['detail'])+'</p>'
        elif kind=='table':
            columns=chart.get('columns') or [];rows=chart.get('rows') or []
            if not rows and chart.get('events'):
                columns=['成果','日期与口径','机制']
                rows=[{'values':[event['label'],event['date_label']+'；'+
                    ('预印本版本日期' if event['date_kind']=='preprint_version' else '发表日期'),event.get('detail') or '未取得机制说明'],
                    'citation_ids':event['citation_ids']} for event in chart['events']]
            elif not rows and chart.get('points'):
                columns=['条目',chart['unit_label']]
                rows=[{'values':[point['label'],'未覆盖' if point.get('value') is None else str(point['value'])],
                    'citation_ids':chart.get('citation_ids') or []} for point in chart['points']]
            elif not rows and chart.get('edges'):
                names={node['id']:node['label'] for node in chart.get('nodes') or []}
                columns=['参与方','参与方','来源关系']
                rows=[{'values':[names[edge['source']],names[edge['target']],edge.get('label','')],
                    'citation_ids':edge.get('citation_ids') or []} for edge in chart['edges']]
            if not columns or not rows or any(len(row['values'])!=len(columns) for row in rows):
                raise ValueError('pdf_table_descriptor_invalid')
            body+='<table><tr>'+''.join('<td>'+inline(column)+'</td>' for column in columns)+'</tr>'
            for row in rows:
                body+='<tr>'
                for column,value in enumerate(row['values']):
                    cells=row.get('cell_citation_ids')
                    refs=cells.get(str(column),[]) if isinstance(cells,dict) else row.get('citation_ids',[])
                    numbers=[str(ref).replace('citation:','') for ref in refs]
                    figure_refs.update(int(number) for number in numbers if number.isdigit())
                    body+='<td>'+inline(str(value)+' '+' '.join('['+number+']' for number in numbers))+'</td>'
                body+='</tr>'
            body+='</table>'
        else:
            if kind not in {'bar','line','network','flow','experiment_comparison','multi_panel','heatmap','scatter','radar'}:
                raise ValueError('pdf_plot_kind_unsupported')
            fig_w = 8.0 if kind in {'multi_panel','experiment_comparison','heatmap'} else 6.5
            fig_h = 5.5 if kind in {'multi_panel','experiment_comparison','heatmap'} else 5.0
            rendered=render_figures({'charts':[chart],'plan':{'figures':[{
                'chart_id':chart['chart_id'],'kind':kind,'width':fig_w,'height':fig_h,
                'dpi':240,'palette':'colorblind'}]}})
            asset=rendered['assets'][0];name=f'chart-{index}.png'
            images[name]=base64.b64decode(asset['png'].split(',',1)[1],validate=True)
            size=asset['size_inches'];height=470*size['height']/size['width']
            body+=f'<img src="{name}" width="470" height="{height}"/>'
            body+='<p>'+inline(' '.join(asset['notes']))+'</p>'
            if kind=='flow':
                labels={node['id']:node['label'] for node in chart['nodes']}
                relations={'data_flow':'数据流','control_flow':'控制流','dependency':'依赖','feedback':'反馈'}
                for node in chart['nodes']:
                    body+='<p>'+escape('组件：'+node['label'])+' '+inline(' '.join('['+ref.replace('citation:','')+']' for ref in node['citation_ids']))+'</p>'
                for edge in chart['edges']:
                    body+='<p>'+escape(labels[edge['source']]+' → '+labels[edge['target']]+'；'+relations[edge['relation']]
                        +'：'+edge['label'])+' '+inline(' '.join('['+ref.replace('citation:','')+']' for ref in edge['citation_ids']))+'</p>'
        if chart.get('note'):body+='<p>'+inline(chart['note'])+'</p>'
        if chart.get('truncated'):
            shown=len(chart.get('points') or chart.get('edges') or [])
            total=chart.get('total_points') or chart.get('total_edges') or shown
            body+='<p>'+inline(f'本视图保留{shown}/{total}个条目；图示范围另见图注，不代表全部成员。')+'</p>'
        refs=[str(ref).replace('citation:','') for ref in chart.get('citation_ids') or []]
        figure_refs.update(int(ref) for ref in refs if ref.isdigit())
        if refs:body+='<p>'+inline(' '.join('['+ref+']' for ref in refs))+'</p>'
    return body


def original_figure(figure, name, images):
    data = figure.get('png') or ''
    if not data.startswith('data:image/png;base64,'):
        raise ValueError('pdf_original_figure_missing')
    raw = base64.b64decode(data.split(',',1)[1],validate=True)
    if len(raw) > 1_500_000:
        raise ValueError('pdf_image_limit')
    images[name] = raw
    width = min(470,490*figure['width']/figure['height'])
    height = width*figure['height']/figure['width']
    # The paper's caption can contain its own unrelated [n] references.
    return ('<h3>'+escape(figure['label'])+'</h3>'
            + f'<img src="{name}" width="{width}" height="{height}"/>'
            + '<p>'+escape(figure['layout']['caption'])+'</p>')


def illustrated_prose(markdown, placements, images):
    pieces = []
    last = 0
    for index, placement in enumerate(placements):
        offset = placement['after_offset']
        if type(offset) is not int or not last <= offset <= len(markdown):
            raise ValueError('pdf_original_figure_position_invalid')
        pieces.append(prose(markdown[last:offset]))
        pieces.append('<p>'+escape(placement['title'])+' · 原文第 '+str(placement['page'])+' 页 '
                      +inline(' '.join('['+ref.removeprefix('citation:')+']' for ref in placement['citation_ids']))+'</p>')
        pieces.append(original_figure(placement['figure'], f'main-original-{index}.png', images))
        last = offset
    pieces.append(prose(markdown[last:]))
    return ''.join(pieces)


def _register_pdf_fonts(pdfmetrics, UnicodeCIDFont):
    """Register a true Regular+Bold CJK font family when system TTF/TTC is present; fallback to STSong-Light."""
    from pathlib import Path
    from reportlab.pdfbase.ttfonts import TTFont
    font_candidates = [
        ('AdrsCJK', Path(r'C:\Windows\Fonts\msyh.ttc'), Path(r'C:\Windows\Fonts\msyhbd.ttc')),
        ('AdrsCJK', Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'), Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc')),
        ('AdrsCJK', Path('/usr/share/fonts/truetype/wqy/wqy-microhei.ttc'), Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc')),
    ]
    for fam, reg_path, bold_path in font_candidates:
        if reg_path.exists():
            try:
                pdfmetrics.registerFont(TTFont(f'{fam}-Regular', str(reg_path), subfontIndex=0))
                if bold_path.exists():
                    pdfmetrics.registerFont(TTFont(f'{fam}-Bold', str(bold_path), subfontIndex=0))
                    bold_name = f'{fam}-Bold'
                else:
                    bold_name = f'{fam}-Regular'
                pdfmetrics.registerFontFamily(fam, normal=f'{fam}-Regular', bold=bold_name,
                    italic=f'{fam}-Regular', boldItalic=bold_name)
                return f'{fam}-Regular', bold_name
            except Exception:
                continue
    pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
    pdfmetrics.registerFontFamily('STSong-Light',normal='STSong-Light',bold='STSong-Light',
        italic='STSong-Light',boldItalic='STSong-Light')
    return 'STSong-Light', 'STSong-Light'


def _visual_str_width(text: str) -> float:
    """Compute visual width accounting for wide CJK glyphs (1.9x) vs ASCII (1.0x)."""
    plain = re.sub(r'<[^>]+>', '', str(text or ''))
    total = 0.0
    for ch in plain:
        total += 1.85 if unicodedata.east_asian_width(ch) in 'WFA' else 1.0
    return total


def _proportional_col_widths(rows, total_width):
    ncols = max(map(len, rows))
    if ncols <= 1:
        return [total_width]
    col_scores = []
    for c in range(ncols):
        widths = sorted(
            _visual_str_width(row[c].text if hasattr(row[c], 'text') else str(row[c]))
            for row in rows if c < len(row)
        )
        p85 = widths[min(len(widths) - 1, int(len(widths) * 0.85))] if widths else 6.0
        col_scores.append(max(6.0, min(80.0, float(p85))))
    total_score = sum(col_scores) or 1.0
    min_frac = max(0.09, min(0.14, 0.72 / ncols))
    raw_fracs = [max(min_frac, min(0.50, s / total_score)) for s in col_scores]
    frac_sum = sum(raw_fracs) or 1.0
    return [total_width * (f / frac_sum) for f in raw_fracs]


def render(payload):
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Image, LongTable, Table, TableStyle,
        PageBreak, CondPageBreak, Preformatted, KeepTogether, Spacer,
    )
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas as pdf_canvas
    body_font, bold_font = _register_pdf_fonts(pdfmetrics, UnicodeCIDFont)
    if payload.get('part') not in {'main','appendix'}:raise ValueError('pdf_part_invalid')
    images={}
    body=illustrated_prose(payload['markdown'],payload.get('main_source_figures') or [],images)
    if payload['part']=='appendix' and not payload['markdown'].strip():raise ValueError('pdf_appendix_empty')
    # The prose appendix already owns technical detail. Do not print the same
    # full matrix a second time. Retained original figures keep their reviewed
    # captions and explanations; page layout is deterministic, not model-made.
    figure_refs=set()
    if payload['part']=='main' and payload.get('pdf_chart_policy'):
        from app.report_pdf import PDF_CHART_POLICY
        if payload['pdf_chart_policy']!=PDF_CHART_POLICY:raise ValueError('pdf_chart_policy_unsupported')
        body+=referenced_charts(payload.get('charts') or [],images,figure_refs)
    elif payload['part']=='main':
        comparison=next((chart for chart in payload.get('charts',[])
            if chart.get('chart_id')=='technical_comparison' and chart.get('rows')),None)
        if comparison:
            # The main report uses the reviewed problem/mechanism columns;
            # experimental conditions remain in the technical appendix.
            table='<h3>代表成果的问题与机制</h3><table><tr><td>成果</td><td>问题</td><td>机制</td></tr>'
            for row in comparison['rows']:
                cells=[]
                for index,value in enumerate(row['values'][:3]):
                    refs=(row.get('cell_citation_ids') or {}).get(str(index),[])
                    numbers=[str(ref).replace('citation:','') for ref in refs]
                    figure_refs.update(int(n) for n in numbers if n.isdigit())
                    cells.append('<td>'+inline(str(value)+' '+' '.join('['+n+']' for n in numbers))+'</td>')
                table+='<tr>'+''.join(cells)+'</tr>'
            table+='</table>'
            from app.organization_purpose import MODULES
            heading='<h2>'+inline(MODULES['deep_dive'][0])+'</h2>'
            body=body.replace(heading,heading+table,1) if heading in body else body+table
        networks=[chart for chart in payload.get('charts',[]) if chart.get('kind')=='network'
            and chart.get('nodes') and len(chart['nodes'])<=24 and len(chart.get('edges',[]))<=60]
        if networks:
            from app.figure_renderer import render as render_figures
            rendered=render_figures({'charts':networks,'plan':{'figures':[
                {'chart_id':chart['chart_id'],'kind':'network','width':10,'height':5,
                    'dpi':160,'palette':'colorblind'} for chart in networks]}})
            for index,asset in enumerate(rendered['assets']):
                name=f'relations-{index}.png'
                images[name]=base64.b64decode(asset['png'].split(',',1)[1],validate=True)
                chart=networks[index]
                body+='<h2>'+inline(chart['title'])+'</h2>'
                body+=f'<img src="{name}" width="470" height="235"/>'
                body+='<p>'+inline(' '.join(asset['notes']))+'</p>'
                refs=[str(ref).replace('citation:','') for ref in chart.get('citation_ids',[])]
                figure_refs.update(int(ref) for ref in refs if ref.isdigit())
                body+='<p>'+inline(' '.join('['+ref+']' for ref in refs))+'</p>'
    explanation_anchors={}
    for index,page in enumerate(payload.get('original_pages',[])):
        body+='<pagebreak/>'
        body+='<h2>'+inline(' / '.join(page.get('titles',[])))+' · 原文第 '+str(page['page'])+' 页</h2>'
        explanation=page.get('explanation') or ''
        explanation_key=((page.get('report_anchor') or {}).get('paragraph_id'),explanation)
        if explanation_key in explanation_anchors:
            body+='<p>关联说明：<a href="#'+explanation_anchors[explanation_key]+'">查看同组说明</a></p>'
        else:
            anchor=f'original-explanation-{index}'
            explanation_anchors[explanation_key]=anchor
            body+='<p id="'+anchor+'">'+inline(explanation)+'</p>'
        if page.get('presentation')=='original_pdf_figure_groups':
            if not page.get('figures'):raise ValueError('pdf_original_figure_missing')
            for figure_index,figure in enumerate(page['figures']):
                body+=original_figure(figure,f'original-{index}-figure-{figure_index}.png',images)
        else:
            data=page.get('png','')
            if not data.startswith('data:image/png;base64,'):raise ValueError('pdf_original_image_missing')
            raw=base64.b64decode(data.split(',',1)[1],validate=True)
            if len(raw)>1_500_000:raise ValueError('pdf_image_limit')
            name=f'original-{index}.png';images[name]=raw
            width=min(470,490*page['width']/page['height']);height=width*page['height']/page['width']
            body+=f'<img src="{name}" width="{width}" height="{height}"/>'
        # The retained whole page already contains its literal caption. Do
        # not duplicate long extraction windows as another caption paragraph.
        source_url=page.get('source_url') or ''
        if urlsplit(source_url).scheme in {'http','https'}:
            body+='<p><a href="'+escape(source_url,quote=True)+'">原始论文</a></p>'
    references=[]
    used={int(number) for number in re.findall(r'\[(?:citation:)?(\d+)\]',payload['markdown'])}|figure_refs
    page_evidence={key for page in payload.get('original_pages',[]) for key in page.get('evidence_ids',[])}
    emitted_source_ids: set[str] = set()
    for source in (payload.get('sources') or payload.get('citations') or []):
        number=str(source.get('citation_id','')).replace('citation:','')
        if not number.isdigit():continue
        if int(number) not in used and (source.get('locator') or {}).get('evidence_id') not in page_evidence:continue
        emitted_source_ids.add(number)
        url=source.get('source_url') or ''
        label=source.get('title') or source.get('source_title') or url
        source_link=('<a href="'+escape(url,quote=True)+'">'+escape(url)+'</a>'
            if urlsplit(url).scheme in {'http','https'} else '')
        references.append(f'<p id="source-{number}">[{number}] '+
            (source_link if label==url and source_link else inline(label)+(' · '+source_link if source_link else ''))+'</p>')
    body+='<h2>来源</h2>'+''.join(references)
    # Strip internal #source-N hrefs that lack a matching anchor to prevent ReportLab unresolved destination errors.
    body = re.sub(
        r'<a href="#source-(\d+)">\[(\d+)\]</a>',
        lambda m: m.group(0) if m.group(1) in emitted_source_ids else f'[{m.group(2)}]',
        body,
    )
    styles={
        'p':ParagraphStyle('body',fontName=body_font,fontSize=10.2,leading=16.2,
            spaceAfter=8.5,wordWrap='CJK',textColor=colors.HexColor('#1e2f3a')),
        'caption':ParagraphStyle('caption',fontName=body_font,fontSize=8.8,leading=13.2,
            spaceBefore=3,spaceAfter=10,wordWrap='CJK',textColor=colors.HexColor('#546975')),
        'li_bullet':ParagraphStyle('bullet',fontName=body_font,fontSize=10.0,leading=15.5,
            leftIndent=16,firstLineIndent=-9,spaceAfter=5,wordWrap='CJK',textColor=colors.HexColor('#1e2f3a')),
        'li_ordered':ParagraphStyle('ordered',fontName=body_font,fontSize=10.0,leading=15.5,
            leftIndent=18,firstLineIndent=-12,spaceAfter=5,wordWrap='CJK',textColor=colors.HexColor('#1e2f3a')),
        'blockquote':ParagraphStyle('quote',fontName=body_font,fontSize=9.8,leading=15.2,
            wordWrap='CJK',textColor=colors.HexColor('#183640')),
        'pre':ParagraphStyle('code',fontName='Courier',fontSize=8.5,leading=12.4,
            leftIndent=8,rightIndent=8,spaceBefore=6,spaceAfter=9,backColor=colors.HexColor('#f4f6f7'),
            borderPadding=6,textColor=colors.HexColor('#18303a')),
        'th':ParagraphStyle('table_head',fontName=bold_font,fontSize=9.5,leading=13.8,
            wordWrap='CJK',textColor=colors.HexColor('#0f2c38')),
        'td':ParagraphStyle('table_cell',fontName=body_font,fontSize=9.2,leading=13.6,
            wordWrap='CJK',textColor=colors.HexColor('#1e2f3a')),
        'h1':ParagraphStyle('title',fontName=bold_font,fontSize=21,leading=28,
            spaceAfter=14,wordWrap='CJK',textColor=colors.HexColor('#0f212b'),keepWithNext=True),
        'h2':ParagraphStyle('section',fontName=bold_font,fontSize=14.5,leading=21,
            spaceBefore=18,spaceAfter=8,wordWrap='CJK',textColor=colors.HexColor('#0e6b60'),keepWithNext=True),
        'h3':ParagraphStyle('subsection',fontName=bold_font,fontSize=11.8,leading=17.5,
            spaceBefore=12,spaceAfter=6,wordWrap='CJK',textColor=colors.HexColor('#144752'),keepWithNext=True),
        'masthead_eyebrow':ParagraphStyle('masthead_eyebrow',fontName=bold_font,fontSize=8.2,leading=11,
            textColor=colors.HexColor('#e8999c'),spaceAfter=4),
        'masthead_title':ParagraphStyle('masthead_title',fontName=bold_font,fontSize=19.5,leading=26,
            wordWrap='CJK',textColor=colors.white,spaceAfter=7),
        'masthead_meta':ParagraphStyle('masthead_meta',fontName=body_font,fontSize=8.8,leading=13,
            wordWrap='CJK',textColor=colors.HexColor('#c8ddd9')),
    }
    def inner(element):
        value=ET.tostring(element,encoding='unicode')
        return value[value.index('>')+1:value.rindex('<')]

    content_w = A4[0] - 84
    flow=[]
    # Structured Executive Masthead Header Block on page 1
    doc_title = str(payload.get('title') or 'ADRS Research Report')
    is_zh_pdf = bool(re.search(r'[\u3400-\u9fff]', doc_title + payload.get('markdown', '')[:600]))
    date_str = str(payload.get('generated_at') or datetime.now(timezone.utc).strftime('%Y-%m-%d'))[:16]
    crawl_sum = payload.get('crawl_summary') if isinstance(payload.get('crawl_summary'), dict) else {}
    audit_sum = payload.get('verification_summary') or payload.get('audit_summary') or {}
    meta_chips = [date_str]
    if crawl_sum.get('discovered_pages'):
        if is_zh_pdf:
            meta_chips.append(
                f"{crawl_sum.get('discovered_pages', 0)} 个候选网页 · {crawl_sum.get('fetched_pages', 0)} 页取得正文 · "
                f"{crawl_sum.get('unique_domains', 0)} 个主机名 · {len(references)} 引用"
            )
        else:
            meta_chips.append(
                f"{crawl_sum.get('discovered_pages', 0)} Discovered · {crawl_sum.get('fetched_pages', 0)} Fetched · "
                f"{crawl_sum.get('unique_domains', 0)} Hosts · {len(references)} Cited"
            )
    else:
        meta_chips.append(f"{len(references)} 条引用来源" if is_zh_pdf else f"{len(references)} Cited Sources")
    if isinstance(audit_sum, dict) and audit_sum.get('total_claims'):
        sup = audit_sum.get('supported_claims', 0)
        tot = audit_sum.get('total_claims', 0)
        meta_chips.append(f"核验通过 {sup}/{tot}" if is_zh_pdf else f"Verified {sup}/{tot} Claims")
    eyebrow = 'ADRS  //  TECHNICAL APPENDIX' if payload['part'] == 'appendix' else 'ADRS  //  EXECUTIVE RESEARCH EDITION'
    masthead_cells = [
        [Paragraph(escape(eyebrow), styles['masthead_eyebrow'])],
        [Paragraph(inline(doc_title), styles['masthead_title'])],
        [Paragraph(escape('   |   '.join(meta_chips)), styles['masthead_meta'])],
    ]
    masthead = Table(masthead_cells, colWidths=[content_w])
    masthead.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#0f0e15')),
        ('LINEABOVE', (0, 0), (-1, 0), 3.0, colors.HexColor('#e5484d')),
        ('LINEBELOW', (0, -1), (-1, -1), 1.2, colors.HexColor('#0e7c6b')),
        ('LEFTPADDING', (0, 0), (-1, -1), 18),
        ('RIGHTPADDING', (0, 0), (-1, -1), 18),
        ('TOPPADDING', (0, 0), (0, 0), 14),
        ('TOPPADDING', (0, 1), (-1, -1), 2),
        ('BOTTOMPADDING', (0, -1), (-1, -1), 14),
    ]))
    flow.extend([masthead, Spacer(1, 14)])

    root_elements = list(ET.fromstring('<root>'+body+'</root>'))
    skipped_first_h1 = False
    idx_el = 0
    while idx_el < len(root_elements):
        element = root_elements[idx_el]
        if element.tag == 'h1' and not skipped_first_h1:
            skipped_first_h1 = True
            h1_plain = re.sub(r'<[^>]+>', '', inner(element)).strip()
            if h1_plain == doc_title.strip() or len(flow) <= 2:
                idx_el += 1
                continue
        if element.tag == 'pre':
            flow.append(Preformatted(element.text or '', styles['pre']))
        elif element.tag == 'blockquote':
            q_html = inner(element)
            is_key = bool(re.search(r'key\s+finding|takeaway|核心发现|关键结论', q_html, re.I))
            accent_hex = '#e5484d' if is_key else '#0e7c6b'
            bg_hex = '#fdf5f5' if is_key else '#f2f7f6'
            callout = Table([[Paragraph(q_html, styles['blockquote'])]], colWidths=[content_w])
            callout.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(bg_hex)),
                ('LINEBEFORE', (0, 0), (0, -1), 3.5, colors.HexColor(accent_hex)),
                ('LEFTPADDING', (0, 0), (-1, -1), 12),
                ('RIGHTPADDING', (0, 0), (-1, -1), 12),
                ('TOPPADDING', (0, 0), (-1, -1), 8),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
            ]))
            flow.append(KeepTogether([Spacer(1, 3), callout, Spacer(1, 7)]))
        elif element.tag == 'img':
            fig_items = []
            # Pull immediately preceding h3 chart title into the KeepTogether frame
            if flow and isinstance(flow[-1], Paragraph) and flow[-1].style.name == 'subsection':
                prev_h = flow.pop()
                prev_h.keepWithNext = False
                fig_items.append(prev_h)
            img_w = min(content_w, float(element.attrib['width']))
            orig_w = float(element.attrib['width']) or img_w
            img_h = float(element.attrib['height']) * (img_w / orig_w)
            fig_items.append(Image(io.BytesIO(images[element.attrib['src']]), width=img_w, height=img_h))
            # Pull immediate caption paragraph into KeepTogether frame
            if idx_el + 1 < len(root_elements) and root_elements[idx_el + 1].tag == 'p':
                cap_el = root_elements[idx_el + 1]
                cap_txt = inner(cap_el)
                if len(cap_txt) <= 450:
                    fig_items.append(Paragraph(cap_txt, styles['caption']))
                    idx_el += 1
            flow.append(KeepTogether(fig_items))
        elif element.tag in styles:
            anchor='<a name="'+escape(element.attrib['id'],quote=True)+'"/>' if element.get('id') else ''
            prefix='• ' if element.tag=='li_bullet' else ''
            paragraph=Paragraph(anchor+prefix+inner(element),styles[element.tag])
            # Keep a wrapped URL with its numbered reference when it fits
            # on a fresh page. Longer entries can still split normally.
            if element.get('id', '').startswith('source-'):
                flow.append(KeepTogether([paragraph]))
            else:
                flow.append(paragraph)
        elif element.tag=='pagebreak':
            flow.append(PageBreak())
        elif element.tag=='table':
            rows=[[Paragraph(inner(cell),styles['th'] if r_idx==0 else styles['td']) for cell in row]
                  for r_idx,row in enumerate(element)]
            col_widths=_proportional_col_widths(rows, content_w)
            table=LongTable(rows,colWidths=col_widths,repeatRows=1)
            table_cmds=[
                ('VALIGN',(0,0),(-1,-1),'TOP'),
                ('TOPPADDING',(0,0),(-1,-1),6),
                ('BOTTOMPADDING',(0,0),(-1,-1),6),
                ('LEFTPADDING',(0,0),(-1,-1),6),
                ('RIGHTPADDING',(0,0),(-1,-1),6),
                ('LINEABOVE',(0,0),(-1,0),1.1,colors.HexColor('#0f2c38')),
                ('LINEBELOW',(0,0),(-1,0),0.8,colors.HexColor('#0e7c6b')),
                ('LINEBELOW',(0,-1),(-1,-1),1.0,colors.HexColor('#0f2c38')),
                ('LINEBELOW',(0,1),(-1,-2),0.35,colors.HexColor('#d5e0e4')),
                ('BACKGROUND',(0,0),(-1,0),colors.HexColor('#eef4f2')),
            ]
            for r_idx in range(2, len(rows), 2):
                table_cmds.append(('BACKGROUND',(0,r_idx),(-1,r_idx),colors.HexColor('#f8fbfa')))
            table.setStyle(TableStyle(table_cmds))
            headings=[]
            while flow and isinstance(flow[-1],Paragraph) and flow[-1].style.name in {'title','section','subsection'}:
                heading=flow.pop();heading.keepWithNext=False;headings.insert(0,heading)
            if headings:
                table.wrap(content_w,A4[1]-98)
                needed=sum(table._rowHeights[:2])+sum(
                    heading.wrap(content_w-12,A4[1])[1]+heading.getSpaceBefore()+heading.getSpaceAfter()
                    for heading in headings)+12
                flow.extend([CondPageBreak(needed),*headings])
            flow.append(table)
        idx_el += 1

    header_title = doc_title[:56] + ('…' if len(doc_title) > 56 else '')

    class NumberedCanvas(pdf_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states = []
            self._page_bookmarks = []

        def bookmarkPage(self, key, *args, **kwargs):
            # The first pass lays out the text without advancing the PDF
            # document. Bind these same destinations again when their page
            # is actually emitted, retaining the original coordinates.
            self._page_bookmarks.append((key, args, kwargs))
            return super().bookmarkPage(key, *args, **kwargs)

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._page_bookmarks = []
            self._startPage()

        def save(self):
            total_pages = len(self._saved_page_states)
            if total_pages > 160:
                raise ValueError('pdf_page_limit')
            for state in self._saved_page_states:
                self.__dict__.update(state)
                for key, args, kwargs in self._page_bookmarks:
                    super().bookmarkPage(key, *args, **kwargs)
                self._draw_chrome(total_pages)
                super().showPage()
            super().save()

        def _draw_chrome(self, total_pages: int):
            page_num = self._pageNumber
            self.saveState()
            # Running header on pages 2+
            if page_num > 1:
                self.setStrokeColor(colors.HexColor('#d3dde1'))
                self.setLineWidth(0.5)
                self.line(42, A4[1] - 34, A4[0] - 42, A4[1] - 34)
                self.setFont(body_font, 7.8)
                self.setFillColor(colors.HexColor('#586b75'))
                self.drawString(42, A4[1] - 29, header_title)
                self.setFont('Helvetica-Bold', 7.5)
                self.setFillColor(colors.HexColor('#0e6b60'))
                self.drawRightString(A4[0] - 42, A4[1] - 29, 'ADRS RESEARCH')
            # Running footer with Page X / Y
            self.setStrokeColor(colors.HexColor('#d3dde1'))
            self.setLineWidth(0.5)
            self.line(42, 34, A4[0] - 42, 34)
            self.setFont('Helvetica', 8)
            self.setFillColor(colors.HexColor('#586b75'))
            self.drawString(42, 22, f'ADRS · {date_str}')
            self.drawRightString(A4[0] - 42, 22, f'Page {page_num} / {total_pages}')
            self.restoreState()

    output=io.BytesIO()
    document=SimpleDocTemplate(output,pagesize=A4,leftMargin=42,rightMargin=42,topMargin=48,bottomMargin=46,
        title=doc_title+(' · 技术附录' if payload['part']=='appendix' else ''),author='ADRS')
    document.build(flow,canvasmaker=NumberedCanvas)
    output=output.getvalue()
    return {'pdf':base64.b64encode(output).decode('ascii')}


if __name__=='__main__':
    raw=sys.stdin.buffer.read(24_000_001)
    if len(raw)>24_000_000:raise ValueError('pdf_input_limit')
    with redirect_stdout(sys.stderr):result=render(json.loads(raw.decode('utf8')))
    sys.stdout.write(json.dumps(result,separators=(',',':')))
