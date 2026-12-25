"""Bounded native PDF structure and explicitly requested local OCR."""
from __future__ import annotations

from collections import defaultdict
import csv
import io
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from app.document_structure import DocumentBuilder, MAX_CELLS, MAX_FIGURES, MAX_TABLES


def _ocr_page(page, builder, options, deadline):
    if not options.get('allow_ocr'):
        return {'status':'not_requested','words':[]}
    if not options.get('ocr_enabled'):
        return {'status':'disabled_by_server','words':[]}
    remaining=deadline-time.monotonic()
    if remaining<1:return {'status':'deadline_exhausted','words':[]}
    language=options.get('ocr_language','eng')
    if not re.fullmatch(r'[a-z]{3}(?:_[a-z]{3,4})?(?:\+[a-z]{3}(?:_[a-z]{3,4})?){0,3}',language):
        return {'status':'invalid_language_configuration','words':[]}
    if page.width<=0 or page.height<=0:return {'status':'invalid_page_geometry','words':[]}
    resolution=min(160,max(36,int(72*math.sqrt(5_000_000/(page.width*page.height)))))
    width,height=int(page.width*resolution/72),int(page.height*resolution/72)
    if width*height>5_000_000:return {'status':'pixel_limit','words':[]}
    try:
        with tempfile.TemporaryDirectory(prefix='adrs-local-ocr-') as directory:
            image=Path(directory)/'page.png';output=Path(directory)/'recognized'
            page.to_image(resolution=resolution).save(str(image),format='PNG')
            from PIL import Image
            with Image.open(image) as rendered:pixel_width,pixel_height=rendered.size
            if pixel_width*pixel_height>5_000_000:return {'status':'pixel_limit','words':[]}
            remaining=min(10,deadline-time.monotonic())
            if remaining<=0:return {'status':'deadline_exhausted','words':[]}
            env = None
            iso_kwargs = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
            try:
                from app.security.sandbox import build_sanitized_env, popen_isolation_kwargs
                env = build_sanitized_env('parser')
                iso_kwargs = popen_isolation_kwargs()
            except ImportError:
                pass
            completed=subprocess.run([options.get('ocr_binary') or 'tesseract',str(image),str(output),'-l',language,'tsv'],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                timeout=remaining,check=False,env=env,**iso_kwargs)
            if completed.returncode!=0:return {'status':'engine_or_language_unavailable','words':[]}
            with output.with_suffix('.tsv').open('rb') as stream:raw=stream.read(2*1024*1024+1)
            if len(raw)>2*1024*1024:return {'status':'output_limit','words':[]}
            words=[]
            word_limit=min(2000,max(1,int(options.get('max_words',2000))))
            for row in csv.DictReader(io.StringIO(raw.decode('utf-8',errors='replace')),delimiter='\t'):
                if row.get('level')!='5' or not row.get('text','').strip():continue
                if len(words)>=word_limit:break
                try:
                    left,top,w,h=(float(row[key]) for key in ('left','top','width','height'))
                    confidence=float(row['conf'])
                    if not all(math.isfinite(value) for value in (left,top,w,h,confidence)):continue
                    words.append({'text':row['text'],'bbox':[page.bbox[0]+left*page.width/pixel_width,
                        page.bbox[1]+top*page.height/pixel_height,page.bbox[0]+(left+w)*page.width/pixel_width,
                        page.bbox[1]+(top+h)*page.height/pixel_height],
                        'coordinate_accuracy':'rendered_OCR_to_page_estimate',
                        'line_key':(row['block_num'],row['par_num'],row['line_num']),
                        'recognition_confidence':confidence})
                except (ValueError,KeyError):continue
            return {'status':'recognized_requires_review' if words else 'no_words_recognized','words':words,
                'engine':'tesseract','language':language,'resolution':resolution,'truncated':len(words)>=word_limit,
                'confidence_semantics':'OCR_word_recognition_score_not_fact_or_layout_verification'}
    except FileNotFoundError:return {'status':'engine_unavailable','words':[]}
    except subprocess.TimeoutExpired:return {'status':'timeout','words':[]}
    except (OSError,ValueError,RuntimeError):return {'status':'render_or_engine_error','words':[]}


def _fallback_pdf(raw,builder):
    import pypdf
    from pypdf import PdfReader
    reader=PdfReader(io.BytesIO(raw),strict=False)
    if reader.is_encrypted:raise ValueError('encrypted_pdf')
    total=len(reader.pages);builder.engine='pypdf_native_without_layout'
    builder.engine_version=getattr(pypdf,'__version__',None)
    builder.warn('layout_tables_images_unavailable_fallback')
    for index in range(min(total,builder.max_pages)):
        if builder.size>=builder.max_chars:builder.truncated=True;break
        start=builder.size;value=reader.pages[index].extract_text() or ''
        block=builder.add(value,'paragraph',{'page':index+1,'bbox':None},extraction_method='pypdf_native')
        builder.pages.append({'number':index+1,'start':start,'end':builder.size,'has_text':bool(block),
            'ocr':{'status':'unavailable_without_layout_renderer'},'layout':'unavailable'})
    builder.truncated|=total>builder.max_pages
    return builder.finish(total_pages=total,retained_pages=sum(page['has_text'] for page in builder.pages),
        coverage='partial_text' if builder.truncated or any(not page['has_text'] for page in builder.pages) else 'full_text')


