"""Agnes audit coverage when several answers exceed the reasoning window."""
import json
from collections import Counter
from threading import Barrier
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget
from app.workflow_errors import ExecutionAuthRevoked


def verify(count, calls, decide, *, allowance=None, **options):
    facts = [f"Experiment {i} recorded {i * 17} samples in the laboratory." for i in range(1, count + 1)]
    evidence = [Evidence(evidence_id=f"s{i}", content=fact, source_url=f"https://example.org/{i}",
                         collected_by="browser") for i, fact in enumerate(facts, 1)]
    report = "\n\n".join(f"{fact} [citation:{i}]" for i, fact in enumerate(facts, 1))

    def create(**request):
        payload = json.loads(request["messages"][-1]["content"].splitlines()[1])
        ids = tuple(row["claim_id"] for row in payload["claims"])
        calls.append(ids)
        rows = [{"claim_id": key, "status": "supported", "passage_numbers": [1],
                 "assessment_kind": "fact", "premise_status": "supported",
                 "conclusion_status": "entailed"} for key in ids]
        finish, rows = decide(rows)
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": rows})), finish_reason=finish)],
                  usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110})

    provider = NS(route_info={"provider": "agnes", "data_class": "internal"},
                  chat=NS(completions=NS(create=create)))
    budget = ModelTokenBudget(allowance)
    result = audit_report(report, evidence, client=BudgetedClient(provider, budget, "audit"),
                          model="agnes-3.0-pro", cross_language_retrieval=False, **options)
    return result, budget.usage()


def test_initial_four_claim_requests_run_concurrently():
    calls = []
    ready = Barrier(2, timeout=3)

    def decide(rows):
        if len(rows) == 4:
            ready.wait()
        return "stop", rows

    result, _ = verify(8, calls, decide)
    assert [len(ids) for ids in calls] == [4, 4]
    assert result["checked_claims"] == result["supported_claims"] == 8


@pytest.mark.parametrize("parallel_batches", [1, 4])
def test_bounded_split_to_singletons_and_no_replay_of_successful_peers(parallel_batches):
    calls = []

    def decide(rows):
        if any(row["claim_id"] == "claim:1" for row in rows) and len(rows) > 1:
            return "length", rows  # Never accept even valid-looking JSON with this signal.
        return "stop", rows

    result, usage = verify(8, calls, decide, parallel_batches=parallel_batches)
    assert result["checked_claims"] == result["supported_claims"] == 8
    assert not result["audit_incomplete"] and not result["budget_incomplete"]
    assert all(row["source_checks"][0]["quote_valid"] for row in result["claims"])
    assert {len(ids) for ids in calls} == {1, 2, 4}
    assert Counter(key for ids in calls if "claim:1" not in ids or len(ids) == 1 for key in ids) == (
        Counter(row["claim_id"] for row in result["claims"]))
    assert usage["total_tokens"] == usage["reported_total_tokens"] == 110 * len(calls)
    assert len(usage["model_requests"]) == len(calls)


def test_partial_replies_keep_complete_negative_verdicts_and_only_recheck_omissions():
    calls = []

    def decide(rows):
        if len(rows) == 4:
            return "stop", [dict(rows[0], status="contradicted"), dict(rows[1], status=[])]
        if len(rows) == 2:
            return "stop", rows[:1]
        return "stop", rows

    result, _ = verify(4, calls, decide)
    assert result["checked_claims"] == 4 and result["supported_claims"] == 3
    assert result["claims"][0]["status"] == "contradicted" and result["needs_review"]
    assert not result["audit_incomplete"]
    assert Counter(key for ids in calls for key in ids)[calls[0][0]] == 1
    pair, = [ids for ids in calls if len(ids) == 2]
    assert (pair[0],) not in calls and (pair[1],) in calls


def test_singleton_limit_blocks_export_and_no_source_check_is_invented():
    calls = []

    def decide(rows):
        return ("length" if any(row["claim_id"] == "claim:1" for row in rows) else "stop"), rows

    result, _ = verify(4, calls, decide)
    assert result["unfinished_claim_ids"] == ["claim:1"]
    assert result["audit_incomplete"] and not result["budget_incomplete"]
    assert result["supported_claims"] == 3 and result["needs_review"]
    assert not result["claims"][0]["source_checks"]
    assert len([ids for ids in calls if ids == ("claim:1",)]) == 3


def test_real_budget_and_revocation_are_never_retried_as_partial_responses():
    calls = []
    result, _ = verify(8, calls, lambda rows: ("stop", rows), allowance=0)
    assert not calls and result["budget_incomplete"] and result["checked_claims"] == 0

    def revoked(rows):
        raise ExecutionAuthRevoked()

    with pytest.raises(ExecutionAuthRevoked):
        verify(8, calls, revoked)
    assert 1 <= len(calls) <= 2 and all(len(ids) == 4 for ids in calls)


def test_durable_partial_replies_reuse_paid_subdivision_on_resume():
    snapshots, calls = [], []

    def decide(rows):
        return "stop", rows[:1]

    result, _ = verify(4, calls, decide, on_progress=snapshots.append)
    assert result["supported_claims"] == 4
    replay_calls = []
    resumed, _ = verify(4, replay_calls, decide, on_progress=snapshots.append,
                        retained_progress=snapshots[-1])
    assert resumed["supported_claims"] == 4 and not replay_calls


def test_missing_paid_child_does_not_replay_the_parent_or_other_paid_claims():
    snapshots, calls = [], []

    def decide(rows):
        if len(rows) == 2:
            return "length", rows
        return "stop", rows[:1]

    result, _ = verify(4, calls, decide, on_progress=snapshots.append)
    assert result["supported_claims"] == 2
    replay_calls = []
    resumed, _ = verify(4, replay_calls, decide, on_progress=snapshots.append,
                        retained_progress=snapshots[-1])
    assert not replay_calls and resumed["supported_claims"] == 2
    assert resumed["unfinished_claim_ids"] == result["unfinished_claim_ids"]


def test_unverifiable_older_paid_binding_does_not_authorize_new_dispatch():
    snapshots, calls = [], []
    decide = lambda rows: ("stop", rows)
    verify(4, calls, decide, on_progress=snapshots.append)
    record, = snapshots[-1]["responses"].values()
    record["binding"] = "previous-random-framing"
    snapshots[-1]["responses"] = {record["binding"]: record}
    replay_calls = []
    resumed, _ = verify(4, replay_calls, decide, on_progress=snapshots.append,
                        retained_progress=snapshots[-1])
    assert not replay_calls and resumed["checked_claims"] == 0
