import base64
import json
from types import SimpleNamespace

import pytest

from app.report_mechanisms import POLICY
from app.report_pdf import PDF_CHART_POLICY, export_pdf
from app.research_delivery import build_delivery_view
from app.source_figure_extraction import MEDIA_POLICY


def media_page(number, evidence, work, label, digit):
    asset = f'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa{digit}'
    proof = {'evidence_id': evidence, 'quote': label + ' caption', 'start': 0, 'end': len(label) + 8}
    figure = {'label': label, 'figure_id': 'source-figure-' + digit * 32,
              'width': 50, 'height': 30, 'layout': {'caption': proof['quote']},
              'png': 'data:image/png;base64,' + base64.b64encode(evidence.encode()).decode()}
    return {'asset_id': asset, 'page': number, 'presentation': 'original_pdf_figure_groups',
            'source_url': 'https://example.org/' + evidence, 'evidence_ids': [evidence],
            'output_ids': [work], 'titles': [work], 'targets': [
                {'label': label, 'output_ids': [work], 'proofs': [proof]}], 'figures': [figure]}


def delivery(pages, *, first_citation=1, continuous=False, declared_page='primary', surface_review=None, proof=None):
    report = (f'## Mechanism A\n\nMechanism discussion [citation:{first_citation}].'
              '\n\n## Conclusion\n\nConclusion remains here.\n\n## 技术附录\n\nDetails [citation:1] [citation:2].')
    reference = {'label': 'Figure 2', 'proof': proof or {'evidence_id': 'a', 'quote': 'Figure 2 caption'}}
    card = {'output_id': 'work-a', 'title': 'Paper A', 'mechanism_graph': {'policy': POLICY,
            'status': 'source_figure_requested', 'figure_label': 'Figure 2', 'original_reference': reference,
            'requirement_decision': {'required': True, 'reason': 'The paper locates its mechanism in Figure 2.'}}}
    if continuous:
        from app.organization_purpose import MODULES
        report = '## Intro\n\nOpening.\n\n' + report.replace('## Mechanism A', '## ' + MODULES['deep_dive'][0])
    return build_delivery_view(task_id='task', execution_id='run', query='Why?', report=report,
        citations=[{'citation_id': 'citation:'+str(i), 'locator': {'evidence_id': key},
                    'source_url': 'https://example.org/'+key} for i,key in enumerate(['a','b'],1)],
        understanding={'slots': {'modules': ['deep_dive']}, 'delivery': {'template': 'markdown-v1' if continuous else 'custom',
            'formats': ['html','pdf'], 'mechanism_graph_policy': POLICY, 'source_figure_policy': MEDIA_POLICY,
            'pdf_chart_policy': PDF_CHART_POLICY, 'pages': [{'page_id': declared_page,'title': 'Mechanism A',
            'module': 'deep_dive', 'chart_kind': 'flow'}]}},
        source_media={'status':'rendered', 'policy':MEDIA_POLICY, 'pages': pages},
        organization_result={'publication_metadata': {'work-a': {'evidence_ids':['a']}},
                             'technical_reading':{'cards':[card]}, 'module_report':{'modules':[{'module_id':'deep_dive'}],
                                **({'surface_review_policy':'adrs-report-surfaces-v1'} if surface_review else {})}},
        audit={'needs_review': False, 'reader_quality': {'coverage_complete':True}, 'surface_review':surface_review})


