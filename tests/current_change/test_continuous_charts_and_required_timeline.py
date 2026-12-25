import pytest

from app.organization_purpose import MODULES
from app.report_pdf import PDF_CHART_POLICY
from app.report_timeline import POLICY
from app.research_delivery import build_delivery_view


def make_view(*, explicit=True, formats=('html',), kind='timeline', policy=POLICY, cited=False, dated=False):
    title = MODULES['evolution'][0]
    report = f"## Opening\n\nIntroduction.\n\n## {title}\n\nDiscussion" + (' [citation:1].' if cited else '.')
    source = {'citation_id':'citation:1','source_url':'https://example.org/paper','locator':{'evidence_id':'paper'}}
    work = {'output_id':'work','title':'Architecture paper','published_on':'2024-03-02','date_precision':'day'}
    proof = {'evidence_id':'paper','quote':'2024-03-02','source_url':source['source_url']}
    publication = {'policy':POLICY,'title':work['title'],'lower':'2024-03-02','upper':'2024-03-02','precision':'day',
                   'title_proof':{**proof,'quote':work['title']},'date_proofs':[proof],'basis':'publisher'}
    return build_delivery_view(task_id='t',execution_id='r',query='What changed?',report=report,citations=[source],
        understanding={'slots':{'modules':['evolution']},'delivery':{
            'template':'custom' if explicit else 'markdown-v1', 'pages':[{'page_id':'history','title':title,
                'module':'evolution','chart_kind':kind}],'formats':list(formats),'pdf_chart_policy':PDF_CHART_POLICY,
            **({'event_timeline_policy':policy} if policy else {})}},
        organization_result={'module_report':{'modules':[{'module_id':'evolution'}]},'scope_result':{'outputs':[work]},
            'publication_metadata':{'work':{'evidence_ids':['paper'],**({'publication_event':publication} if dated else {})}}},
        audit={'needs_review':False})


def test_default_continuous_chapter_receives_the_selected_pdf_descriptor_and_its_actual_heading():
    view = make_view(explicit=False,formats=['html','pdf'],cited=True,dated=True)
    page, = [p for p in view['pages'] if p['module']=='evolution']
    reference, = page['charts']
    chart, = [c for c in view['charts'] if c['chart_id']==reference['chart_id']]
    assert view['delivery_complete'] and chart['events'][0]['event_id']=='work'
    assert page.get('chart_heading_line')==5
    assert 'chart_heading_line' not in view['pages'][0]


@pytest.mark.parametrize('formats',[['html'],['html','pdf']])
@pytest.mark.parametrize('cited,reason',[(False,'requested_timeline_no_cited_works'),
                                          (True,'requested_timeline_event_evidence_unavailable')])
def test_explicit_timeline_gap_keeps_every_requested_format_in_draft(formats,cited,reason):
    view = make_view(formats=formats,cited=cited)
    assert not view['delivery_complete']
    assert view['review_status']=='draft_needs_review'
    assert {'location':'history','reason':reason} in view['visualization_issues']
    page=view['pages'][0]
    assert page['timeline_gap'] in page['gaps'] and not page['charts']


@pytest.mark.parametrize('kind,policy',[('auto',POLICY),('none',POLICY),('timeline',None)])
def test_no_timeline_requirement_is_added_to_optional_or_legacy_html_pages(kind,policy):
    view = make_view(kind=kind,policy=policy)
    assert view['delivery_complete']
    assert 'timeline_gap' not in view['pages'][0]
