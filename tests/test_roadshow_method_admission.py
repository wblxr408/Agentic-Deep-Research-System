"""Selected research methods must be usable before creating paid work."""
from types import SimpleNamespace
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['raptor', 'self_rag', 'search_r1'])
async def test_unconfigured_selected_method_is_rejected_before_task_creation(monkeypatch, method):
    from fastapi import BackgroundTasks, HTTPException
    from app.api import research
    from app import llm_client, config
    events = []
    async def bind(owner): events.append('owner-bound')
    async def resolve(**kwargs): return SimpleNamespace(as_dict=lambda: {})
    async def storage():
        events.append('storage')
        raise RuntimeError('would_create_unusable_task')
    monkeypatch.setattr(research, 'bind_owner_model', bind)
    monkeypatch.setattr(research, 'get_skill_registry', lambda owner: SimpleNamespace(resolve_for_session=resolve))
    monkeypatch.setattr(research, 'get_db_pool', storage)
    monkeypatch.setattr(config, 'get_settings', lambda: SimpleNamespace(rag=SimpleNamespace(embed_revision=None)))
    monkeypatch.setattr(llm_client, 'get_llm_client_config', lambda: {
        'provider': 'openai', 'model': 'ordinary-chat', 'api_base': 'https://models.example/v1',
        'api_key': 'test-key', 'routing': {}})
    request = research.ResearchRequest(query='Compare public experiments', query_options={method: {}})
    error = None
    try:
        await research.create_research(request, BackgroundTasks(), SimpleNamespace(id='owner'))
    except Exception as exc:
        error = exc
    assert isinstance(error, HTTPException), f'Unusable research reached task admission: {type(error).__name__}'
    assert error.status_code == 409
    assert error.detail['category'] == 'research_method_configuration_required'
    assert error.detail['method'] == method
    assert events == ['owner-bound']


@pytest.mark.asyncio
async def test_native_admission_cannot_be_rebound_to_another_endpoint_when_dispatch_is_queued(monkeypatch):
    from datetime import datetime, UTC
    from app import llm_client, model_routing, research_jobs
    from app.llm_budget import TokenBudgetExceeded
    config = {'provider': 'openai', 'model': 'ordinary', 'api_base': 'https://approved.example/v1',
        'api_key': 'test-key', 'routing': {}}
    monkeypatch.setattr(llm_client, 'get_llm_client_config', lambda: config)
    snapshot = model_routing.freeze_model_routing(private=False, deep=False)
    writes = []
    class Connection:
        async def fetchrow(self, *args):
            return {'status': 'running', 'execution_id': 'execution', 'created_at': datetime.now(UTC)}
        async def execute(self, *args): writes.append(args)
    config['api_base'] = 'https://changed.example/v1'
    error = None
    try:
        await research_jobs.enqueue(Connection(), session_id='task', owner_id='owner', execution_id='execution',
            frozen_model_routing=snapshot, query_understanding={})
    except TokenBudgetExceeded as exc:
        error = exc.reason
    assert error == 'model_routing_configuration_changed'
    assert writes == []