def test_only_bound_crop_is_placed_in_its_section_and_main_pdf_input(monkeypatch):
    wrong = media_page(2, 'b', 'work-a', 'Figure 2', '2')
    right = media_page(4, 'a', 'work-a', 'Figure 2', '1')
    view = delivery([wrong, right])
    page = view['pages'][0]
    assert view['delivery_complete'], (view['visualization_issues'],view['pdf_projection_issues'])
    assert not page['gaps']
    ref, = page['source_figures']
    assert (ref['asset_id'],ref['page'],ref['figure_id'],ref['output_id'],ref['citation_ids']) == (
        right['asset_id'],4,right['figures'][0]['figure_id'],'work-a',['citation:1'])
    payloads = []
    def capture(command, raw, **kwargs):
        payloads.append(json.loads(raw))
        return SimpleNamespace(returncode=0,stdout=json.dumps({'pdf':base64.b64encode(b'%PDF-test').decode()}))
    monkeypatch.setattr('app.research_figures.run_renderer',capture)
    export_pdf(view,'main')
    export_pdf(view,'appendix')
    main, appendix = payloads
    figure, = main['main_source_figures']
    assert figure['figure']['png'] == right['figures'][0]['png']
    assert figure['citation_ids'] == ['citation:1']
    assert main['markdown'][:figure['after_offset']].rstrip().endswith('Mechanism discussion [1].')
    assert main['markdown'][figure['after_offset']:].lstrip().startswith('## Conclusion')
    assert appendix['original_pages'] == [wrong,right]


@pytest.mark.parametrize('case',['other_document','other_work_on_page','other_page_citation','unknown','ambiguous'])
def test_other_or_unknown_figure_cannot_fulfil_the_requested_page(case):
    page = media_page(2,'a','work-a','Figure 2','1')
    pages = [page]
    if case == 'other_document':
        pages = [media_page(3,'b','work-a','Figure 2','2')]
    elif case == 'other_work_on_page':
        page['targets'][0]['output_ids'] = ['work-b']
        page['output_ids'].append('work-b')
    elif case == 'unknown':
        page['figures'][0]['label'] = 'Figure 7'
    elif case == 'ambiguous':
        pages.append(media_page(4,'a','work-a','Figure 2','2'))
    view = delivery(pages, first_citation=2 if case=='other_page_citation' else 1)
    assert not view['pages'][0].get('source_figures')
    assert {issue['reason'] for issue in view['visualization_issues']} >= {'explicit_mechanism_page_not_fulfilled'}
    assert view['pages'][0]['gaps'] and not view['delivery_complete']


@pytest.mark.parametrize('available',[True,False])
def test_continuous_reader_locates_the_original_or_its_gap_in_the_real_chapter(available):
    page = media_page(4,'a','work-a','Figure 2' if available else 'Figure 5','1')
    view = delivery([page],continuous=True)
    chapter, = [item for item in view['pages'] if item['module'] == 'deep_dive']
    assert chapter['source_figure_heading_line'] == 5
    if available:
        assert chapter['source_figures'][0]['figure_id'] == page['figures'][0]['figure_id']
    else:
        assert chapter['source_figure_gap']
        assert not view['delivery_complete']


def test_approval_for_a_different_declared_page_cannot_authorize_main_export():
    from app.report_surface_review import surface_binding
    pages = [media_page(4,'a','work-a','Figure 2','1')]
    candidate = delivery(pages)
    approval = {'passed':True,'binding':surface_binding(candidate['charts'], candidate['source_media'],
                                                       candidate['visual_requirements'])}
    assert delivery(pages,surface_review=approval)['delivery_complete']
    moved = delivery(pages,declared_page='new-chapter',surface_review=approval)
    assert moved['review_status'] == 'draft_needs_review'
    with pytest.raises(ValueError,match='pdf_report_not_deliverable'):
        export_pdf(moved,'main')


def test_same_number_in_one_document_uses_the_requested_literal_caption_coordinates():
    first = media_page(2,'a','work-a','Figure 2','1')
    second = media_page(6,'a','work-a','Figure 2','2')
    second['asset_id'] = first['asset_id']
    proof = {'evidence_id':'a','start':400,'end':420,'quote':'Figure 2: second run'}
    second['targets'][0]['proofs'] = [proof]
    view = delivery([first,second],proof=proof)
    assert view['delivery_complete']
    assert view['pages'][0]['source_figures'][0]['page'] == 6
    unavailable = delivery([first],proof=proof)
    assert not unavailable['delivery_complete']
