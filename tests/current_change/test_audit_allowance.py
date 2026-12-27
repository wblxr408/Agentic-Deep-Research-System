"""Consumer-visible checks for audited claim coverage and OpenMinion token receipts."""
import json
import time
from types import SimpleNamespace as NS

from app.claim_verification import audit_report
from app.graph.state import Evidence, SearchResult
from app.openminion_research import OrganizationResearchRequest, run_research


def verdicts(count):
    return [{"claim_id": f"claim:{i}", "status": "supported", "passage_numbers": [1],
             "assessment_kind": "fact", "premise_status": "supported", "conclusion_status": "entailed"}
            for i in range(1, count + 1)]


def test_audit_all_batches_when_no_total_is_requested():
    facts = [f"Experiment {i} recorded {i * 17} samples in the laboratory." for i in range(1, 13)]
    evidence = [Evidence(evidence_id=f"s{i}", content=fact + " Preliminary laboratory notes." * 160,
                         source_url=f"https://example.org/{i}", collected_by="browser")
                for i, fact in enumerate(facts, 1)]
    report = "\n\n".join(f"{fact} [citation:{i}]" for i, fact in enumerate(facts, 1))
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": verdicts(len(facts))})))],
                  usage=None)

    def audit(**options):
        return audit_report(report, evidence, model="fixture",
                            client=NS(chat=NS(completions=NS(create=create))), **options)

    limited = audit(token_budget=12000)
    assert 0 < limited["checked_claims"] < len(facts)
    calls.clear()
    assert audit(token_budget=0)["checked_claims"] == 0
    assert audit(deadline=time.monotonic() - 1)["checked_claims"] == 0
    assert not calls
    complete = audit()
    assert complete["supported_claims"] == len(facts), complete["batching"]
    assert all(row["source_checks"][0]["quote_valid"] for row in complete["claims"])
    assert not complete["budget_incomplete"]


def test_unlimited_audit_accepts_higher_actual_usage():
    fact = "The laboratory measured a range of 73 km."
    response = NS(choices=[NS(message=NS(content=json.dumps({"verdicts": verdicts(1)})))],
                  usage={"prompt_tokens": 7400, "completion_tokens": 140})
    audit = audit_report(fact + " [citation:1]", [Evidence(evidence_id="s1", content=fact, collected_by="browser")],
                         model="fixture", client=NS(chat=NS(completions=NS(create=lambda **kw: response))))
    assert audit["supported_claims"] == 1
    assert audit["usage"][0]["total_tokens"] == 7540


def test_openminion_audit_uses_sdk_counts(monkeypatch):
    import openminion

    fact = "The laboratory measured a range of 73 km."
    url = "https://example.org/trial.htm"

    class Agent:
        def __init__(self, *, tools, **kwargs):
            self.tools = tools

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def run(self, *args, **kwargs):
            if self.tools:
                self.tools[0]("Laboratory trials")
                self.tools[1](url)
                return NS(text=fact, run_id="draft", run_state="completed", stats={})
            return NS(output=NS(model_dump_json=lambda: json.dumps({"verdicts": verdicts(1)})),
                      stats={"input_tokens": 813, "output_tokens": 127, "llm_calls": 1})

    monkeypatch.setattr(openminion, "Agent", Agent)
    monkeypatch.setattr(openminion, "tool", lambda **kwargs: lambda fn: fn)
    monkeypatch.setattr(openminion.APIRuntime, "from_manager", lambda *a, **kw: NS(close=lambda: None))
    monkeypatch.setattr("app.openminion_research._run_brief_synthesis", lambda *a, **kw:
                        NS(output=NS(report=fact + " [citation:1]", task_status="completed", gaps=[]),
                           run_id="synthesis", stats={}))
    task = OrganizationResearchRequest(organizations=[{"name": "Example Lab", "type": "laboratory"}],
                                       source_scope={"groups": ["official"], "official_domains": ["example.org"]},
                                       topic="Trial results", start_year=2025, end_year=2025)
    result = run_research(task, model_config={"provider": "openai", "model": "fixture",
                                              "api_base": "https://example.org/v1", "api_key": "fixture"},
                          search=lambda *a, **kw: [SearchResult(url=url, title="Trial", snippet=fact)],
                          reader=NS(read=lambda *a, **kw: NS(url=url, status=200,
                                      headers={"content-type": "text/plain"}, body=fact.encode())))
    assert result["status"] == "completed", (result["errors"], result["trace"])
    receipt, = result["audit"]["usage"]
    assert (receipt["prompt_tokens"], receipt["completion_tokens"], receipt["total_tokens"]) == (813, 127, 940)
    assert not receipt["estimated"]


def test_unlimited_multilingual_review_finds_passages_in_late_batches():
    from app.llm_budget import BudgetedClient, ModelTokenBudget

    pages = [Evidence(evidence_id=f"page-{i}", content=f"Trial {i} measured {i+8} milliseconds." * 15,
                      collected_by="browser") for i in range(1, 52)]
    report = "\n\n".join(f"试验组 {i} 观测到请求处理时延为 {i+8} 毫秒。 [citation:{i}]" for i in range(1, 52))

    def create(**request):
        text = request["messages"][-1]["content"]
        data = json.loads(next(line for line in text.splitlines() if line.startswith(("[", "{"))))
        items = data if isinstance(data, list) else data["claims"]
        records = [dict(verdicts(1)[0], claim_id=item["claim_id"], search_query="Trial latency in milliseconds")
                   for item in items]
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": records})), finish_reason="stop")],
                  usage=None)

    budget = ModelTokenBudget(None)
    budget.context_limit = 65000
    client = BudgetedClient(NS(chat=NS(completions=NS(create=create))), budget, "audit")
    audit = audit_report(report, pages, model="fixture", client=client, token_budget=budget.available("audit"))
    assert audit["checked_claims"] == len(pages), audit["errors"]
    assert sum(bool(row["retrieval_query"]) for row in audit["claims"]) == len(pages)
