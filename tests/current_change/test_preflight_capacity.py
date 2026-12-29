"""Pre-dispatch capacity and accounting through the synchronous provider boundary."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from app.llm_budget import BudgetedClient, ModelTokenBudget, TokenBudgetExceeded, skill_context_client
from app.workflow_errors import ExecutionAuthRevoked


MODEL = "agnes-3.0-pro"


def provider(calls, *, meter=None, route="main", context=1_000_000, respond=None, validate=None):
    def create(**request):
        calls.append(request)
        finish, used = respond(request) if respond else ("stop", 120)
        usage = None if used is None else {
            "prompt_tokens": 100, "completion_tokens": used, "total_tokens": 100 + used,
            "completion_tokens_details": {"reasoning_tokens": used // 2},
        }
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="{}"), finish_reason=finish)],
            usage=usage,
        )

    raw = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        validate_dispatch=validate,
        route_info={"route_id": route, "provider": "agnes", "model": MODEL,
                    "context_tokens": context, "data_class": "internal"},
    )
    return BudgetedClient(raw, meter or ModelTokenBudget(None), "report")


def issue(client, prompt_size=12_000, visible=4096, *, model=MODEL, **extras):
    text = "a" * int((prompt_size - 200) * 3.2)
    return client.chat.completions.create(
        messages=[{"role": "user", "content": text}], model=model, max_tokens=visible,
        response_format={"type": "json_object"}, **extras)


@pytest.mark.parametrize("operation", ["long_editing", "long_editing_repair"])
def test_full_report_starts_large_on_first_dispatch_and_only_bills_actual_usage(operation):
    calls = []
    client = provider(calls)
    for count in (12, 80, 166):
        scoped = client.with_operation(operation, content_unit_id=f"draft-{count}", source_count=count)
        marked = skill_context_client(scoped.with_options(max_retries=0), {"marker": "unused"})
        issue(marked, 38_712, 12_000)
    assert len(calls) == 3
    small, medium, large = (r["max_tokens"] for r in calls)
    assert 90_000 < small < medium < large == 256_000
    assert all("source_count" not in request and "output_preflight" not in request for request in calls)
    usage = client.budget.usage()
    assert usage["total_tokens"] == usage["reported_total_tokens"] == 660
    last = usage["model_requests"][-1]
    assert last["output_cap"] == large and last["requested_output_tokens"] == 12_000
    assert last["output_preflight"]["source_count"] == 166
    assert last["output_preflight"]["predicted_tokens"] >= large
    assert last["completion_tokens"] == 120


@pytest.mark.parametrize("operation,prompt,visible,prior_cap", [
    ("analysis", 57_457, 12_288, 49_152),
    ("planning", 11_663, 4096, 16_384),
    ("fact_review", 9000, 1600, 49_152),
    ("publication_revision", 22_000, 4096, 32_768),
])
def test_larger_inputs_get_more_room_before_any_truncation(operation, prompt, visible, prior_cap):
    calls = []
    client = provider(calls).with_operation(operation)
    issue(client, prompt, visible)
    issue(client, 800, visible)
    full, small = [r["max_tokens"] for r in calls]
    assert prior_cap < full < 256_000
    assert small < full


def test_recent_neighboring_workload_retains_expensive_tail_without_crossing_routes():
    calls = []

    def respond(request):
        if len(calls) == 1:
            return "length", request["max_tokens"]
        if len(calls) == 2:
            return "stop", request["max_tokens"] - 100
        return "stop", 100

    base = provider(calls, respond=respond)
    client = base.with_operation("planning")
    issue(client, 12_000)
    assert len(calls) == 2
    issue(client, 12_000)
    issue(client, 12_500, 4500)
    assert calls[-1]["max_tokens"] > calls[1]["max_tokens"]
    note = base.budget.usage()["model_requests"][-1]["output_preflight"]
    assert note["history_samples"] == 3 and note["history_tokens"] > note["workload_tokens"]
    issue(provider(calls, meter=base.budget, route="isolated").with_operation("planning"))
    issue(base.with_operation("analysis"))
    issue(client, 950)
    assert all(r["output_preflight"]["history_samples"] == 0
               for r in base.budget.usage()["model_requests"][-3:])
    for _ in range(16):
        issue(client)
    assert calls[-1]["max_tokens"] == calls[0]["max_tokens"]
    assert base.budget.usage()["model_requests"][-1]["output_preflight"]["history_samples"] == 16


def test_unknown_usage_and_incomplete_provider_answers_cannot_train_future_estimates():
    calls = []
    meter = ModelTokenBudget(None)
    issue(provider(calls, meter=meter, respond=lambda _: ("stop", None)).with_operation("planning"))
    issue(provider(calls, meter=meter, respond=lambda r: ("content_filter", r["max_tokens"]))
          .with_operation("planning"))
    issue(provider(calls, meter=meter).with_operation("planning"))
    assert len({r["max_tokens"] for r in calls}) == 1
    assert meter.usage()["model_requests"][-1]["output_preflight"]["history_samples"] == 0


def test_context_and_explicit_budget_still_bind_and_revocation_prevents_dispatch():
    calls = []
    client = provider(calls, context=60_000).with_operation("long_editing", source_count=166)
    issue(client, 38_712, 12_000)
    receipt, = client.budget.usage()["model_requests"]
    assert calls[0]["max_tokens"] + receipt["prompt_bound"] == 60_000
    limited = provider(calls, meter=ModelTokenBudget(80_000, audit_reserve=20_000))
    issue(limited.with_operation("long_editing", source_count=166), 38_712, 12_000)
    assert calls[-1]["max_tokens"] == 12_000
    assert limited.budget.usage()["total_tokens"] == 220
    with pytest.raises(TokenBudgetExceeded):
        issue(provider(calls, meter=ModelTokenBudget(0)).with_operation("long_editing", source_count=166))

    def revoked():
        raise ExecutionAuthRevoked()

    with pytest.raises(ExecutionAuthRevoked):
        issue(provider(calls, validate=revoked).with_operation("long_editing", source_count=166))
    assert len(calls) == 2


def test_concurrent_drafts_keep_their_own_scope_and_ignore_inflight_estimates():
    calls = []
    ready = Barrier(2, timeout=5)

    def respond(request):
        ready.wait()
        return "stop", 120

    base = provider(calls, respond=respond)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(issue, base.with_operation("long_editing", source_count=count),
                             38_712, 12_000) for count in (120, 166)]
        for task in tasks:
            task.result()
    receipts = base.budget.usage()["model_requests"]
    assert all(r["output_preflight"]["history_samples"] == 0 for r in receipts)
    assert len({r["max_tokens"] for r in calls}) == 2
    assert base.budget.inflight == 0 and base.budget.spent == 440


def test_operation_metadata_does_not_change_other_models_or_follow_unscoped_requests():
    calls = []
    scoped = provider(calls).with_operation("long_editing", source_count=166)
    issue(scoped, model="other-model")
    assert calls[-1]["max_tokens"] == 4096
    issue(scoped.with_operation("planning"), 1000)
    assert calls[-1]["max_tokens"] < 32_768
    assert scoped.budget.usage()["model_requests"][-1]["output_preflight"]["source_count"] == 0
