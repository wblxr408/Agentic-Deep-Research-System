"""Optional source reading after a broad public crawl."""
from app.discovery_handoff import TRANSPORT_VERSION, extend_reads
from app.data_governance import freeze_policy
from app.graph.state import DAGDefinition, PlanNode, StepStatus


PAPER = "https://lab.edu/publications/optical-routing.pdf"
TOPIC = "https://example.org/wiki/optical-routing"
LANDING = "https://arxiv.org/abs/2401.12345"
ORIGINAL = "https://arxiv.org/pdf/2401.12345"
OTHER = "https://elsewhere.org/optical-routing.pdf"


def _read(*, discovered=1433, fetched=225, parent=None, depth=1, organization=False, discussion=False):
    query = "optical routing"
    nodes = [PlanNode(node_id="search", node_type="search", query=query, status=StepStatus.DONE),
             PlanNode(node_id="explicit", node_type="browser", query="https://manual.org/topic"),
             PlanNode(node_id="analysis", node_type="analyst", query=query, depends_on=["explicit"])]
    previous = []
    if parent:
        nodes.append(PlanNode(node_id="read_parent", node_type="browser", query=parent, status=StepStatus.DONE))
        previous.append({"node_id": "read_parent", "depth": depth, "source_role": "work" if parent == LANDING else "topic"})
    dag = DAGDefinition(dag_name="public study", nodes=nodes)
    evidence = [
        {"evidence_id": name, "source_url": url, "source_type": "web", "collected_by": "search",
         "source_title": title, "source_backend": "duckduckgo", "content": query,
         "acquisition": {"coverage": "discovery_only"}}
        for name, url, title in (("topic", TOPIC, "Optical routing"), ("work", PAPER, "Optical routing study"),
                                 ("generic", "https://museum.org/publications/list", "Publication list"),
                                 ("limited", "https://sub.held.edu/optical-routing.pdf", "Optical routing results"))]
    evidence.append({"evidence_id": "held", "source_url": "https://held.edu/article", "source_type": "web",
                     "collected_by": "browser", "source_backend": "pinned-http", "content": query,
                     "acquisition": {"coverage": "full_text"}})
    if parent:
        evidence.append({"evidence_id": "origin", "source_url": parent, "source_type": "web",
                         "collected_by": "browser", "source_backend": "pinned-http",
                         "source_title": query, "content": query, "acquisition": {"coverage": "partial",
                         "public_link_records": [{"url": OTHER, "label": "Optical routing"},
                                                 {"url": ORIGINAL, "label": "Download PDF", "kind": "full_text"}]}})
    state = {"user_query": query, "plan_manifest": {"plan_version": "p1", "source_reads": previous,
             "steps": [{"node_id": node.node_id} for node in nodes]}, "collected_evidence": evidence,
             "discovered_urls_count": discovered, "fetched_pages_count": fetched,
             "query_understanding": {"research_strategy": {"source_followup": {
                 "version": TRANSPORT_VERSION, "scope_tier": "deep_web", "target_fetched_pages": 240,
                 "max_sources": 240, "max_depth": 4, "max_per_domain": 1, "topic_terms": ["optical", "routing"],
                 "linked_document_gate": "direct_topic_or_same_work_v1", "work_selection": "distinct_primary_works_v1"}}}}
    state["query_understanding"]["data_governance"] = freeze_policy(
        query, {"input_class": "public"}, {}, None, {})
    if organization:
        state["organization_research"] = {"scope": {"entities": [{"name": "example", "entity_id": "example"}]}}
    if discussion:
        state["session"] = {"discussion_acquisition": {"search_node_id": "search", "max_reads": 2}}
        state["accepted_tool_operations"] = {"accepted": {"node_id": "search", "evidence_ids": ["topic"]}}
    updated, _, reads = extend_reads(state, dag, remaining_calls=12, remaining_seconds=300, allowed_tools={"browser"})
    assert next(node for node in updated.nodes if node.node_id == "explicit").query == "https://manual.org/topic"
    assert "explicit" in next(node for node in updated.nodes if node.node_id == "analysis").depends_on
    return {r["query"] for r in reads}


def test_broad_public_followup_keeps_direct_work_and_same_original_only():
    assert _read(parent=LANDING) == {PAPER, ORIGINAL}


def test_broad_public_followup_does_not_fan_out_from_a_generic_topic():
    assert _read(parent=TOPIC, depth=2) == {PAPER}


def test_targeted_followups_and_early_search_still_allow_topic_entrances():
    assert TOPIC in _read(organization=True)
    assert _read(discussion=True) == {TOPIC}
    assert TOPIC in _read(fetched=40)
    assert TOPIC in _read(discovered=500)
