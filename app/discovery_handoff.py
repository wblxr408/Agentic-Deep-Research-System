"""Turn retained public leads into bounded reads in the existing root plan."""
from __future__ import annotations

from copy import deepcopy
import re
from urllib.parse import urlsplit

from app.graph.state import PlanNode, PlanEdge, StepStatus
from app.planning_control import PlanningPolicy, dependency_batches
from app.query_understanding import identity

VERSION = 'adrs-discovery-handoff-v1'
FOCUSED_VERSION = 'adrs-discovery-handoff-v2'
PRIMARY_VERSION = 'adrs-discovery-handoff-v3'
REPRESENTATION_VERSION = 'adrs-discovery-handoff-v4'
TRANSPORT_VERSION = 'adrs-discovery-handoff-v5'
PRIMARY_VERSIONS = {PRIMARY_VERSION, REPRESENTATION_VERSION, TRANSPORT_VERSION}
FOCUSED_VERSIONS = {FOCUSED_VERSION, *PRIMARY_VERSIONS}


def _arxiv_document(url):
    """Compare actual linked representations, never generate a download URL."""
    try:parsed=urlsplit(url)
    except (TypeError,ValueError):return None
    if parsed.hostname not in {'arxiv.org','www.arxiv.org','export.arxiv.org'}:return None
    match=re.fullmatch(r'/(abs|html|pdf)/((?:\d{4}\.\d{4,5}|[a-z][a-z.\-]+/\d{7}))(v\d+)?(?:\.pdf)?/?',parsed.path,re.I)
    return (match[2].casefold(),match[3],match[1].casefold()) if match else None


def _same_arxiv_document(source,target):
    left,right=_arxiv_document(source),_arxiv_document(target)
    return bool(left and right and left[0]==right[0] and
                (not left[1] or not right[1] or left[1].casefold()==right[1].casefold()))


def _sharing_action(url):
    from urllib.parse import parse_qs
    try:parsed=urlsplit(url)
    except (TypeError,ValueError):return True
    return bool(parsed.path.casefold().rstrip('/') in {
        '/submit','/share','/sharer','/sharer.php','/sharing/share-offsite','/intent/tweet'}
        and set(parse_qs(parsed.query)) & {'url','u','text','title','status','link'})


def independent_search_plan(dag, strategy, rejection):
    """Retain unconditional root searches, never repair an unknown condition.

    The original compiler still validates the reduced plan and tool grants.
    Browser/dependent/conditional nodes from the rejected plan are not reused.
    """
    if ((strategy or {}).get('source_followup') or {}).get('version')!=TRANSPORT_VERSION:
        return None
    if rejection!='plan_missing_condition':return None
    incoming={edge.to_node for edge in dag.edges}
    nodes=[node.model_copy(deep=True) for node in dag.nodes if node.node_type=='search'
        and node.condition=='always' and not node.depends_on and node.node_id not in incoming]
    if not nodes or len({node.node_id for node in nodes})!=len(nodes):return None
    return dag.model_copy(update={'nodes':nodes,'edges':[]},deep=True)


_PAPER_TERMS = {
    '大语言模型推理服务': 'LLM serving', '大模型推理服务': 'LLM serving',
    '大模型推理优化': 'LLM inference optimization', '大模型推理': 'LLM inference',
    '大语言模型': 'large language models', '预填充': 'prefill', '解码': 'decoding',
    '机器学习': 'machine learning', '强化学习': 'reinforcement learning',
    '具身智能': 'embodied AI', '多模态大模型': 'multimodal large language models',
    '多智能体': 'multi-agent systems', '智能体安全': 'agent security',
    '量子计算': 'quantum computing', '药物发现': 'drug discovery',
    '向量数据库': 'vector database', '混合检索': 'hybrid retrieval',
    '互联架构': 'interconnect architecture', '算力芯片': 'AI accelerator chips',
    '投机解码': 'speculative decoding', '安全策略': 'AI safety policy',
}


def _discovery_text(query):
    clauses = re.split(r'[。！？!?；;\n]|(?<!\d)\.(?=\s|$)', query)
    return [clause.strip() for clause in clauses if clause.strip() and not re.match(
        r'\s*(?:请勿|不要|不得|不能把|避免把|(?:please\s+)?(?:do not|don.t|never)\b)', clause, re.I)]


def discovery_queries(query, entities, *, english_academic_query: str | None = None):
    """Separate searchable subject terms from instructions for judging the evidence."""
    parts = _discovery_text(query)
    if not parts or len(entities) != 1:
        return {}
    entity = entities[0]
    name = entity.get('name', '').strip()
    if not name or re.search(r'https?://', parts[0], re.I):
        return {}
    aliases = [alias for alias in entity.get('aliases', []) if alias and alias.isascii()]
    if entity.get('origin') == 'query' and parts[0].endswith(name):
        work_q = english_academic_query.strip() if english_academic_query and english_academic_query.strip() else (name + ' 论文 学术成果')
        return {'overview': name, 'work': work_q, 'team': name + ' 研究团队 作者主页'}
    subject = re.sub(re.escape(name), '', parts[0], flags=re.I).strip()
    subject = re.sub(r'^(?:的|在|关于|for\b|in\b|on\b)\s*', '', subject, flags=re.I)
    subject = re.sub(r'(?:(?:技术)?领域)?(?:有哪些|有什么|做了哪些).*$', '', subject).strip()
    if re.match(r'^(?:what|which)\b', subject, re.I):
        search_phrase = re.search(r'\b(?:about|on|in)\s+(.+)$', subject, re.I)
        subject = search_phrase[1] if search_phrase else re.sub(r'^(?:what|which)\s+', '', subject, flags=re.I)
    if not subject:
        return {}
    topic = ' '.join(part for part in (name, subject) if part)
    chinese = bool(re.search(r'[\u3400-\u9fff]', topic))
    if english_academic_query and english_academic_query.strip():
        papers = english_academic_query.strip()
    else:
        translated = subject
        for phrase, value in _PAPER_TERMS.items():
            translated = translated.replace(phrase, value)
        qualifiers = [value for phrase, value in _PAPER_TERMS.items() if phrase in '\n'.join(parts[1:])]
        if not re.search(r'[\u3400-\u9fff]', translated):
            papers = ' '.join(dict.fromkeys([aliases[0] if aliases else name, translated, *qualifiers, 'papers publications']))
        else:
            papers = topic + (' 论文 学术成果' if chinese else ' papers publications')
    return {'overview': topic, 'work': papers,
            'team': topic + (' 研究团队 作者主页' if chinese else ' research groups faculty authors')}


