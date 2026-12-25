"""Current request intent must survive profile loading, preview and dispatch."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import BackgroundTasks, HTTPException
import pytest

from app.api import research
from app.research_learning import apply_preference_to_research_request
from app.security.auth import Principal


PROFILE = {'version':4, 'preferences':{'preferred_depth':'short', 'preferred_report_format':'pdf'}}


def draft(query, explicit=(), **overrides):
    body = {'query':query, 'output_length':'medium', 'delivery':{'formats':['markdown'], 'output_kind':'auto'},
            'delivery_explicit_fields':list(explicit), **overrides}
    return research.ResearchRequest.model_validate(body)


@pytest.mark.parametrize('query,expected', [
    ('调研海上风电，给我 PPTX', ('pptx',)),
    ('调研海上风电，请导出 HTML、MD、TeX 源码、TeX 编译好的 PDF 和 PPTX', ('html','markdown','tex','tex_pdf','pptx')),
    ('调研海上风电，输出成 TeX 和普通 PDF', ('tex','pdf')),
    ('调研海上风电，不要PDF，给我演示文稿', ('pptx',)),
    ('调研海上风电，请导出 PDF，改为 HTML', ('html',)),
    ('调研海上风电，不要 PDF', ('markdown',)),
    ('调研海上风电，给我 HTML 和 PDF，不要 HTML', ('pdf',)),
    ('Research wind energy. Export as Markdown and PPTX.', ('markdown','pptx')),
])
def test_explicit_format_request_overrides_prefilled_controls(query, expected):
    result, _ = apply_preference_to_research_request(draft(query), PROFILE)
    assert result.delivery.formats == expected


@pytest.mark.parametrize('query', [
    '研究 PPTX 和 HTML 导出工具的市场规模',
    '分析支持导出 PPTX 的软件与 PDF 阅读器的差异',
    '调研如何生成 PPTX 与 Markdown',
    '分析“给我PPTX”这句话和 https://example.org/report.pdf',
])
def test_format_as_a_subject_or_quotation_keeps_adopted_defaults(query):
    result, applied = apply_preference_to_research_request(draft(query), PROFILE)
    assert (result.delivery.formats, result.output_length) == (('markdown','pdf'), 'short')
    assert {'delivery.formats','output_length'} <= set(applied)


def test_manual_and_template_choices_lock_only_the_fields_the_user_selected():
    query = '风电是什么？写一份长篇报告，给我 PPTX'
    result, _ = apply_preference_to_research_request(draft(query, ['formats']), PROFILE)
    assert (result.delivery.formats, result.output_length, result.delivery.output_kind) == (('markdown',),'long','report')
    chosen = draft(query, ['output_length'], delivery={'formats':['html'],
        'copied_from_template':{'template_id':str(uuid4()),'version':2}, 'output_kind':'summary'})
    result, _ = apply_preference_to_research_request(chosen, PROFILE)
    assert (result.delivery.formats, result.output_length, result.delivery.output_kind) == (('html',),'medium','summary')
    legacy = research.ResearchRequest(query=query, delivery={'formats':['json']})
    result, _ = apply_preference_to_research_request(legacy, None)
    assert (result.delivery.formats, result.output_length) == (('json',),'long')


@pytest.fixture
def service(monkeypatch):
    """Profile and queue adapters stand in for external storage and dispatch only."""
    class Connection:
        @asynccontextmanager
        async def acquire(self):
            yield self
        transaction = acquire

        async def fetchrow(self, _insert, session_id, *args):
            return {'id':session_id}

    profile = AsyncMock(return_value=PROFILE)
    job = AsyncMock()
    registry = SimpleNamespace(resolve_for_session=AsyncMock(return_value=SimpleNamespace(
        as_dict=lambda:{'resolved_skills':[]})))
    monkeypatch.setattr(research, 'load_user_preference', profile)
    monkeypatch.setattr(research, 'get_db_pool', AsyncMock(return_value=Connection()))
    monkeypatch.setattr(research, 'get_skill_registry', lambda _:registry)
    monkeypatch.setattr(research, 'bind_owner_model', AsyncMock())
    monkeypatch.setattr('app.llm_client.get_llm_client_config', lambda:{'provider':'ollama'})
    monkeypatch.setattr('app.research_jobs.enqueue', job)
    return SimpleNamespace(principal=Principal(str(uuid4()), 'writer', 'session'), job=job, profile=profile)


async def test_long_form_intent_selects_matching_budget_writing_plan_and_queued_delivery(service):
    request = draft('储能是什么？写一份长篇报告，给我 PPTX')
    snapshot = await research.preview_query_understanding(request, service.principal)
    assert snapshot['delivery']['formats'] == ['pptx']
    assert snapshot['delivery_resolution']['output_length'] == 'long'
    assert snapshot['delivery_resolution']['sources']['formats'] == 'query'
    assert snapshot['writing_plan']['output_kind'] == 'report'
    assert snapshot['writing_plan']['additional_model_calls'] is None
    budget = await research.recommend_research_budget(request, service.principal)
    assert budget['defaults'] == snapshot['budget_advice']['selected']
    confirmed = request.model_copy(update={'query_preview_id':snapshot['interpretation_id']})
    response = await research.create_research(confirmed, BackgroundTasks(), service.principal)
    queued = service.job.await_args.kwargs
    assert response.output_length == queued['output_length'] == 'long'
    assert queued['query_understanding']['delivery']['formats'] == ['pptx']
    assert queued['query_understanding']['delivery_resolution'] == snapshot['delivery_resolution']


async def test_inconsistent_delivery_prompt_keeps_selection_and_surfaces_a_single_choice_per_field(service):
    request = draft('分析储能市场，给我 PDF 或 PPTX，长篇报告还是短篇报告')
    snapshot = await research.preview_query_understanding(request, service.principal)
    assert snapshot['ready']
    assert snapshot['delivery']['formats'] == ['markdown','pdf']
    assert set(snapshot['delivery_resolution']['conflicts']) == {'formats','output_length'}


async def test_unavailable_preferences_do_not_prevent_an_explicit_local_choice(service):
    service.profile.side_effect = TimeoutError()
    request = draft('分析风电的市场规模，生成长篇报告，导出为 TeX 编译 PDF')
    try:
        snapshot = await research.preview_query_understanding(request, service.principal)
    except HTTPException as error:
        pytest.fail(f'Optional defaults blocked research with HTTP {error.status_code}')
    assert snapshot['delivery']['formats'] == ['tex_pdf']
    assert snapshot['delivery_resolution']['preferences_unavailable']
    assert snapshot['delivery_resolution']['output_length'] == 'long'


async def test_resolution_change_between_preview_and_dispatch_requires_review(service):
    request = draft('调研最新储能技术的产品路线')
    snapshot = await research.preview_query_understanding(request, service.principal)
    service.profile.return_value = {'version':5, 'preferences':{'preferred_report_format':'html'}}
    confirmed = request.model_copy(update={'query_preview_id':snapshot['interpretation_id']})
    with pytest.raises(HTTPException) as raised:
        await research.create_research(confirmed, BackgroundTasks(), service.principal)
    assert raised.value.status_code == 409
    assert raised.value.detail['category'] == 'query_preview_changed'
    assert raised.value.detail['understanding']['delivery']['formats'] == ['markdown','html']
    service.job.assert_not_awaited()


def test_custom_chapters_do_not_lock_prefilled_formats_or_ignore_supplemental_corrections():
    request = draft('调研新能源，给我 PPTX', ['template'],
        delivery={'template':'custom', 'pages':[{'page_id':'tech','title':'技术路线'}]},
        query_options={'additional_constraints':'改成 TeX 编译好的 PDF 和 HTML'})
    result, _ = apply_preference_to_research_request(request, PROFILE)
    assert result.delivery.formats == ('tex_pdf', 'html')
    assert result.delivery.pages == request.delivery.pages


def test_latest_exclusion_resolves_an_alternative_without_reintroducing_a_saved_format():
    request = draft('调研风电，输出 PDF 或 PPTX', query_options={'additional_constraints':'不要 PDF'})
    result, _ = apply_preference_to_research_request(request, PROFILE)
    assert result.delivery.formats == ('pptx',)


def test_inherited_visual_template_preserves_report_kind_unless_explicitly_overridden():
    profile = {'preferred_template':'visual-brief-v1'}
    result, _ = apply_preference_to_research_request(draft('储能技术是什么'), profile)
    assert (result.delivery.template, result.delivery.output_kind) == ('visual-brief-v1', 'report')
    updated, _ = apply_preference_to_research_request(draft('储能技术是什么，请写短篇报告'), profile)
    assert (updated.delivery.output_kind, updated.output_length) == ('summary', 'short')


async def test_long_factual_report_keeps_standard_research_unless_brief_was_requested(service):
    request = draft('风电是什么？写一份长篇报告')
    snapshot = await research.preview_query_understanding(request, service.principal)
    budget = await research.recommend_research_budget(request, service.principal)
    assert snapshot['writing_plan']['depth'] == budget['basis']['depth'] == 'standard'
    explicit = draft(request.query, query_options={'depth':'brief'})
    snapshot = await research.preview_query_understanding(explicit, service.principal)
    assert snapshot['writing_plan']['depth'] == 'brief'


async def test_malformed_preference_and_unavailable_automatic_drawing_do_not_block_a_report(service):
    service.profile.return_value = {'version':5, 'preferences':{
        'preferred_template':'retired', 'preferred_report_format':['invalid'],
        'preferred_drawing_mode':'auto_skill', 'preferred_channels':['missing'], 'preferred_depth':'long'}}
    request = draft('研究新能源发电，给我一份 HTML')
    snapshot = await research.preview_query_understanding(request, service.principal)
    assert snapshot['ready']
    assert snapshot['delivery']['drawing_mode'] == 'builtin'
    assert snapshot['delivery']['formats'] == ['html']
    assert snapshot['delivery_resolution']['output_length'] == 'long'
    assert set(snapshot['applied_user_preferences']) == {'output_length'}
    explicit = draft(request.query, ['drawing_mode'], delivery={'drawing_mode':'auto_skill'})
    blocked = await research.preview_query_understanding(explicit, service.principal)
    assert not blocked['ready']


@pytest.mark.parametrize('query,expected,length', [
    ('请分析中国风电市场并输出 HTML、MD、TeX 编译后的 PDF 和 PPTX', ('html','markdown','tex_pdf','pptx'), 'short'),
    ('调研储能行业，请以 HTML 格式输出报告', ('html',), 'short'),
    ('调研风电，导出成 .tex 和 .pdf', ('tex','pdf'), 'short'),
    ('调研风电，给我长篇报告和 PPTX', ('pptx',), 'long'),
    ('调研风电，给我 PPTX 和一份长篇报告', ('pptx',), 'long'),
    ('调研储能，生成 HTML 和 PPTX 格式的长篇报告', ('html','pptx'), 'long'),
    ('Review battery storage. Could you export as Markdown and PowerPoint?', ('markdown','pptx'), 'short'),
])
def test_compound_delivery_requests_survive_natural_word_order_and_file_extensions(query, expected, length):
    result, _ = apply_preference_to_research_request(draft(query), PROFILE)
    assert (result.delivery.formats, result.output_length) == (expected, length)
