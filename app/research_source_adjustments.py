"""Apply an owner's source choices to a saved acquisition checkpoint."""
from copy import deepcopy

from app.channels.models import ChannelError
from app.data_governance import authorize_network, network_context, sensitive_url, source_observation
from app.evidence_ingestion import reconcile_evidence_ledger
from app.external_evidence import request_url_identity
from app.graph.state import PlanEdge, PlanNode, StepStatus, deserialize_dag, serialize_dag
from app.organization_corpus import admit_corpus_request
from app.planning_control import PlanningPolicy, dependency_batches, policy_from_scope
from app.query_understanding import identity


def source_adjustments_available(state):
    from app.discovery_handoff import discovery_gap_recoverable
    root = state.get('session') or {}
    user_pause = (state.get('runtime_status') == 'user_paused'
        and root.get('user_resume_node') in {'dag_executor', 'dag_aggregator', 'analyst'})
    return bool(state.get('status') == 'paused' and state.get('dag') and state.get('plan_manifest')
        and not state.get('pending_approvals') and (user_pause or discovery_gap_recoverable(state))
        and not (state.get('analysis_workflow') or {}).get('completed') and not state.get('analysis'))


def _discussion_capacity(state, calls, seconds, tools):
    """Owner-requested reads may exceed a discovery target, never the owner's source ceiling."""
    from app.discovery_handoff import FOCUSED_VERSIONS
    from app.evidence_selection import _read_pages
    from app.data_governance import effective_context

    root = state.get('session') or {}
    understanding = state.get('query_understanding') or {}
    if (state.get('organization_research') or state.get('pending_approvals') or not state.get('dag')
            or not state.get('plan_manifest') or not root.get('owner_id') or 'browser' not in tools
            or (state.get('budget_state') or {}).get('hard_stop_reason')
            or calls < 1 or seconds < 5 or effective_context(state).get('data_class') != 'public'):
        return {}
    nodes = policy_from_scope(state.get('planning_policy'), understanding).max_plan_nodes - len(state['dag']['nodes'])
    if nodes < 1:
        return {}
    caps = [int(value) for value in (state.get('explicit_source_cap'),
            (understanding.get('external_evidence') or {}).get('explicit_source_cap')) if value is not None]
    remaining = min(caps) - len(_read_pages(state.get('collected_evidence') or [])[0]) if caps else 5
    if remaining < 1:
        return {}
    limits = {'sources': min(5, remaining, calls, nodes)}
    followup = (understanding.get('research_strategy') or {}).get('source_followup') or {}
    if ('search' in tools and calls >= 2 and seconds > 15 and nodes >= 2
            and followup.get('version') in FOCUSED_VERSIONS
            and (not root.get('channels') or 'web' in root['channels'])):
        limits['search'] = min(3, remaining, calls - 1, nodes - 1)
    return limits


def discussion_acquisition_actions(state) -> list[str]:
    from app.graph.compiler import _channel_budget, _effective_tool_allowlist
    if not (state.get('dag') or {}).get('nodes') or not state.get('plan_manifest'):
        return []
    calls, seconds = _channel_budget(state, [])
    tools = _effective_tool_allowlist(state, state.get('guardrail_decision') or {})
    return list(_discussion_capacity(state, calls, seconds, tools))


