"""Exercise a slow model through the actual SDK without contacting a service."""
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI

from app.config import ResilienceSettings
from app.llm_budget import BudgetedClient, ModelTokenBudget
from app.model_routing import BoundModelClient

MODEL = "agnes-3.0-pro"


@pytest.fixture
def simulate(monkeypatch):
    import app.llm_client as clients

    now = [time.monotonic()]
    def advance(seconds):
        now[0] += seconds
    monkeypatch.setattr("app.llm_budget.time", SimpleNamespace(monotonic=lambda: now[0], sleep=advance))

    def run(observed, *, duration=1, first="stop", seconds=None, read=None, model=MODEL):
        settings = ResilienceSettings(_env_file=None, **({} if read is None else {"llm_read_timeout_seconds": read}))
        monkeypatch.setattr(clients, "get_settings", lambda: SimpleNamespace(resilience=settings))

        def serve(req):
            opts = req.extensions["timeout"]
            observed.append(opts.copy())
            if opts["read"] < duration:
                raise httpx.ReadTimeout("still reasoning", request=req)
            if first == "busy" and len(observed) == 1:
                return httpx.Response(503, json={"error": {"message": "busy"}})
            finish = first if len(observed) == 1 else "stop"
            count = json.loads(req.content)["max_tokens"] if finish == "length" else 12100
            return httpx.Response(200, json={
                "model": model, "choices": [{"index": 0, "finish_reason": finish,
                    "message": {"role": "assistant", "content": "partial" if finish == "length" else "complete"}}],
                "usage": {"prompt_tokens": 33000, "completion_tokens": count, "total_tokens": 33000 + count},
            })

        with httpx.Client(transport=httpx.MockTransport(serve)) as pool:
            client = OpenAI(api_key="not-a-secret", base_url="https://example.invalid/v1",
                            timeout=clients._llm_timeout_and_retries()[0], http_client=pool)
            route = BoundModelClient(client, {"provider": "agnes", "model": model,
                "stage": "analyst", "data_class": "internal"}, lambda: None)
            budget = ModelTokenBudget(None, deadline=now[0]+seconds if seconds else None)
            return BudgetedClient(route, budget, "research").create(
                model=model, messages=[{"role": "user", "content": "synthesize"}], max_tokens=12288)
    return run


def test_slow_synthesis_finishes_once_without_relaxing_connect_write_or_pool(simulate):
    seen = []
    result = simulate(seen, duration=301)
    assert result.choices[0].message.content == "complete"
    assert len(seen) == 1
    assert (seen[0]["connect"], seen[0]["write"], seen[0]["pool"]) == (10, 30, 10)


def test_expanded_generation_gets_more_time_to_finish(simulate):
    seen = []
    assert simulate(seen, first="length").choices[0].message.content == "complete"
    assert seen[1]["read"] > seen[0]["read"] > 90


def test_retry_uses_remaining_deadline_and_preserves_connect_guard(simulate):
    seen = []
    assert simulate(seen, first="busy", seconds=200).choices[0].message.content == "complete"
    assert 0 < seen[1]["read"] < seen[0]["read"] <= 200
    assert seen[1]["connect"] == 10


@pytest.mark.parametrize("read,model,expected", [(42, MODEL, 42), (1550, MODEL, 1550), (None, "other-model", 90)])
def test_operator_and_other_models_keep_their_read_timeout(simulate, read, model, expected):
    seen = []
    simulate(seen, read=read, model=model)
    assert seen[0]["read"] == expected