_PDF_HEADING_RE = re.compile(
    r'^(?:(?:\d+(?:\.\d+){0,3}|[IVXLCDM]+)[.\s]+\S|[一二三四五六七八九十]+[、.\s]+\S|'
    r'第[一二三四五六七八九十\d]+[章节部分]\s*\S|'
    r'(?:Abstract|Introduction|Background|Related Work|Methodology|Method|Methods|Approach|Architecture|'
    r'Experiments?|Evaluation|Results?|Discussion|Limitations?|Conclusion|Conclusions|References|Appendix|'
    r'摘要|引言|相关工作|研究背景|方法|核心方法|实验|实验结果|讨论|局限性|结论|参考文献|附录)\b)',
    re.I,
)
_PDF_CAPTION_RE = re.compile(r'^\s*(?:fig(?:ure)?\.?|table|tab\.?|图|表)\s*\d+', re.I)


def _word_in_boxes(word, boxes) -> bool:
    if not boxes:
        return False
    cx = (float(word['x0']) + float(word['x1'])) * 0.5
    cy = (float(word['top']) + float(word['bottom'])) * 0.5
    return any(b[0] - 2 <= cx <= b[2] + 2 and b[1] - 2 <= cy <= b[3] + 2 for b in boxes)


def _cluster_page_blocks(words, page_width, page_height):
    """Build column-aware reading-order text blocks with real bounding boxes and heading detection."""
    if not words:
        return []
    sizes = [float(w.get('size') or 0) for w in words if float(w.get('size') or 0) > 0]
    median_size = sorted(sizes)[len(sizes) // 2] if sizes else 10.0

    # Detect clean 2-column academic paper layout using vertical midpoint gutter
    mid = page_width * 0.5
    gutter_left, gutter_right = page_width * 0.45, page_width * 0.55
    body_words = [w for w in words if page_height * 0.12 <= float(w['top']) <= page_height * 0.88]
    crossing = [w for w in body_words if float(w['x0']) < gutter_left and float(w['x1']) > gutter_right]
    left_cnt = sum(1 for w in body_words if float(w['x1']) <= mid + 6)
    right_cnt = sum(1 for w in body_words if float(w['x0']) >= mid - 6)
    two_col = len(body_words) >= 40 and left_cnt >= 15 and right_cnt >= 15 and len(crossing) <= max(4, int(len(body_words) * 0.06))

    def group_lines(subset):
        by_top = defaultdict(list)
        for w in subset:
            by_top[round(float(w['top']) / 3.0) * 3.0].append(w)
        lines = []
        for top in sorted(by_top):
            ws = sorted(by_top[top], key=lambda w: float(w['x0']))
            text = ' '.join(w['text'] for w in ws).strip()
            if not text:
                continue
            box = [
                min(float(w['x0']) for w in ws),
                min(float(w['top']) for w in ws),
                max(float(w['x1']) for w in ws),
                max(float(w['bottom']) for w in ws),
            ]
            line_sizes = [float(w.get('size') or median_size) for w in ws]
            avg_size = sum(line_sizes) / len(line_sizes)
            is_bold = any('bold' in str(w.get('fontname') or '').lower() or 'medi' in str(w.get('fontname') or '').lower() for w in ws)
            lines.append({'text': text, 'bbox': box, 'size': avg_size, 'bold': is_bold})
        return lines

    if two_col:
        # Full-width top/bottom lines stay spanning; body splits left column then right column
        spanning_top = [w for w in words if float(w['top']) < page_height * 0.14]
        spanning_bot = [w for w in words if float(w['top']) > page_height * 0.90]
        core = [w for w in words if page_height * 0.14 <= float(w['top']) <= page_height * 0.90]
        left_col = [w for w in core if (float(w['x0']) + float(w['x1'])) * 0.5 < mid]
        right_col = [w for w in core if (float(w['x0']) + float(w['x1'])) * 0.5 >= mid]
        ordered_streams = [group_lines(spanning_top), group_lines(left_col), group_lines(right_col), group_lines(spanning_bot)]
    else:
        ordered_streams = [group_lines(words)]

    blocks = []
    for stream in ordered_streams:
        cur_lines = []
        cur_box = None
        cur_kind = 'paragraph'
        cur_level = None

        def flush():
            nonlocal cur_lines, cur_box, cur_kind, cur_level
            if cur_lines and cur_box is not None:
                blocks.append({'text': '\n'.join(cur_lines), 'bbox': cur_box, 'kind': cur_kind, 'heading_level': cur_level})
            cur_lines, cur_box, cur_kind, cur_level = [], None, 'paragraph', None

        for line in stream:
            text = line['text']
            box = line['bbox']
            is_caption = bool(_PDF_CAPTION_RE.match(text))
            size_ratio = line['size'] / max(1.0, median_size)
            is_heading = (
                not is_caption
                and len(text) <= 140
                and ((size_ratio >= 1.16) or (line['bold'] and size_ratio >= 1.02 and bool(_PDF_HEADING_RE.match(text)))
                     or (bool(_PDF_HEADING_RE.match(text)) and len(text) <= 72 and not text.endswith(('.', '。', ','))))
            )
            if is_heading:
                flush()
                level = 1 if size_ratio >= 1.35 else (2 if size_ratio >= 1.15 else 3)
                blocks.append({'text': text, 'bbox': box, 'kind': 'heading', 'heading_level': level})
                continue
            if is_caption:
                flush()
                cur_lines = [text]
                cur_box = list(box)
                cur_kind = 'caption_candidate'
                continue
            if cur_box is not None:
                vgap = box[1] - cur_box[3]
                line_h = max(8.0, cur_box[3] - cur_box[1]) if len(cur_lines) == 1 else max(8.0, line['size'] * 1.35)
                if vgap > line_h * 1.45 or vgap < -4.0 or (cur_kind == 'caption_candidate' and vgap > line_h * 0.9):
                    flush()
            if cur_box is None:
                cur_lines = [text]
                cur_box = list(box)
                cur_kind = 'paragraph'
            else:
                cur_lines.append(text)
                cur_box = [
                    min(cur_box[0], box[0]),
                    min(cur_box[1], box[1]),
                    max(cur_box[2], box[2]),
                    max(cur_box[3], box[3]),
                ]
        flush()
    return blocks


def parse_pdf(raw, *, max_chars=160000,max_pages=80,options=None):
    if not raw.startswith(b'%PDF-'):raise ValueError('invalid_pdf_signature')
    builder=DocumentBuilder('pdf',max_chars=max_chars,max_pages=max_pages);options=options or {}
    try:import pdfplumber
    except ImportError:return _fallback_pdf(raw,builder)
    from pdfminer.pdfdocument import PDFPasswordIncorrect
    deadline=time.monotonic()+min(25,max(1,float(options.get('timeout_seconds',15))))
    ocr_pages=0;ocr_words=0;structure_truncated=False
    try:opened=pdfplumber.open(io.BytesIO(raw))
    except PDFPasswordIncorrect:raise ValueError('encrypted_pdf') from None
    with opened as document:
        import pypdf
        from pypdf import PdfReader
        text_document=None
        total=len(document.pages);builder.engine='pdfplumber_layout_and_structure'
        builder.engine_version=f"pypdf:{getattr(pypdf,'__version__','unknown')};pdfplumber:{getattr(pdfplumber,'__version__','unknown')}"
        for index,page in enumerate(document.pages[:max_pages]):
            if time.monotonic()>=deadline or builder.size>=max_chars:
                builder.truncated=True;builder.warn('parser_deadline_or_character_limit');break
            start=builder.size;before=len(builder.blocks)
            native=page.extract_words(expand_ligatures=False,extra_attrs=['size','fontname'])
            if len(native)>30000:builder.truncated=True;builder.warn('page_word_limit')
            native_bounded=native[:30000]

            # Detect structured tables FIRST so table cells are not duplicated as garbled prose lines.
            table_status='not_attempted_without_native_text'
            table_boxes=[]
            extracted_tables=[]
            if native_bounded and time.monotonic()<deadline and len(builder.tables)<MAX_TABLES:
                try:
                    found=page.find_tables();table_status='line_grid_candidates_not_semantic_verification'
                    for table in found[:min(8,MAX_TABLES-len(builder.tables))]:
                        values=table.extract();cells=[]
                        for row_index,row in enumerate(table.rows):
                            for column,box in enumerate(row.cells):
                                if len(cells)>=MAX_CELLS:break
                                value=values[row_index][column] if row_index<len(values) and column<len(values[row_index]) else None
                                cells.append({'row':row_index,'column':column,'text':value,
                                    'row_span':None,'column_span':None,'source_locator':{'bbox':list(box) if box else None},
                                    'cell_status':'extracted' if box else 'missing_or_merged_cell_unknown_span'})
                        if cells:
                            table_boxes.append(list(table.bbox))
                            extracted_tables.append((cells, list(table.bbox)))
                    if len(found)>8:
                        builder.warn('page_table_limit');structure_truncated=True
                except (ValueError,TypeError,IndexError):table_status='table_extraction_failed';builder.warn(table_status)

            prose_words=[w for w in native_bounded if not _word_in_boxes(w,table_boxes)]
            clustered=_cluster_page_blocks(prose_words,float(page.width or 612),float(page.height or 792))
            if clustered:
                for item in clustered:
                    extra_meta={'heading_level':item['heading_level']} if item['kind']=='heading' else {}
                    builder.add(item['text'],item['kind'],{'page':index+1,'bbox':item['bbox']},
                        extraction_method='pdfplumber_bbox_layout',reading_order='column_and_coordinate_ordered',**extra_meta)
            else:
                if text_document is None:
                    text_document=PdfReader(io.BytesIO(raw),strict=False)
                native_text=text_document.pages[index].extract_text() or '' if index < len(text_document.pages) else ''
                if native_text:
                    builder.add(native_text,'paragraph',{'page':index+1,'bbox':None},
                        extraction_method='pypdf_native_text_stream',reading_order='PDF_text_stream_not_semantically_verified')

            for cells, tbbox in extracted_tables:
                builder.table(cells,{'page':index+1,'bbox':tbbox},semantics='native_line_grid_candidate_spans_unknown',
                    emit_cell_blocks=False,markdown_block=True)

            ocr={'status':'native_text_available'}
            if not native_bounded:
                if ocr_pages>=int(options.get('max_ocr_pages',8)) or ocr_words>=8000:
                    ocr={'status':'ocr_page_limit'}
                else:
                    ocr=_ocr_page(page,builder,{**options,'max_words':min(2000,8000-ocr_words)},deadline)
                    if options.get('allow_ocr') and options.get('ocr_enabled'):ocr_pages+=1
                    ocr_lines=defaultdict(list)
                    for word in ocr.pop('words',[]):ocr_lines[word['line_key']].append(word);ocr_words+=1
                    for words in ocr_lines.values():
                        box=[min(word['bbox'][0] for word in words),min(word['bbox'][1] for word in words),
                            max(word['bbox'][2] for word in words),max(word['bbox'][3] for word in words)]
                        builder.add(' '.join(word['text'] for word in words),'ocr_text',{'page':index+1,'bbox':box},
                            extraction_method='local_tesseract',recognition_words=words)
                    if ocr.get('truncated'):builder.truncated=True
                builder.warn('ocr_requires_review' if ocr.get('status')=='recognized_requires_review' else 'native_text_missing')
            for image in page.images[:min(20,MAX_FIGURES-len(builder.figures))]:
                builder.figure({'page':index+1,'bbox':[image['x0'],image['top'],image['x1'],image['bottom']]},
                    source_name=image.get('name'),embedded_image_present=True,image_bytes_retained=False,
                    pixel_size=image.get('srcsize'),caption_status='unlinked_requires_review')
            if native_bounded and len(builder.tables)>=MAX_TABLES:structure_truncated=True
            if len(page.images)>20:
                builder.warn('page_figure_limit');structure_truncated=True
            page_blocks=builder.blocks[before:]
            for block in page_blocks:
                text=block['raw_text']
                if block['kind'] not in {'heading','table'} and _PDF_CAPTION_RE.match(text):
                    block['kind']='caption_candidate'
            captions=[block for block in page_blocks if block['kind']=='caption_candidate'][:50]
            for figure in builder.figures[-20:]:
                if figure['source_locator'].get('page')!=index+1:continue
                box=figure['source_locator']['bbox'];candidates=[]
                for block in captions:
                    caption_box=block['source_locator'].get('bbox')
                    if not caption_box:continue
                    distance=min(abs(caption_box[1]-box[3]),abs(box[1]-caption_box[3]))
                    if distance<=120 and min(box[2],caption_box[2])+24>=max(box[0],caption_box[0]):
                        candidates.append((distance,block['block_id']))
                figure['caption_candidate_block_ids']=[identity for _,identity in sorted(candidates)[:3]]
                if candidates:figure['caption_status']='same_page_proximity_candidates_not_confirmed_identity'
            builder.pages.append({'number':index+1,'start':start,'end':builder.size,
                'has_text':len(builder.blocks)>before,'width':page.width,'height':page.height,
                'coordinate_system':'PDF_points_top_left','ocr':ocr,'table_status':table_status})
            page.close()
        builder.truncated|=total>max_pages
        return builder.finish(total_pages=total,retained_pages=sum(page['has_text'] for page in builder.pages),
            structure_truncated=structure_truncated,
            coverage_semantics='retained_native_text_not_complete_tables_images_or_verified_reading_order',
            coverage='partial_text' if builder.truncated or any(not page['has_text'] for page in builder.pages) else 'full_text')