def apply_discussion_acquisition(state, *, discussion_id, execution_id, add_urls, search_query,
                                 remaining_calls, remaining_seconds, allowed_tools):
    from app.channels.catalog import route_query
    from app.evidence_discussion import validate_discussion

    question = validate_discussion(state, discussion_id, execution_id)
    action = 'search' if search_query else 'sources'
    capacity = _discussion_capacity(state, remaining_calls, remaining_seconds, allowed_tools).get(action, 0)
    if not capacity or bool(search_query) == bool(add_urls) or len(add_urls) > capacity:
        raise ValueError('source_adjustment_limit')
    if search_query:
        search_query = search_query.strip()
        if (route_query(search_query) != ('web', 'search', search_query) or '://' in search_query
                or len(search_query.splitlines()) != 1):
            raise ChannelError('source_out_of_scope')
        authorize_network(search_query, network_context(state), operation='search')
    elif any(sensitive_url(url.strip()) for url in add_urls):
        raise ChannelError('domain_blocked')
    adjustment = _schedule_adjustments(state, add_urls=add_urls, exclude_ids=[], remaining_calls=remaining_calls,
        remaining_seconds=remaining_seconds, allowed_tools=allowed_tools, search_query=search_query,
        discussion_capacity=capacity)

    root = state['session']
    answer = dict(discussion_id=discussion_id, execution_id=execution_id, action=action,
                  reply=search_query or [url.strip() for url in add_urls],
                  claim_ids=[item['claim_id'] for item in question['items']])
    root['evidence_dialogue'] = [*(root.get('evidence_dialogue') or []), answer][-20:]
    for key in ('report_candidate_resume', 'report_contract_resume', 'audit_resume_mode', 'quality_revision_source',
                'report_continuation_sections', 'report_continuation_frontier', 'reader_revision_mode'):
        root.pop(key, None)
    # The immutable earlier version remains in report history. Only the new input's
    # analysis, citations and audit may be used for the next delivery.
    state.update(analysis_workflow=None, analysis='', verification=None, organization_result=None,
                 retained_synthesis=None, final_report='', citations=[], revision_needed=False)
    review = state['review_status']
    if review.get('report_version_id'):
        review['previous_report_version_id'] = review.pop('report_version_id')
    for key in ('evidence_discussion', 'pause_diagnosis', 'report_binding', 'final_report_audit',
                'report_payload_kind', 'report_sha256', 'audit_status', 'partial_model_response',
                'organization_result', 'output_stage', 'last_error_category', 'blocked', 'reason'):
        review.pop(key, None)
    return adjustment


def _source_key(value):
    try:
        return request_url_identity(value) if isinstance(value, str) else None
    except ValueError:
        return None


def excluded_source_urls(state):
    return set(((state.get('session') or {}).get('source_adjustments') or {}).get('excluded_urls') or [])


def excluded_evidence(evidence, urls):
    return bool(urls and evidence.get('source_type') == 'web' and (
        _source_key(evidence.get('source_url')) in urls or
        _source_key((evidence.get('acquisition') or {}).get('requested_url')) in urls))


def apply_source_adjustments(state, *, add_urls, exclude_ids, remaining_calls, remaining_seconds, allowed_tools):
    if not source_adjustments_available(state):
        raise ValueError('source_adjustment_checkpoint_unavailable')
    return _schedule_adjustments(state, add_urls=add_urls, exclude_ids=exclude_ids, remaining_calls=remaining_calls,
        remaining_seconds=remaining_seconds, allowed_tools=allowed_tools)