def topic_terms(query, entities):
    """Selection hints from the actual question, excluding explicit entity names and execution-scope chatter."""
    from app.evidence_selection import _terms
    from app.query_rewriting import _SCOPE_META_STRIP
    names = {name for entity in entities for name in [entity.get('name', ''), *entity.get('aliases', [])] if name}
    text = ' '.join(_discovery_text(query))
    text = _SCOPE_META_STRIP.sub(' ', text)
    text = re.sub(
        r'(?:小范围|小规模|先摸底|摸底|初步|快速|简单|轻量级?|精简版?|简要|简明|深度全景|全量|全面深入|系统性|详尽|只看|先看|代表(?:性)?(?:论文|文献))',
        ' ',
        text,
    )
    text = text.casefold()
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(re.escape(name.casefold()), ' ', text)
    text = re.sub(r'研究|调研|分析|领域|方向|相关|团队|布局|近年来|论文|科研|发展|网页|网站|页面|来源', ' ', text)
    stop = {
        'university', 'company', 'laboratory', 'study', 'studies', 'analysis', 'papers', 'paper', 'team',
        'webpages', 'webpage', 'websites', 'website', 'pages', 'page', 'sites', 'site', 'sources', 'survey', 'research',
    }
    return [term for term in _terms(text) if term not in stop and not re.fullmatch(r'\d{1,3}', term)][:40]


def _source_query_focus(source, searches, entities):
    """Use the executed query's vocabulary only as an acquisition hint.

    Search observations must identify a completed plan query. Neither a title
    nor arbitrary page text may supply a new query or an affiliation assertion.
    Provider query rewrites may append scope qualifiers to that same query.
    """
    observations = ((source.get('acquisition') or {}).get('candidate_fusion') or {}).get('observations') or []
    matched = []
    for node in searches:
        query = node.query.strip()
        if not query or not any(isinstance(row, dict) and isinstance(row.get('query'), str)
                and (row['query'].strip() == query or row['query'].strip().startswith(query + ' '))
                for row in observations):
            continue
        matched.extend(topic_terms(query, entities))
    # Discovery boilerplate is not a technical qualifier. In particular, the
    # word arXiv in a query cannot make every arXiv page relevant.
    excluded = {'arxiv', 'publisher', 'publication', 'publications', 'preprint',
                'research', 'faculty', 'author', 'authors', 'and', 'or', 'the',
                'of', 'for', 'in', 'on', 'to', 'with', 'from'}
    return sorted({term for term in matched if term not in excluded})[:80]


def discovery_gap_recoverable(state):
    workflow = state.get('analysis_workflow') or {}
    return bool((state.get('organization_research') or {}).get('research_handoff_policy')
                == 'adrs-complete-evidence-handoff-v2'
        and state.get('status') == 'paused' and workflow.get('status') == 'paused'
        and workflow.get('stop_reason') == 'research_discovery_incomplete'
        and workflow.get('active_phase') == 'discovery'
        and not (state.get('session') or {}).get('discovery_gap_repair')
        and not state.get('pending_approvals') and state.get('dag') and state.get('plan_manifest'))


