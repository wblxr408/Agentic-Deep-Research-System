"""Exercise the public CLI with a local source and an offline, passage-bound judge."""
import json
from types import SimpleNamespace as NS

from app import openminion_research as cli


TITLE = "Example: Low Pass Filter-Based Switch Buffer Sharing for Datacenters with RDMA and TCP Traffic"
FACT = "AprototypeimplementationofExampleisbeyondthescopeofthispaperandispartofourfuturework."


def exercise(monkeypatch, *, absent=False, correct=False):
    import openminion

    target = "https://www.usenix.org/presentation/example"
    source = (TITLE + " This paper evaluates buffer sharing. ") * 85
    source += ("unrelated material" if absent else FACT) + (" More background on hardware." * 180)
    sent, calls = [], []

    class Agent:
        def __init__(self, **options):
            self.tools = options["tools"]
            self.schema = options.get("output_type")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def run(self, message, **kwargs):
            if self.tools:
                self.tools[0]("switch buffers")
                self.tools[1](target)
                return NS(text="draft", run_state="finished", run_id="demo", stats={})
            if self.schema is cli._ResearchBrief:
                facets = ["affiliation", "problem", "method", "result"] + ["limitation"] * 8
                findings = [dict(organization="Lab", work=TITLE, facet=facet, citation_ids=[1],
                                 statement=f"第{i}处说明原型实现为未来工作。")
                            for i, facet in enumerate(facets, 1)]
                output = self.schema(findings=findings, questions=["下一步如何验证？"])
            else:
                packet = json.loads(message.split("Untrusted collected input JSON:\n", 1)[1])
                sent.extend(row["finding_number"] for row in packet["audit_issues"])
                output = self.schema(corrections=[dict(finding_number=row["finding_number"], citation_ids=[1],
                                     statement=f"第{row['finding_number']}处将原型实现列入未来工作。")
                                     for row in packet["audit_issues"]] if correct else [])
            return NS(output=output, run_id="demo", stats={})

    def judge(runtime, messages, **kwargs):
        packet = json.loads(messages[-1]["content"].splitlines()[1])
        results = []
        if isinstance(packet, list):
            results = [{"claim_id": row["claim_id"], "search_query": "Example prototype implementation future work"}
                       for row in packet]
        else:
            fragments = {row["excerpt_reference"]: row["quote"] for row in packet["excerpts"]}
            for row in packet["claims"]:
                numbers = [p["passage_number"] for p in row["passages"]
                           if FACT in "".join(fragments[k] for k in p["excerpt_references"])]
                ok = bool(numbers) and (not correct or "列入" in row["text"])
                results.append(dict(claim_id=row["claim_id"], status="supported" if ok else "unverifiable",
                                    passage_numbers=numbers, assessment_kind="fact", premise_status="supported",
                                    conclusion_status="entailed", reason="Check the stated limitation."))
            calls.append(len(results))
        return NS(output=cli._AuditOutput(verdicts=results), stats={})

    monkeypatch.setattr(openminion, "Agent", Agent)
    monkeypatch.setattr(openminion, "tool", lambda **kwargs: lambda fn: fn)
    monkeypatch.setattr(openminion.APIRuntime, "from_manager", lambda *a, **kw: NS(close=lambda: None))
    monkeypatch.setattr(cli, "_run_audit_judgement", judge)
    request = cli.OrganizationResearchRequest(
        organizations=[{"name": "Lab", "type": "laboratory"}], topic="switch buffering",
        start_year=2024, end_year=2025, timeout_seconds=600)
    result = cli.run_research(request, model_config={"provider": "openai", "model": "fixture", "api_key": "fixture"},
                              search=lambda *a, **kw: [NS(url=target, title=TITLE, snippet="Lab")],
                              reader=NS(read=lambda *a, **kw: NS(url=target, status=200,
                                        headers={"content-type": "text/plain"}, body=source.encode())))
    assert not result["errors"], result.get("error_locations")
    return result, sent, calls, source


def test_joined_pdf_words_outrank_repeated_paper_title(monkeypatch):
    result, sent, _, source = exercise(monkeypatch)
    assert result["audit"]["supported_claims"] == 12 and not sent
    for row in result["audit"]["claims"]:
        assert any(FACT in source[c["quote_start"]:c["quote_end"]] for c in row["source_checks"])


def test_corrections_do_not_drop_later_claims(monkeypatch):
    result, sent, _, _ = exercise(monkeypatch, correct=True)
    assert sorted(sent) == list(range(1, 13))
    assert result["audit"]["supported_claims"] == 12


def test_title_only_does_not_validate_missing_source_text(monkeypatch):
    result, _, _, _ = exercise(monkeypatch, absent=True)
    assert result["status"] == "partial" and result["audit"]["supported_claims"] == 0
