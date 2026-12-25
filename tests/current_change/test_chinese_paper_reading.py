"""A Chinese university question must reach the actual publicly linked paper."""
import json
from urllib.parse import urlsplit

from app.channels import ChannelService, CollectionRequest
from app.discovery_handoff import extend_reads
from app.graph.state import DAGDefinition, PlanNode, StepStatus
from app.research_judgments import discovery_query_terms, freeze_strategy


class PublicationIndex:
    def read(self, owner):
        return {"configs": {}, "history": []}

    def record(self, *args):
        pass

    def get(self, url, *, timeout, on_request):
        on_request()
        parts = urlsplit(url)
        if parts.hostname != "api.openalex.org":
            return "<rss><channel/></rss>"
        institution = {
            "id": "https://openalex.org/I76569877", "display_name": "Southeast University",
            "display_name_alternatives": ["东南大学", "Southeast University"],
        }
        if parts.path == "/institutions":
            return json.dumps({"results": [institution]})
        return json.dumps({"results": [{
            "id": "https://openalex.org/W123456789",
            "title": "Efficient Inference for Large Language Models",
            "doi": "https://doi.org/10.48550/arxiv.2405.17849", "publication_year": 2024,
            "authorships": [{"author": {"display_name": "A. Author"}, "institutions": [institution]}],
            "open_access": {"is_oa": True, "oa_url": PDF},
            "locations": [{"pdf_url": PDF,"is_oa": True}],
        }]})


PDF = "https://arxiv.org/pdf/2405.17849"


def test_default_three_call_search_turns_affiliated_english_work_into_a_read(monkeypatch):
    monkeypatch.setattr("app.model_scope.host_credentials_allowed", lambda: False)
    question = "东南大学的推理优化研究"
    slots = {"entities": [{"name": "东南大学", "origin": "query"}], "topic": "推理优化研究"}
    strategy = freeze_strategy(question, None, slots)
    work = strategy["source_followup"]["discovery_queries"]["work"]
    provider = PublicationIndex()
    result = ChannelService(store=provider, http=provider).collect(
        CollectionRequest(query=work, required_terms=discovery_query_terms(strategy, work)),
        max_calls=3, public_search_failover=True)
    assert [row.url for row in result.items] == [PDF]
    assert result.call_count == 2
    item = result.items[0]
    dag = DAGDefinition(dag_name="public", nodes=[PlanNode(
        node_id="publication", node_type="search", query=work, status=StepStatus.DONE)])
    state = {"user_query": question, "plan_manifest": {"plan_version": "plan"},
             "query_understanding": {"slots": slots, "research_strategy": strategy},
             "collected_evidence": [{"source_url": item.url, "source_title": item.title,
                "source_type": "web", "source_channel": "web", "source_backend": item.backend,
                "collected_by": "search", "content": item.content, "evidence_id": "lead",
                "acquisition": {"coverage": "discovery_only","data_governance": item.data_governance}}]}
    next_plan, _, _ = extend_reads(state, dag, remaining_calls=1, remaining_seconds=50,
                                   allowed_tools=["browser"])
    assert [node.query for node in next_plan.nodes if node.node_type == "browser"] == [PDF]