def _schedule_adjustments(state, *, add_urls, exclude_ids, remaining_calls, remaining_seconds, allowed_tools,
                          search_query=None, discussion_capacity=None):
    if add_urls and ('browser' not in allowed_tools or remaining_calls < 1 or remaining_seconds < 5):
        raise ValueError('source_adjustment_read_unavailable')
    if ((state.get('organization_research') or {}).get('corpus') or {}).get('collection_mode') == 'rag_corpus' and add_urls:
        raise ChannelError('source_out_of_scope')

    original = state.get('collected_evidence') or []
    by_id = {item['evidence_id']: item for item in original if item.get('source_type') == 'web'
             and source_observation(item)['data_class'] == 'public' and _source_key(item.get('source_url'))}
    if set(exclude_ids) - by_id.keys():
        raise ChannelError('source_adjustment_evidence_not_retained')
    selected = [by_id[item] for item in dict.fromkeys(exclude_ids)]
    prior = (state.get('session') or {}).get('source_adjustments') or {}
    excluded = excluded_source_urls(state) | {_source_key(item['source_url']) for item in selected}
    excluded.update(key for item in selected if (key := _source_key((item.get('acquisition') or {}).get('requested_url'))))
    if len(excluded) > 120:
        raise ValueError('source_adjustment_limit')

    dag = deserialize_dag(state['dag'])
    manifest = deepcopy(state['plan_manifest'])
    context = network_context(state)
    browser = {key: node for node in dag.nodes if node.node_type == 'browser' and (key := _source_key(node.query))}
    new = {}
    already_read = {_source_key(url) for item in original
                    if (item.get('acquisition') or {}).get('coverage') == 'full_text'
                    for url in (item.get('source_url'), item['acquisition'].get('requested_url'),
                                item['acquisition'].get('final_url')) if url} if discussion_capacity else set()
    for value in add_urls:
        url = value.strip()
        admit_corpus_request(url, state.get('organization_research'))
        authorize_network(url, context, operation='read')
        key = request_url_identity(url)
        if discussion_capacity and key in already_read:
            raise ChannelError('source_adjustment_already_attempted')
        if key in excluded:
            raise ChannelError('source_adjustment_conflicting_actions')
        if key not in browser:
            new[key] = url
        elif browser[key].status in {StepStatus.FAILED, StepStatus.SKIPPED}:
            raise ChannelError('source_adjustment_already_attempted')
    if search_query and any(node.node_type == 'search' and node.query.strip().casefold() == search_query.casefold()
                            for node in dag.nodes):
        raise ChannelError('source_adjustment_already_attempted')
    policy = (policy_from_scope(state.get('planning_policy'), state.get('query_understanding')) if discussion_capacity
              else PlanningPolicy.model_validate(state.get('planning_policy') or {}))
    if len(new) + bool(search_query) > min(remaining_calls, policy.max_plan_nodes - len(dag.nodes)):
        raise ValueError('source_adjustment_limit')
    if not selected and not new and not search_query:
        raise ChannelError('source_adjustment_no_change')

    skipped = {node.node_id for key, node in browser.items() if key in excluded and node.status in {
        StepStatus.PENDING, StepStatus.RUNNING, StepStatus.FAILED}}
    for node in dag.nodes:
        if node.node_id in skipped:
            node.status = StepStatus.SKIPPED
            node.last_error_category = 'owner_excluded_source'
    added = [PlanNode(node_id='read_owner_'+identity({'url':key})[:20], node_type='browser', query=url,
        parallel=True, timeout_seconds=max(1, min(90, int(remaining_seconds))), max_retries=1) for key, url in new.items()]
    if search_query:
        added.append(PlanNode(node_id='search_owner_'+identity({'query':search_query.casefold()})[:20],
            node_type='search', query=search_query, parallel=True,
            timeout_seconds=min(60, int(remaining_seconds)), max_retries=1))
    for node in added:
        dag.nodes.append(node)
    for node in dag.nodes:
        if node.node_type == 'analyst':
            node.depends_on.extend(added_node.node_id for added_node in added)
            dag.edges.extend(PlanEdge(from_node=added_node.node_id, to_node=node.node_id) for added_node in added)
    indexed = {node.node_id: node for node in dag.nodes}
    added_steps = [{'node_id': node.node_id, 'node_type': node.node_type, 'query': node.query, 'depends_on': [],
        'parallel': True, 'condition': 'always', 'status': 'pending',
        'purpose': '根据你的回复检索原文' if search_query else '读取你补充的公开资料'} for node in added]
    previous_version = manifest.pop('plan_version')
    manifest.update(parent_plan_version=previous_version, revision=int(manifest.get('revision') or 0)+1,
        reason='owner_sources_adjusted', dependency_batches=dependency_batches(dag.nodes),
        steps=[{**step, 'status': indexed[step['node_id']].status.value,
                'depends_on': list(indexed[step['node_id']].depends_on)} for step in manifest['steps']] + added_steps,
        adjustments=[{'reason':'owner_sources_adjusted', 'added_source_count':len(new),
                      **({'search_added':True} if search_query else {}),
                      'excluded_source_count':len(excluded), 'root_budget_changed':False}])
    manifest['plan_version'] = identity(manifest)

    root = state['session']
    state['evidence_ledger'] = reconcile_evidence_ledger(state, state.get('evidence_ledger'),
        owner_id=root['owner_id'], session_id=root['session_id'])
    state.update(dag=serialize_dag(dag), plan_manifest=manifest,
        plan_history=[*(state.get('plan_history') or []), deepcopy(manifest)],
        collected_evidence=[item for item in original if not excluded_evidence(item, excluded)],
        completed_nodes=list(dict.fromkeys([*(state.get('completed_nodes') or []), *sorted(skipped)])),
        current_executing_nodes=[], executing_nodes=[], tool_handoffs={}, tool_result_envelopes={})
    if discussion_capacity:
        root['discussion_acquisition'] = {'node_ids': [node.node_id for node in added],
            'search_node_id': added[0].node_id if search_query else None,
            'max_reads': discussion_capacity if search_query else 0}
    root.update(user_resume_node='dag_executor', source_adjustments={
        'added_count': int(prior.get('added_count') or 0)+len(new), 'excluded_urls': sorted(excluded)})
    return {'added_count': root['source_adjustments']['added_count'], 'excluded_count': len(excluded),
            **({'search_added': True} if search_query else {})}
