"""Observed complete output sizes from a cold, 240-page run."""
from types import SimpleNamespace as NS
import pytest
from app.llm_budget import BudgetedClient, ModelTokenBudget

MODEL = "agnes-3.0-pro"


def scenario(budget, operation, asked, needed, *, context=1000000):
    def create(**kw):
        generated = min(needed, kw['max_tokens'])
        complete = generated == needed
        return NS(choices=[NS(message=NS(content="finished" if complete else ""),
                             finish_reason="stop" if complete else "length")],
                  usage=NS(prompt_tokens=400, completion_tokens=generated, total_tokens=400+generated))

    provider = NS(route_info=dict(provider="agnes", data_class="internal", model=MODEL, context_tokens=context),
                  chat=NS(completions=NS(create=create)))
    client = BudgetedClient(provider, budget, 'audit' if operation=='fact_review' else 'report', operation=operation)
    reply = client.create(messages=[{"role":"user","content":"Review the supplied evidence."}],
                          model=MODEL, max_tokens=asked)
    assert reply.choices[0].message.content == "finished"


@pytest.mark.parametrize("operation,asked,needed", [
    ("long_editing",12000,67707), ("long_editing_repair",12000,73442),
    ("analysis",12288,39732), ("research_gap_review",12288,34549),
    ("fact_review",2400,44738), ("long_evidence_comparison",3200,27610),
    ("publication_revision",3500,27300),
])
def test_measured_reasoning_work_completes_without_discarding_first_output(operation, asked, needed):
    budget = ModelTokenBudget(None)
    scenario(budget, operation, asked, needed)
    assert len(budget.calls)==1
    assert budget.spent == 400+needed


def test_later_audit_uses_evidence_of_recent_expansion_in_same_task():
    budget = ModelTokenBudget(None)
    scenario(budget,"fact_review",2400,76000)
    assert len(budget.calls)==2
    scenario(budget,"fact_review",2400,75000)
    assert len(budget.calls)==3 and budget.calls[-1]["output_attempt"]==1
    scenario(budget,"long_reading",3600,3000)
    assert budget.calls[-1]["output_cap"] < 30000


def test_large_editor_respects_finite_budget_and_small_context():
    budget = ModelTokenBudget(20000)
    scenario(budget,"long_editing",12000,10000)
    assert budget.calls[-1]["output_cap"]==12000
    other = ModelTokenBudget(None)
    scenario(other,"long_editing",12000,12100,context=15000)
    assert other.calls[-1]["reserved_tokens"]<=15000
