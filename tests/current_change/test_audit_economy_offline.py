"""Audit a frozen multi-paper workload with no external transport."""
from collections import Counter
import json
from threading import Event, Lock
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget
from app.workflow_errors import ExecutionAuthRevoked


class Reviewer:
    route_info = {"provider": "agnes", "data_class": "internal"}

    def __init__(self, finish=lambda ids, occurrence: "stop"):
        self.calls = []
        self.finish = finish
        self.lock = Lock()
        self.chat = NS(completions=NS(create=self.create))

    def create(self, **kwargs):
        data = json.loads(kwargs["messages"][-1]["content"].splitlines()[1])
        rows = data["claims"]
        ids = tuple(row["claim_id"] for row in rows)
        with self.lock:
            self.calls.append((ids, kwargs["max_tokens"], data))
            occurrence = sum(keys == ids for keys, _, _ in self.calls)
        end = self.finish(ids, occurrence)
        answers = []
        for row in rows:
            selected = {}
            for p in row["passages"]:
                selected.setdefault(p.get("citation_id"), p["passage_number"])
            numbers = list(selected.values())
            # A truncated response can look complete. Its answers must never
            # be accepted. One negative and a partial source set must survive.
            status = "contradicted" if row["claim_id"] == "claim:1" and end == "stop" else "supported"
            if row["claim_id"] == "claim:3":
                numbers = numbers[:1]
            answers.append(dict(claim_id=row["claim_id"], status=status, passage_numbers=numbers,
                                assessment_kind="fact", premise_status="supported", conclusion_status="entailed"))
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": answers})), finish_reason=end)],
                  usage=NS(prompt_tokens=120, completion_tokens=50, total_tokens=170))


def review(reviewer, n=4, *, large=False, allowance=None, **options):
    pages = []
    lines = []
    windows = {}
    for i in range(n):
        text = f"Site {i} measured delays under competing loads. "
        text = (text * 400)[:12000] if large else text
        pages.append(Evidence(evidence_id=f"site-{i}", collected_by="browser", content=text,
                              source_url=f"https://lab{i}.example.org/data"))
        if large:
            # The two claims in each pair need the same 16 passages. All
            # witnesses are required, including those at the end of a paper.
            base = i // 2 * 2
            labels = [base, base + 1]
            windows[f"paragraph:{2*i+1}"] = {
                "id": f"windows-{i}", "spans": {
                    f"site-{key}": [("trial", start, start + 1500) for start in range(0, 12000, 1500)]
                    for key in labels}}
        else:
            labels = [i]
        lines.append(f"Analysis {i} found a varying delay under load. " + "".join(
            f"[citation:{key+1}]" for key in labels))
    meter = ModelTokenBudget(allowance)
    result = audit_report("\n\n".join(lines), pages, client=BudgetedClient(reviewer, meter, "audit"),
                          model="agnes-3.0-pro", paragraph_windows=windows, cross_language_retrieval=False,
                          **options)
    return result, meter


def test_grouping_keeps_shared_papers_together_without_replaying_a_four_claim_overload():
    reviewer = Reviewer()
    result, meter = review(reviewer, large=True)
    assert {ids for ids, _, _ in reviewer.calls} == {("claim:1", "claim:2"), ("claim:3", "claim:4")}
    assert sum(len(p["passages"]) for _, _, packet in reviewer.calls for p in packet["claims"]) == 64
    assert sum(len(e["quote"]) for _, _, packet in reviewer.calls for e in packet["excerpts"]) == 48000
    assert [r["status"] for r in result["claims"]] == ["contradicted", "supported", "unverifiable", "supported"]
    assert result["needs_review"] and not result["audit_incomplete"]
    assert all(q["quote_valid"] for c in result["claims"] for q in c["source_checks"])
    assert meter.limit is None and meter.spent == 340
    assert max(tokens for _, tokens, _ in reviewer.calls) < 50000


@pytest.mark.parametrize("parallel,n", [(1,4), (4,8)])
def test_paid_truncation_splits_before_any_identical_larger_retry(parallel, n):
    reviewer = Reviewer(lambda ids, _: "length" if "claim:1" in ids and len(ids)>1 else "stop")
    result, meter = review(reviewer, n=n, parallel_batches=parallel)
    groups = Counter(ids for ids, _, _ in reviewer.calls)
    assert all(count == 1 for count in groups.values())
    assert result["checked_claims"] == n and result["supported_claims"] == n-1
    assert result["claims"][0]["status"] == "contradicted"
    assert sum("claim:4" in ids for ids in groups) == 2
    assert meter.spent == 170*len(reviewer.calls)
    assert all(not c["estimated"] for c in meter.calls)
    assert len(result["usage"]) == len(meter.calls)


def test_completed_worker_can_take_next_batch_while_a_slow_peer_is_still_running():
    last_started = Event()
    overlap = []

    def issue(ids, occurrence):
        if "claim:1" in ids:
            overlap.append(last_started.wait(timeout=2))
        if "claim:12" in ids:
            last_started.set()
        return "stop"

    reviewer = Reviewer(issue)
    result, meter = review(reviewer, n=12, parallel_batches=2)
    assert overlap == [True]
    assert result["checked_claims"] == 12 and len(reviewer.calls) == 3
    assert [r["claim_id"] for r in result["claims"]] == [f"claim:{i}" for i in range(1,13)]
    assert meter.inflight == 0


def test_only_the_remaining_singleton_expands_and_lack_of_quota_does_not_dispatch():
    reviewer = Reviewer(lambda ids, occurrence:
                        "length" if "claim:1" in ids and occurrence == 1 else "stop")
    result, _ = review(reviewer, n=2)
    assert [len(ids) for ids, _, _ in reviewer.calls] == [2,1,1,1]
    attempts = [tokens for ids, tokens, _ in reviewer.calls if ids == ("claim:1",)]
    assert attempts[1] > attempts[0]
    assert result["checked_claims"] == 2 and result["supported_claims"] == 1
    blocked = Reviewer()
    result, _ = review(blocked, n=2, allowance=0)
    assert result["budget_incomplete"] and not blocked.calls


def test_split_rechecks_authority_and_never_interprets_revocation_as_a_model_error():
    def answer(ids, occurrence):
        if len(ids) == 1:
            raise ExecutionAuthRevoked()
        return "length"
    reviewer = Reviewer(answer)
    with pytest.raises(ExecutionAuthRevoked):
        review(reviewer, n=2)
    assert [len(ids) for ids, _, _ in reviewer.calls] == [2,1]