def prepare_discovery_gap(state, *, remaining_calls, remaining_seconds, allowed_tools):
    """One targeted read pass; keep every old node, receipt and source record."""
    if not discovery_gap_recoverable(state):
        raise ValueError('discovery_gap_recovery_unavailable')
    from app.graph.state import deserialize_dag, serialize_dag
    restored = deepcopy(state)
    prior = (restored.get('plan_manifest') or {}).get('source_reads') or []
    scope_contract = (restored.get('query_understanding') or {}).get('scope_contract') or {}
    repair_cap = (
        max(12, min(40, int(scope_contract.get('target_fetched_pages') or 24) // 2))
        if scope_contract.get('tier') == 'deep_web' else 12
    )
    restored['session'] = {**restored.get('session', {}), 'discovery_gap_repair': {
        'reason': 'retained_work_leads_not_acquired', 'max_sources': repair_cap,
        'prior_read_nodes': [row['node_id'] for row in prior],
        'root_budget_changed': False}}
    dag, manifest, rows = extend_reads(restored, deserialize_dag(restored['dag']),
        remaining_calls=remaining_calls, remaining_seconds=remaining_seconds, allowed_tools=allowed_tools)
    if not rows:
        raise ValueError('discovery_gap_has_no_admissible_work_leads')
    restored.update(dag=serialize_dag(dag), plan_manifest=manifest,
        plan_history=[*(restored.get('plan_history') or []), deepcopy(manifest)])
    # The old extraction remains available as provenance. New evidence changes
    # the analysis binding; it must not silently reuse an old identity decision.
    restored['session']['discovery_gap_repair']['analysis_binding_before'] = (
        restored.get('analysis_workflow') or {}).get('binding')
    return restored


def anchor_plan(dag, query, strategy, configuration, *, adjustments=None, public_context=False):
    """Keep the original topic in open organization discovery; never reset nodes."""
    followup = (strategy or {}).get('source_followup') or {}
    if (followup.get('version') not in FOCUSED_VERSIONS or
            strategy.get('investigation') != 'organization_and_work' or
            ((configuration or {}).get('corpus') or {}).get('collection_mode') == 'seeds_only'):
        return dag
    dag = dag.model_copy(deep=True)
    known = {node.node_id:node for node in dag.nodes}
    if len(known) != len(dag.nodes) or any(edge.from_node not in known or edge.to_node not in known for edge in dag.edges):
        return dag  # The original compiler owns invalid-plan rejection/fallback.
    for edge in dag.edges:
        if edge.from_node not in known[edge.to_node].depends_on:
            known[edge.to_node].depends_on.append(edge.from_node)
    from app.planning_control import PlanningError
    try:
        dependency_batches(dag.nodes)
    except PlanningError:
        return dag
    # A model can exceed its requested initial discovery breadth. For ordinary
    # static searches, keep one original, one work and one team question before
    # following sources. Conditional or evidence-bound searches stay intact.
    searches = [node for node in dag.nodes if node.node_type == 'search']
    focused_queries = followup.get('discovery_queries') if public_context else None
    from app.channels.catalog import route_query
    if any(route_query(node.query)[:2] != ('web', 'search') or
           node.query.partition(':')[0].strip().lower() == 'web' for node in searches):
        return dag  # Keep a selected channel or direct read intact.
    search_limit = max(1, min(16, int(followup.get('initial_search_limit') or 3)))
    wide_web = bool(followup.get('wide_web_enabled')) or followup.get('scope_tier') in ('comprehensive', 'deep_web')
    simple = (not wide_web and search_limit <= 3 and
              len(((configuration or {}).get('scope') or {}).get('entities', [])) <= 1 and
              all(node.condition == 'always' and not node.evidence_ids for node in searches) and
              all(set(node.depends_on) <= {item.node_id for item in searches} for node in searches) and
              not any(edge.condition or edge.edge_type == 'conditional' for edge in dag.edges))
    if simple:
        from app.evidence_selection import _terms
        focus = set(followup.get('topic_terms') or [])
        original = next((node for node in searches if node.query.strip() == query.strip()), None)
        overview = (focused_queries or {}).get('overview', query)
        original = original or PlanNode(node_id='discover_'+identity({'query':overview})[:20],
                                       node_type='search',query=overview,parallel=True,max_retries=2)
        original.query = overview
        selected = [original]
        target = followup.get('query_target') if focused_queries else None
        roles = [('work', r'papers?|publication|preprint|arxiv|publisher|论文|成果|出版')]
        if search_limit >= 3:
            roles.append(('team', r'team|faculty|author|laborator|团队|作者|师资|实验室'))
        for role, pattern in roles[:max(0, search_limit - 1)]:
            candidates = [node for node in searches if node not in selected and re.search(pattern,node.query,re.I)
                          and (not target or node.query == focused_queries.get(role))
                          and (not focused_queries or query.strip() not in node.query and
                               _discovery_text(node.query) == [node.query.strip()])]
            chosen = max(candidates, key=lambda node: (
                bool(followup.get('version') in PRIMARY_VERSIONS and role == 'work' and
                     re.search(r'[\u3400-\u9fff]',query) and not re.search(r'[\u3400-\u9fff]',node.query)),
                bool(followup.get('version')==TRANSPORT_VERSION and role=='work' and
                     re.search(r'\bpapers?\b|preprint|arxiv|publisher|论文|成果|出版',node.query,re.I)),
                len(focus & set(_terms(node.query))),
                bool(re.search(r'[\u3400-\u9fff]',query)) and not bool(re.search(r'[\u3400-\u9fff]',node.query))
            ),default=None)
            if chosen is None:
                text = (focused_queries or {}).get(role) or query + (
                    ' 论文 publications research papers' if role == 'work' else ' 研究团队 作者主页')
                chosen = PlanNode(node_id='discover_'+identity({'query':text})[:20],node_type='search',
                                  query=text,parallel=True,max_retries=2)
            selected.append(chosen)
        selected_ids = {node.node_id for node in selected}
        removed = {node.node_id for node in searches} - selected_ids
        for node in selected:
            node.depends_on = []
        retained = [node for node in dag.nodes if node.node_type != 'search']
        for node in retained:
            if removed & set(node.depends_on):
                node.depends_on = list(dict.fromkeys([item for item in node.depends_on if item not in removed] +
                                                    [item.node_id for item in selected]))
        dag.nodes = selected + retained
        # Retain explicit edges among retained non-search nodes. Dependencies
        # on omitted static searches now point to the selected discovery batch.
        dag.edges = [edge for edge in dag.edges if edge.from_node not in removed and
                     edge.to_node not in removed and edge.to_node not in selected_ids]
        if adjustments is not None:
            adjustments.append({'reason':'initial_discovery_then_source_reading',
                'search_limit':search_limit,'selected_queries':[node.query for node in selected],
                'omitted_initial_queries':[node.query for node in searches if node.node_id in removed],
                'root_budget_changed':False})
        return dag
    queries = [focused_queries['overview'], focused_queries['work']] if focused_queries else [
        query, query + ' 论文 publications research papers']
    existing = {node.query.strip().casefold() for node in dag.nodes if node.node_type == 'search'}
    added = []
    for text in queries:
        if text.strip().casefold() in existing:
            continue
        node_id = 'discover_' + identity({'query': text})[:20]
        if any(node.node_id == node_id for node in dag.nodes):
            continue
        added.append(PlanNode(node_id=node_id, node_type='search', query=text,
                              depends_on=[], parallel=True, max_retries=2))
    dag.nodes = added + dag.nodes
    for node in dag.nodes:
        if node.node_type == 'analyst':
            node.depends_on += [item.node_id for item in added]
    return dag


def extend_reads(state, dag, *, remaining_calls, remaining_seconds, allowed_tools, public_work=None):
    manifest = state.get('plan_manifest') or {}
    policy = ((state.get('query_understanding') or {}).get('research_strategy') or {}).get('source_followup') or {}
    if policy.get('version') not in {VERSION, *FOCUSED_VERSIONS} or 'browser' not in allowed_tools or not manifest:
        return dag, manifest, []
    focused = policy.get('version') in FOCUSED_VERSIONS
    primary = policy.get('version') in PRIMARY_VERSIONS
    representations = policy.get('version') in {REPRESENTATION_VERSION,TRANSPORT_VERSION}
    transport = policy.get('version') == TRANSPORT_VERSION
    topical_documents = policy.get('linked_document_gate') == 'direct_topic_or_same_work_v1'
    diverse = transport and policy.get('work_selection')=='distinct_primary_works_v1'
    expanded=transport and policy.get('collection_capacity_policy')=='primary_work_capacity_v1'
    config = state.get('organization_research') or {}
    import app.public_work_supplement as _pws
    public_work_enabled = getattr(
        _pws,
        'enabled',
        lambda cfg: bool((cfg or {}).get('public_work_supplement_policy') == getattr(_pws, 'POLICY', None)),
    )
    if public_work is not None and not public_work_enabled(config):
        return dag,manifest,[]
    if public_work is None and ((state.get('analysis_workflow') or {}).get('public_work_reads') or {}).get('pending'):
        return dag,manifest,[]
    if (config.get('corpus') or {}).get('collection_mode') == 'seeds_only':
        return dag, manifest, []
    # Accept the whole discovery batch before changing its handoff version.
    if any(node.node_type == 'search' and node.status in {StepStatus.PENDING, StepStatus.RUNNING}
           for node in dag.nodes):
        return dag, manifest, []
    if remaining_seconds < 5 or remaining_calls < 1:
        return dag, manifest, []
    from app.evidence_selection import _terms, matches_query_terms
    from app.organization_corpus import admit_corpus_request
    from app.external_evidence import request_url_identity, PUBLIC_TRANSPORTS
    from app.data_governance import source_observation, authorize_network, network_context, sensitive_url
    from app.channels.models import ChannelError
    from app.research_source_adjustments import excluded_source_urls

    previous = manifest.get('source_reads') or []
    previous_by_node = {row['node_id']: row for row in previous}
    # Let the current parents yield their links before spending the next slots
    # on another first-level batch. Pending failures keep their existing retries.
    if focused and any(node.node_id in previous_by_node and (
            node.status in {StepStatus.PENDING, StepStatus.RUNNING} or
            node.status == StepStatus.FAILED and not node.terminal_failure and node.retry_count < node.max_retries)
            for node in dag.nodes):
        return dag, manifest, []
    past_read_nodes={row['node_id'] for row in (state.get('accepted_tool_operations') or {}).values()
                     if str(row.get('node_id','')).startswith('read_')}
    plan_policy = PlanningPolicy.model_validate(state.get('planning_policy') or {})
    consumed_nodes=past_read_nodes | previous_by_node.keys()
    scope_contract = (state.get('query_understanding') or {}).get('scope_contract') or {}
    tier = scope_contract.get('tier') or policy.get('scope_tier') or 'standard'
    wide_web = bool(policy.get('wide_web_enabled')) or tier in ('comprehensive', 'deep_web')
    target_fetched = policy.get('target_fetched_pages') or scope_contract.get('target_fetched_pages')
    configured_max = int(policy.get('max_sources', scope_contract.get('max_sources', 12)))
    if tier == 'deep_web' and isinstance(target_fetched, int):
        configured_max = max(configured_max, target_fetched)
    target_works = policy.get('target_works') or scope_contract.get('target_works')
    if isinstance(target_works, dict) and isinstance(target_works.get('max_works'), int) and tier == 'pilot':
        configured_max = min(configured_max, max(1, target_works['max_works']))
    if tier == 'deep_web':
        source_ceiling = 200
    elif tier == 'comprehensive' and (wide_web or expanded):
        source_ceiling = 120
    else:
        source_ceiling = 24 if expanded else 12
    available_sources = max(0, min(source_ceiling, max(1, configured_max)) - len(consumed_nodes))
    supplement = (state.get('session') or {}).get('discussion_acquisition')
    if supplement:
        available_sources = min(supplement['max_reads'], max(0, source_ceiling - len(consumed_nodes)))
    repair = (state.get('session') or {}).get('discovery_gap_repair') or {}
    # For an already broad public crawl, optional reads should finish a
    # concrete work, not launch another traversal through a topic page.
    telemetry = state.get('crawl_telemetry') or {}
    broad = bool(transport and wide_web and not config and not supplement and not repair
                 and public_work is None and isinstance(target_fetched, int) and target_fetched > 120
                 and (state.get('discovered_urls_count') or telemetry.get('discovered_total') or 0) >= 1000
                 and (state.get('fetched_pages_count') or telemetry.get('fetched_total') or 0) * 5 >= 4 * target_fetched)
    if broad:
        from collections import Counter
        from app.web_focus import source_site
        site_counts = Counter()
        counted_urls = set()
        site_limit = int(policy.get('max_per_domain') or scope_contract.get('max_per_domain') or 10)
    if public_work is None and repair and config.get('research_handoff_policy') == 'adrs-complete-evidence-handoff-v2':
        repair_ceiling = 40 if tier == 'deep_web' else 12
        available_sources = max(0, min(repair_ceiling, int(repair.get('max_sources', 0))) -
                                len(consumed_nodes - set(repair.get('prior_read_nodes') or [])))
    if tier == 'deep_web':
        concurrency_hint = int(policy.get('fetch_concurrency') or scope_contract.get('fetch_concurrency') or 20)
        batch_limit = max(6, min(12, concurrency_hint // 2))
    elif tier == 'comprehensive' and wide_web:
        batch_limit = 6
    else:
        batch_limit = 3
    capacity = min(batch_limit, available_sources, max(0, plan_policy.max_plan_nodes - len(dag.nodes)), remaining_calls)
    if capacity <= 0:
        return dag, manifest, []
    depth_ceiling = 4 if tier == 'deep_web' else (3 if focused else 2)
    maximum_depth = min(depth_ceiling, max(1, int(policy.get('max_depth', 2))))
    requested = {request_url_identity(node.query) for node in dag.nodes if node.node_type == 'browser'}
    requested.update(excluded_source_urls(state))
    if public_work is not None:
        from app.public_work_supplement import exact_read
        target = exact_read(state,dag,public_work['output'],public_work['source_ids'])
        if not target or state.get('pending_approvals') or (state.get('budget_state') or {}).get('hard_stop_reason'):
            return dag,manifest,[]
        key = request_url_identity(target['url'])
        depth = previous_by_node.get(target['parent_node_id'],{}).get('depth',0) + 1
        if depth > maximum_depth or key in requested or 'read_'+identity({'url':key})[:20] in past_read_nodes:
            return dag,manifest,[]
        try:
            admit_corpus_request(target['url'],config)
            authorize_network(target['url'],network_context(state),operation='read')
        except (ChannelError, ValueError):
            return dag,manifest,[]
        row = {**target,'depends_on':[target['parent_node_id']],'depth':depth,'label':'',
               'public_work_read':target,'source_role':'work'}
        return _append_reads(state,dag,[row],policy,remaining_seconds)
    browser_nodes = {request_url_identity(node.query): node for node in dag.nodes
                     if node.node_type == 'browser' and node.status == StepStatus.DONE}
    completed_searches = [node for node in dag.nodes if node.node_type == 'search' and node.status == StepStatus.DONE]
    if supplement:
        completed_searches = [node for node in completed_searches if node.node_id == supplement.get('search_node_id')]
        if not completed_searches:
            return dag, manifest, []
        lead_ids = {eid for op in (state.get('accepted_tool_operations') or {}).values()
                    if op.get('node_id') == supplement['search_node_id'] for eid in op.get('evidence_ids', [])}
    searches = [node.node_id for node in completed_searches]
    terms = set(_terms(state['user_query']))
    base_focus = set(policy.get('topic_terms') or []) if focused else set()
    if supplement:
        base_focus.update(_terms(completed_searches[0].query))
    entity_rows = ((config.get('scope') or {}).get('entities') or [])
    if not entity_rows and policy.get('query_target'):
        entity_rows = [{'name': policy['query_target']}]
    discovery_queries = policy.get('discovery_queries') or {}
    native_focus = set(topic_terms(' '.join(discovery_queries.get(key, '') for key in ('overview', 'work')), entity_rows))
    native_focus.difference_update({'公开', '学术', '成果', 'public', 'publication', 'publications'})
    query_handoff = config.get('research_handoff_policy') == 'adrs-complete-evidence-handoff-v2'
    official_hosts = {urlsplit(url).hostname.removeprefix('www.') for entity in (config.get('scope') or {}).get('entities', [])
                      for url in entity.get('source_urls', []) if urlsplit(url).hostname}
    context = network_context(state)
    acquired_work_hints=set()
    target_names=[]
    if diverse:
        # Identifier grouping is only an acquisition priority. It never merges
        # publication versions, dates, authors, evidence or statistics.
        for source in state.get('collected_evidence') or []:
            meta=source.get('acquisition') or {}
            hint=_arxiv_document(source.get('source_url') or '')
            if (hint and meta.get('coverage')=='full_text' and source.get('content')
                    and source.get('source_backend') in PUBLIC_TRANSPORTS
                    and source_observation(source)['data_class']=='public'):
                acquired_work_hints.add(hint[0])
        target_names=[name for entity in (config.get('scope') or {}).get('entities',[])
            for name in [entity.get('name'),*(entity.get('aliases') or [])] if isinstance(name,str) and name.strip()]
        from app.organization_identity import official_title_claims
        target_names += [row['alias'] for row in official_title_claims(config,state.get('collected_evidence') or [])]
        target_names=list(dict.fromkeys(target_names))[:80]
    def rank(candidate, host_count=0):
        is_work = candidate.get('source_role') == 'work'
        return (
            bool(diverse and candidate.get('identity_language_entrance')),
            bool(expanded and is_work and candidate.get('explicit_full_text_link')),
            bool(diverse and is_work and candidate.get('target_name_hints')),
            candidate.get('source_priority', 0),
            bool(candidate.get('named_domain_matches')),
            candidate['score'] - 2 * host_count,
        )

    candidates = {}
    for source in state.get('collected_evidence') or []:
        if supplement and source.get('evidence_id') not in lead_ids:
            continue
        focus = set(base_focus)
        if source_observation(source)['data_class'] != 'public':
            continue
        meta = source.get('acquisition') or {}
        source_url = source.get('source_url') or ''
        if broad and meta.get('coverage') == 'full_text' and source_url:
            original = request_url_identity(source_url)
            if original not in counted_urls:
                counted_urls.add(original)
                requested.add(original)
                site_counts[source_site(urlsplit(source_url).hostname or '')] += 1
        origin = browser_nodes.get(request_url_identity(source_url))
        discovery = meta.get('coverage') == 'discovery_only'
        if transport and not discovery and source.get('source_backend') in PUBLIC_TRANSPORTS:
            # Redirect provenance comes from this acquisition, not a guessed DOI
            # conversion or a cross-task alias. A final URL alone is insufficient.
            try:
                if request_url_identity(meta.get('final_url',''))==request_url_identity(source_url):
                    origin=origin or browser_nodes.get(request_url_identity(meta.get('requested_url','')))
            except (ValueError,TypeError):pass
            if origin:requested.add(request_url_identity(source_url))
        parent = previous_by_node.get(origin.node_id, {}) if origin else {}
        translated = parent.get('publication_terms') or ()
        if discovery and source.get('source_backend') == 'openalex':
            from app.channels.openalex import institution_publication_terms
            translated = institution_publication_terms(discovery_queries.get('work', ''))
        focus.update(translated)
        document_focus = native_focus.union(translated)
        if query_handoff:
            if discovery:
                entities = [*((config.get('scope') or {}).get('entities') or []),
                            {'name': '', 'aliases': target_names}]
                focus.update(_source_query_focus(source, completed_searches, entities))
            elif origin:
                focus.update(parent.get('selection_topic_terms') or [])
        if discovery:
            if not searches:
                continue
            links = [{'url': source_url, 'label': source.get('source_title', '')}]
            parents, depth = searches, 1
        elif origin:
            parents, depth = [origin.node_id], parent.get('depth', 0) + 1
            links = list((meta.get('research_link_records') if focused else None) or meta.get('public_link_records') or [])
            if not links:
                links = [{'url': url, 'label': ''} for url in meta.get('public_links', [])]
            if representations:
                # A long reference list can fill the ranked research-link view
                # before a page-header download. Its literal original-order
                # record is still retained separately; do not discard it.
                entrances=[row for row in (meta.get('public_link_records') or [])[:200]
                    if isinstance(row,dict) and isinstance(row.get('url'),str)
                    and _same_arxiv_document(source_url,row['url'])]
                links=[*entrances,*links]
            documents = [*meta.get('pdf_links', []), *(meta.get('document_links', []) if focused else [])]
            links += [{'url': url, 'label': '' if topical_documents else source.get('source_title', ''), 'pdf': True}
                      for url in documents]
        else:
            continue
        if depth > maximum_depth or broad and depth > 2:
            continue
        source_text = (source.get('source_title', '') + ' ' + source.get('content', '')[:3000]).casefold()
        source_terms = set(_terms(source_text))
        query_terms = terms | focus if query_handoff or translated else terms
        specific = {term for term in focus if re.search(r'[a-z0-9]', term)} if primary else set()
        domain_terms = {term for term in specific if len(term) >= 3 and term != 'www'} if transport else set()
        for link in links[:300]:
            url = link.get('url') if isinstance(link, dict) else None
            if not isinstance(url, str) or len(url) > 2048 or sensitive_url(url):
                continue
            if representations and _sharing_action(url):
                continue
            work_hint=_arxiv_document(url) if diverse else None
            if work_hint and work_hint[0] in acquired_work_hints:
                continue
            label = str(link.get('label') or '')
            from app.organization_identity import language_link, secure_language_url
            try:host = urlsplit(url).hostname or ''
            except ValueError:continue
            identity_language = bool(policy.get('entity_identity') == 'official-language-v1' and
                not discovery and any(host == item or host.endswith('.' + item) for item in official_hosts)
                and language_link(label) and any(
                    request_url_identity(source_url) == request_url_identity(str(seed))
                    for entity in (config.get('scope') or {}).get('entities', [])
                    for seed in entity.get('source_urls', [])))
            source_link_url = url
            if identity_language and policy.get('identity_transport') == 'https_same_target_v1':
                url = secure_language_url(url)
            key = request_url_identity(url)
            if key in requested or 'read_'+identity({'url':key})[:20] in past_read_nodes:
                continue
            try:
                admit_corpus_request(url, config or None)
                authorize_network(url, context, operation='read')
            except (ChannelError, ValueError):
                continue
            description = (url + ' ' + label + (' ' + source_text if discovery else '')).casefold()
            # Domain labels can match an organization named in the query.
            # This is a relevance cue, not confirmation of source ownership.
            domain_hits = domain_terms.intersection(host.casefold().split('.')[:-1])
            description_terms = set(_terms(description))
            # Search admits "AI-based" as a match for "AI". Carry the same
            # whole-word test into the read queue for paper titles. Keep the
            # original URL, title, scope and full-text checks.
            if discovery and (translated or source.get('source_backend') == 'crossref' and host.casefold() == 'doi.org'):
                description_terms.update(term for term in specific if matches_query_terms(label, [term]))
            hits = query_terms & description_terms
            official = any(host == item or host.endswith('.' + item) for item in official_hosts)
            academic = bool(re.search(r'research|publication|faculty|people|laborator|\.pdf(?:$|\?)|科研|学术|师资|论文|团队', description))
            # Inspect the actual href before the lexical gate. Numeric paper
            # URLs and labels such as "Read PDF" need their parent's context.
            target_path=urlsplit(url).path if representations else url
            pdf_url = bool(re.search(r'\.pdf(?:$|[?#])|/(?:pdf|epdf)/',target_path,re.I))
            primary_landing = bool(re.search(r'/(?:abs|doi|html)/',target_path,re.I) or transport and
                host.casefold() in {'doi.org','www.doi.org','dx.doi.org'} and
                re.match(r'^/10\.\d{4,9}/\S+',target_path,re.I))
            explicit_document = (link.get('pdf') or focused and link.get('kind') == 'full_text' or
                                 primary and (pdf_url or primary_landing))
            if not hits and not domain_hits and not identity_language and not (official and academic) and not (explicit_document and query_terms & source_terms):
                continue
            score = len(hits) + 2 * official + 2 * academic + 3 * bool(link.get('pdf'))
            signals = {}
            if focused:
                # Entity matches and domain reputation cannot replace the topic.
                direct_hits = focus & set(_terms(url + ' ' + label))
                topic_hits = focus & description_terms
                pdf = bool(link.get('pdf') or link.get('kind') == 'full_text' or
                           re.search(r'\.pdf(?:$|[?#])|/(?:pdf|epdf)/', target_path, re.I))
                same_document=bool(representations and not discovery and _same_arxiv_document(source_url,url))
                download_label=bool(representations and not discovery and pdf and (
                    link.get('kind')=='full_text' or link.get('navigation') and re.fullmatch(
                        r'\s*(?:(?:(?:view|download|read)\s+)?(?:pdf|full[ -]?text|(?:full\s+)?paper)|(?:下载)?(?:PDF|全文))\s*',label,re.I)))
                representation_link=bool(same_document or download_label)
                work = bool(pdf or primary and primary_landing or re.search(
                    r'\bpaper\b|publication|/abs/|/doi/|full.?text|论文|研究成果|出版', url + ' ' + label, re.I))
                inherited = bool(not discovery and (pdf or primary and primary_landing) and focus & source_terms)
                native_document_hit = False
                if topical_documents and work and focus:
                    document_terms = document_focus or focus - {'公开', '学术', '成果', 'public', 'publication', 'publications'}
                    parent_title_terms = set(_terms(source.get('source_title', '') + ' ' + source_url))
                    compatible_download = download_label and bool(document_terms & parent_title_terms)
                    link_terms = description_terms if discovery else set(_terms(url + ' ' + label))
                    if document_terms and not (document_terms & link_terms or same_document or compatible_download):
                        continue
                    inherited = inherited and bool(same_document or compatible_download)
                    native_document_hit = any(not term.isascii() for term in document_terms & (
                        link_terms | (parent_title_terms if inherited else set())))
                relevant = bool(topic_hits or inherited or not focus and hits)
                # Navigation can be useful as an entrance; it cannot outrank
                # actual article links just by repeating the topic in a menu.
                role = 'work' if relevant and work and (not link.get('navigation') or representation_link) else 'topic' if relevant or domain_hits else 'identity'
                if primary:
                    specific_tokens=topic_hits | (source_terms if inherited else set())
                    specific_hit=native_document_hit or any(term in specific_tokens or term+'s' in specific_tokens for term in specific)
                    # A generic service mention in a journal shell must not
                    # outrank a page matching the distinctive technical term.
                    if role=='work' and specific and not specific_hit:
                        role='topic'
                    if policy.get('topic_gate')=='distinctive_literal_v1' and specific and not specific_hit and not domain_hits:
                        role='identity'
                if role == 'identity' and not (identity_language or official and academic):
                    continue
                if broad and not (role == 'work' and (
                        discovery and direct_hits or
                        not discovery and pdf and representation_link and
                        (same_document or parent.get('source_role') == 'work' or not parent))):
                    continue
                score = (16 * (role == 'work') + 6 * (role == 'topic') +
                         4 * len(direct_hits) + 2 * len(topic_hits) +
                         4 * pdf + int(official) + 2 * (not discovery and role == 'work'))
                signals = {'source_role': role, 'topic_terms': sorted(topic_hits),
                           'direct_topic_terms': sorted(direct_hits), 'explicit_full_text_link': pdf,
                           'parent_topic_used': inherited,
                           'selection_basis': 'question_topic_and_source_role_not_affiliation_or_support'}
                if domain_hits:
                    signals['named_domain_matches'] = sorted(domain_hits)
                if query_handoff:
                    signals['selection_topic_terms'] = sorted(focus)
                if translated:
                    signals['publication_terms'] = list(translated)
                if primary:
                    signals.update(source_priority=4 if identity_language else 3 if role=='work' and pdf else
                        2 if role=='work' and primary_landing else
                        1 if role=='work' or role=='topic' and official and academic else
                        0 if role=='topic' else -1,
                        primary_link_inherited=bool(inherited and primary_landing),
                        identity_language_entrance=identity_language,
                        source_link_url=source_link_url,
                        transport_upgrade='https_same_target_v1' if url != source_link_url else None,
                        selection_basis='explicit_fulltext_then_primary_landing_then_target_entrance_then_topic')
                    if representations:
                        signals.update(same_document_representation=same_document,explicit_primary_download=download_label,
                            source_priority=6 if identity_language else 5 if role=='work' and representation_link and pdf else
                                4 if role=='work' and same_document else signals['source_priority'],
                            selection_basis='same_document_or_primary_download_before_cited_documents_then_topic')
            candidate = {'url': url, 'evidence_id': source['evidence_id'], 'depends_on': parents,
                         'depth': depth, 'score': score, 'host': host, 'label': label[:240], **signals}
            if diverse:
                name_text=description if discovery else description+' '+source_text
                mentions=[name for name in target_names if re.search(
                    r'\s+'.join(re.escape(word) for word in name.split()),name_text,re.I)]
                if expanded and not discovery and origin and (
                        signals.get('same_document_representation') or signals.get('explicit_primary_download')):
                    mentions=list(dict.fromkeys([*mentions,*(parent.get('target_name_hints') or [])]))
                candidate.update(work_hint_id=work_hint[0] if work_hint else None,
                    target_name_hints=mentions[:8],work_selection='distinct_primary_works_v1')
            if transport and not discovery and origin:
                candidate.update(parent_requested_url=origin.query,parent_final_url=source_url)
            previous_candidate = candidates.get(key)
            # Keep the stronger provenance before comparing this URL to other reads.
            if previous_candidate is None or (rank(candidate) > rank(previous_candidate) if transport
                                              else score > previous_candidate['score']):
                candidates[key] = candidate
    if transport:
        # Discovery rows can precede their acquired redirected version in the
        # ledger. Remove any candidate now known to be already read this task.
        candidates={key:row for key,row in candidates.items() if key not in requested}
    if repair:
        candidates = {key: row for key, row in candidates.items() if row.get('source_role') == 'work'}
    chosen, hosts, chosen_work_hints = [], {}, set()
    identity_count = sum(row.get('source_role') == 'identity' for row in previous)
    while candidates and len(chosen) < capacity:
        key = max(candidates, key=lambda key: rank(candidates[key], hosts.get(candidates[key]['host'], 0)))
        row = candidates.pop(key)
        if broad:
            site = source_site(row['host'])
            limit = min(10, site_limit) if site == 'arxiv.org' else site_limit
            if site_counts[site] >= limit:
                continue
        if diverse and row.get('work_hint_id'):
            if row['work_hint_id'] in chosen_work_hints:continue
            chosen_work_hints.add(row['work_hint_id'])
        if focused and row['source_role'] == 'identity':
            if identity_count >= 4:
                continue
            identity_count += 1
        hosts[row['host']] = hosts.get(row['host'], 0) + 1
        if broad:
            site_counts[site] += 1
        chosen.append(row)
    if not chosen:
        return dag, manifest, []
    return _append_reads(state,dag,chosen,policy,remaining_seconds)


def _append_reads(state,dag,chosen,policy,remaining_seconds):
    from app.external_evidence import request_url_identity
    from app.graph.state import serialize_dag
    from app.planning_control import retained_material_by_node
    from app.research_perspectives import perspective_manifest

    manifest = state['plan_manifest']
    previous = manifest.get('source_reads') or []
    perspectives = perspective_manifest(dag) if dag.perspectives else []
    retained = retained_material_by_node({**state, 'dag': serialize_dag(dag)}) if perspectives else {}
    dag = dag.model_copy(deep=True)
    rows = []
    for row in chosen:
        node_id = 'read_' + identity({'url': request_url_identity(row['url'])})[:20]
        if any(node.node_id == node_id for node in dag.nodes):
            continue
        # Discovery waits on the entire search batch. Only a parent with an
        # accepted receipt for this specific lead can pass on its questions.
        parents = {key for key in row['depends_on'] if row['evidence_id'] in retained.get(key, ())}
        perspective_ids = [item['perspective_id'] for item in perspectives
                           if parents.intersection(item['node_ids'])]
        node = PlanNode(node_id=node_id, node_type='browser', query=row['url'],
                        depends_on=row['depends_on'], parallel=True, perspective_ids=perspective_ids,
                        timeout_seconds=max(1, min(90, int(remaining_seconds))), max_retries=0 if row.get('public_work_read') else 2)
        dag.nodes.append(node)
        rows.append({'node_id': node_id, 'node_type': 'browser', 'query': row['url'],
                     **({'perspective_ids': perspective_ids} if perspective_ids else {}),
                     'depends_on': row['depends_on'], 'parallel': True, 'condition': 'always',
                     'status': 'pending', 'purpose': '补读已纳入作品同版本原文' if row.get('public_work_read') else '从已保留线索读取正文',
                     'discovery_basis': {'evidence_id': row['evidence_id'],
                         'url': row.get('source_link_url',row['url']), 'read_url': row['url'], 'label': row['label']},
                     'depth': row['depth'], **{key: row[key] for key in ('public_work_read',
                         'source_role', 'topic_terms', 'direct_topic_terms', 'explicit_full_text_link',
                         'parent_topic_used', 'selection_basis','source_priority','primary_link_inherited',
                         'identity_language_entrance','source_link_url','transport_upgrade',
                         'parent_requested_url','parent_final_url','work_hint_id','target_name_hints',
                         'work_selection','selection_topic_terms','publication_terms','named_domain_matches') if key in row}})
    if not rows:
        return dag, manifest, []
    for node in dag.nodes:
        if node.node_type == 'analyst':
            node.depends_on += [row['node_id'] for row in rows]
    dag.edges = [PlanEdge(from_node=dependency, to_node=node.node_id)
                 for node in dag.nodes for dependency in node.depends_on]
    updated = deepcopy(manifest)
    updated.update(parent_plan_version=manifest['plan_version'], revision=int(manifest.get('revision', 0)) + 1,
                   reason='retained_discovery_requires_source_read', source_read_version=policy['version'],
                   source_reads=[*previous, *rows], dependency_batches=dependency_batches(dag.nodes))
    existing = {node.node_id: node for node in dag.nodes}
    updated['steps'] = [{**row, 'depends_on': list(existing[row['node_id']].depends_on)}
                        for row in manifest.get('steps', [])] + rows
    if perspectives:
        updated['perspectives'] = perspective_manifest(dag)
    if any(row.get('public_work_read') for row in rows):updated['reason']='accepted_work_missing_fulltext_fields'
    updated['adjustments'] = [{'reason': 'read_versioned_pdf_for_missing_fields' if rows[0].get('public_work_read') else 'read_retained_public_sources_before_analysis',
                              'node_ids': [row['node_id'] for row in rows], 'extra_model_calls': 0,
                              'root_budget_changed': False}]
    updated.pop('plan_version', None)
    updated['plan_version'] = identity(updated)
    return dag, updated, rows
