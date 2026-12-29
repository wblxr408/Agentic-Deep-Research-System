"""Exercise the audit consumer and real request accounting with a local Agnes double."""
from collections import Counter
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget, TokenBudgetExceeded
from app.workflow_errors import ExecutionAuthRevoked, ExecutionCanceled


def run_audit(count, calls, *, limit=2, stuck_claims=(), signal=None, **options):
    facts = [f"Experiment {i} recorded {i * 17} samples in the laboratory." for i in range(1, count + 1)]
    evidence = [Evidence(evidence_id=f"s{i}", content=fact, source_url=f"https://example.org/{i}",
                         collected_by="browser") for i, fact in enumerate(facts, 1)]
    report = "\n\n".join(f"{fact} [citation:{i}]" for i, fact in enumerate(facts, 1))

    def create(**request):
        payload = json.loads(request["messages"][-1]["content"].splitlines()[1])
        ids = tuple(row["claim_id"] for row in payload["claims"])
        calls.append(ids)
        if signal:
            raise signal()
        # Even a complete-looking verdict in a length-limited response must not count.
        verdicts = [{"claim_id": key, "status": "supported", "passage_numbers": [1],
                     "assessment_kind": "fact", "premise_status": "supported",
                     "conclusion_status": "entailed"} for key in ids]
        truncated = len(ids) > limit or any(key in stuck_claims for key in ids)
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": verdicts})),
                              finish_reason="length" if truncated else "stop")],
                  usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110})

    client = NS(route_info={"provider": "agnes", "data_class": "internal"}, chat=NS(completions=NS(create=create)))
    budget = ModelTokenBudget(None)
    result = audit_report(report, evidence, client=BudgetedClient(client, budget, "audit"),
                          model="agnes-3.0-pro", cross_language_retrieval=False, **options)
    return result, budget.usage()


@pytest.mark.parametrize("parallel_batches,count", [(4, 6), (1, 4)])
def test_length_limit_retries_only_failed_claims_and_counts_all_requests(parallel_batches, count):
    calls = []
    result, usage = run_audit(count, calls, parallel_batches=parallel_batches)
    assert result["supported_claims"] == count, result["batching"]
    assert not result["budget_incomplete"] and not result["audit_incomplete"]
    assert all(row["source_checks"][0]["quote_valid"] for row in result["claims"])
    finished = [key for ids in calls if len(ids) <= 2 for key in ids]
    assert Counter(finished) == Counter(row["claim_id"] for row in result["claims"])
    assert len({ids for ids in calls if len(ids) > 2}) == 1
    assert {len(ids) for ids in calls} == {2, 4}
    assert usage["total_tokens"] == usage["reported_total_tokens"] == 110 * len(calls)
    assert len(usage["model_requests"]) == len(calls)


def test_truncation_of_both_halves_keeps_successful_peer_and_stops():
    calls = []
    result, _ = run_audit(5, calls, stuck_claims={f"claim:{i}" for i in range(1, 5)})
    assert result["audit_incomplete"] and not result["budget_incomplete"]
    assert result["supported_claims"] == result["checked_claims"] == 1
    assert len(result["unfinished_claim_ids"]) == 4
    assert {len(ids) for ids in calls} == {1, 2, 4}
    assert calls.count(("claim:5",)) == 1


@pytest.mark.parametrize("signal", [ExecutionCanceled, ExecutionAuthRevoked, TokenBudgetExceeded])
def test_parallel_control_stops_are_not_truncations(signal):
    calls = []
    with pytest.raises(signal):
        run_audit(6, calls, signal=signal)
    assert len(calls) <= 2 and all(len(ids) in (2, 4) for ids in calls)


def test_durable_missing_paid_response_is_never_replayed():
    snapshots, calls = [], []
    result, _ = run_audit(4, calls, on_progress=snapshots.append)
    assert result["audit_incomplete"] and not result["budget_incomplete"]
    assert all(len(ids) == 4 for ids in calls)
    replay_calls = []
    resumed, _ = run_audit(4, replay_calls, on_progress=snapshots.append,
                           retained_progress=snapshots[-1])
    assert resumed["audit_incomplete"] and not replay_calls
