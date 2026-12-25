from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import HTTPException

from app.api import research
from app.research_delivery import build_delivery_view
from app.report_surface_review import POLICY, surface_binding


TASK=UUID('cc3b82a9-c02c-4a4f-aa54-e537c92a6e40')
BODY='# Research report\n\nSource classification results.'


def stored_report(monkeypatch,label,policy=POLICY):
    result={'module_report':{'surface_review_policy':policy} if policy else {},
            'statistics':{'series':{'classification_publications':[{'x':label,'y':2}]}}}
    facts={'needs_review':False}
    before=build_delivery_view(task_id=str(TASK),execution_id=None,query='Examine the sample',
        report=BODY,citations=[],understanding={},organization_result=result,audit=facts)
    review={'passed':True,'binding':surface_binding(before['charts'],None)}
    row={'id':TASK,'created_at':datetime(2026,1,1),'completed_at':datetime(2026,1,1),
         'status':'completed','final_report':BODY,'user_query':'Examine the sample','citations':[],
         'agent_trace':[],'execution_id':None,
         'review_status':{'organization_result':result,'final_report_audit':{**facts,'surface_review':review}}}

    @asynccontextmanager
    async def transaction():
        yield

    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(transaction=transaction,fetchrow=AsyncMock(return_value=row),fetch=AsyncMock(return_value=[]))

    monkeypatch.setattr(research,'get_db_pool',AsyncMock(return_value=SimpleNamespace(acquire=acquire)))
    monkeypatch.setattr('app.research_jobs.reconcile',AsyncMock())
    monkeypatch.setattr('app.source_media.owned_delivery_snapshot',AsyncMock(return_value={}))
    monkeypatch.setattr('app.report_pdf.export_pdf',lambda view,part:b'rendered-approved-report')


async def test_surface_redaction_retains_a_readable_draft_and_blocks_the_final_pdf(monkeypatch):
    stored_report(monkeypatch,'Example configuration: api_key="demo-only-example"')
    response=await research.get_research_result(str(TASK))
    assert response['report']==BODY
    chart=response['delivery_view']['charts'][0]
    assert 'demo-only-example' not in chart['points'][0]['label']
    assert response['delivery_view']['delivery_complete'] is False
    assert response['disclosure']['requires_reaudit'] is True
    assert response['report_audit']['needs_review'] is True
    assert response['export_view']['delivery_view']['review_status']=='draft_needs_review'
    assert response['export_view']['delivery_view']['audit']['surface_review']['passed'] is False
    with pytest.raises(HTTPException) as conflict:
        await research.download_report_pdf(TASK)
    assert conflict.value.status_code==409


@pytest.mark.parametrize(('label','policy'),[('Distributed systems',POLICY),('api_key="demo-only-example"',None)])
async def test_unchanged_reviewed_surfaces_and_existing_legacy_reports_remain_deliverable(monkeypatch,label,policy):
    stored_report(monkeypatch,label,policy)
    response=await research.get_research_result(str(TASK))
    assert response['delivery_view']['delivery_complete'] is True
    assert response['disclosure']['requires_reaudit'] is False
    pdf=await research.download_report_pdf(TASK)
    assert pdf.body==b'rendered-approved-report'


def test_draft_omits_rendered_assets_from_the_changed_chart_and_keeps_the_other_chart():
    from app.disclosure import research_result_projection
    changed={'source_chart_id':'redacted-chart','svg':'old-rendered-chart'}
    unchanged={'source_chart_id':'other-chart','svg':'usable-rendered-chart'}
    charts=[{'chart_id':'redacted-chart','title':'api_key="demo-only-example"','rendered_assets':[changed]},
            {'chart_id':'other-chart','title':'Field study','rendered_assets':[unchanged]}]
    safe=research_result_projection({'report':BODY,'report_audit':{'surface_review':{'passed':True}},
        'organization_result':{'module_report':{'surface_review_policy':POLICY},
            'chart_rendering':{'assets':[changed,unchanged]}},'delivery_view':{'charts':charts}})
    projected=safe['delivery_view']['charts']
    assert not projected[0].get('rendered_assets')
    assert projected[1]['rendered_assets']==[unchanged]
    assert safe['organization_result']['chart_rendering']['assets']==[unchanged]
