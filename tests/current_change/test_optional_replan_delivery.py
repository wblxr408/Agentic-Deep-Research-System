"""An interrupted supplementary plan must not repeat paid work or certify its own gaps."""
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from openai import APITimeoutError, InternalServerError, RateLimitError

from app.agents.report import ReportAgent
from app.graph.compiler import compile_research_graph
from app.graph.state import Evidence, create_initial_state
from app.llm_budget import TokenBudgetExceeded


def _after_reflection(monkeypatch, failure):
    state = create_initial_state('比较推理优化方法在不同模型上的实测性能')
    state['session'].update(owner_id=str(uuid4()), execution_id=str(uuid4()), status='running')
    state.update(status='running', runtime_status='running', revision_needed=True,
        analysis='不同模型使用了不同批次大小，现有实测结果需分别解读。',
        analysis_workflow={'status':'completed'},
        verification={'needs_revision':True, 'revision_focus':'统一批次大小后的比较',
                      'conflicts':[{'claim':'不同批次的速度可以直接对比'}]},
        iteration_control={'action':'replan', 'reason':'specific_evidence_gap', 'gap_reasons':['evidence_conflicts']},
        plan_manifest={'plan_version':'active','revision':2,'strategy':'hybrid','adjustments':[]},
        budget_state={'unlimited':True, 'max_total_tokens':None,'max_cost_usd':None,
                      'max_tool_calls':None,'max_wall_clock_seconds':None, 'used_total_tokens':3200},
        collected_evidence=[Evidence(content=f'模型 {n} 在批次 {n+1} 下的实测数据。', collected_by='browser',
            source_url=f'https://example.org/papers/{n}', acquisition={'coverage':'full_text'}).model_dump(mode='json')
            for n in range(4)])
    primary = Mock(side_effect=failure)
    fallback = Mock(side_effect=AssertionError('previous dispatch must not be replayed'))
    def bind(agent, stage):
        agent.provider = 'ollama'
        agent.model = 'local-planner'
        agent._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=primary)))
        agent.routed_fallback = (SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fallback))), 'second')
        return True
    monkeypatch.setattr('app.model_routing.initialize_agent_client', bind)
    monkeypatch.setattr('app.graph.checkpointer.build_checkpointer',lambda settings: MemorySaver())
    graph = compile_research_graph()
    config = {'configurable':{'thread_id':str(uuid4())}}
    graph.update_state(config, state, as_node='reflection')
    return graph, config, state, primary, fallback


@pytest.mark.parametrize('kind', ['timeout','unavailable','throttled','network'])
async def test_existing_text_reaches_formal_report_and_unfinished_audit_still_blocks_delivery(monkeypatch, kind):
    request = httpx.Request('POST','https://provider.example/planning')
    failure = {'timeout':APITimeoutError(request=request),
        'unavailable':InternalServerError('unavailable',response=httpx.Response(503,request=request),body={}),
        'throttled':RateLimitError('busy', response=httpx.Response(429,request=request),
                                   body={'type':'throttling_error','code':'429'}),
        'network':httpx.RemoteProtocolError('response interrupted', request=request)}[kind]
    graph, config, state, primary, fallback = _after_reflection(monkeypatch, failure)
    report_inputs = []
    def write(agent, **inputs):
        report_inputs.append(inputs)
        agent.last_audit = {'audit_incomplete':True,'needs_review':True}
        raise TokenBudgetExceeded('final_audit_budget_exhausted')
    monkeypatch.setattr(ReportAgent, 'generate_stream', write)
    result = await graph.ainvoke(None, config)
    primary.assert_called_once()
    fallback.assert_not_called()
    assert len(report_inputs) == 1
    report = report_inputs[0]
    assert report['analysis'] == state['analysis'] and report['reflection'] == state['verification']
    assert [row.evidence_id for row in report['evidence_list']] == [item['evidence_id'] for item in state['collected_evidence']]
    assert result['status'] == 'paused' and result['review_status']['final_report_audit']['needs_review']
    assert not result.get('final_report') and result['revision_needed']
    assert result['plan_manifest']['plan_version'] == 'active'
    assert result['iteration_control']['action'] == 'report'
    assert result['iteration_control']['gap_reasons'] == ['evidence_conflicts']
    assert result['plan_history'][-1]['adjustments'][-1]['error_type'] == type(failure).__name__
    receipt, = report['retained_requests']
    assert receipt['status'] == 'unknown' and receipt['agent'] == 'replan'
    assert result['budget_state']['used_total_tokens'] == 3200 + receipt['reserved_tokens']


async def test_billing_refusal_during_replan_is_not_a_transient_outage(monkeypatch):
    failure = RateLimitError('billing', response=httpx.Response(429,
        request=httpx.Request('POST','https://provider.example/planning')), body={'code':'insufficient_quota'})
    graph, config, _, primary, fallback = _after_reflection(monkeypatch, failure)
    with pytest.raises(RateLimitError):
        await graph.ainvoke(None,config)
    primary.assert_called_once()
    fallback.assert_not_called()
