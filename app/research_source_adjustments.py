"""Apply an owner's source choices to a saved acquisition checkpoint."""
from copy import deepcopy

from app.channels.models import ChannelError
from app.data_governance import authorize_network, network_context, source_observation
from app.evidence_ingestion import reconcile_evidence_ledger
from app.external_evidence import request_url_identity
from app.graph.state import PlanEdge, PlanNode, StepStatus, deserialize_dag, serialize_dag
from app.organization_corpus import admit_corpus_request
from app.planning_control import PlanningPolicy, dependency_batches
from app.query_understanding import identity


def source_adjustments_available(state):
    from app.discovery_handoff import discovery_gap_recoverable
    root = state.get('session') or {}
    user_pause = (state.get('runtime_status') == 'user_paused'
        and root.get('user_resume_node') in {'dag_executor', 'dag_aggregator', 'analyst'})
    return bool(state.get('status') == 'paused' and state.get('dag') and state.get('plan_manifest')
        and not state.get('pending_approvals') and (user_pause or discovery_gap_recoverable(state))
        and not (state.get('analysis_workflow') or {}).get('completed') and not state.get('analysis'))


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
    for value in add_urls:
        url = value.strip()
        admit_corpus_request(url, state.get('organization_research'))
        authorize_network(url, context, operation='read')
        key = request_url_identity(url)
        if key in excluded:
            raise ChannelError('source_adjustment_conflicting_actions')
        if key not in browser:
            new[key] = url
        elif browser[key].status in {StepStatus.FAILED, StepStatus.SKIPPED}:
            raise ChannelError('source_adjustment_already_attempted')
    policy = PlanningPolicy.model_validate(state.get('planning_policy') or {})
    if len(new) > min(remaining_calls, policy.max_plan_nodes - len(dag.nodes)):
        raise ValueError('source_adjustment_limit')
    if not selected and not new:
        raise ChannelError('source_adjustment_no_change')

    skipped = {node.node_id for key, node in browser.items() if key in excluded and node.status in {
        StepStatus.PENDING, StepStatus.RUNNING, StepStatus.FAILED}}
    for node in dag.nodes:
        if node.node_id in skipped:
            node.status = StepStatus.SKIPPED
            node.last_error_category = 'owner_excluded_source'
    added = [PlanNode(node_id='read_owner_'+identity({'url':key})[:20], node_type='browser', query=url,
        parallel=True, timeout_seconds=max(1, min(90, int(remaining_seconds))), max_retries=1) for key, url in new.items()]
    for node in added:
        dag.nodes.append(node)
    for node in dag.nodes:
        if node.node_type == 'analyst':
            node.depends_on.extend(added_node.node_id for added_node in added)
            dag.edges.extend(PlanEdge(from_node=added_node.node_id, to_node=node.node_id) for added_node in added)
    indexed = {node.node_id: node for node in dag.nodes}
    added_steps = [{'node_id': node.node_id, 'node_type': 'browser', 'query': node.query, 'depends_on': [],
        'parallel': True, 'condition': 'always', 'status': 'pending', 'purpose': '读取你补充的公开资料'} for node in added]
    previous_version = manifest.pop('plan_version')
    manifest.update(parent_plan_version=previous_version, revision=int(manifest.get('revision') or 0)+1,
        reason='owner_sources_adjusted', dependency_batches=dependency_batches(dag.nodes),
        steps=[{**step, 'status': indexed[step['node_id']].status.value,
                'depends_on': list(indexed[step['node_id']].depends_on)} for step in manifest['steps']] + added_steps,
        adjustments=[{'reason':'owner_sources_adjusted', 'added_source_count':len(added),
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
    root.update(user_resume_node='dag_executor', source_adjustments={
        'added_count': int(prior.get('added_count') or 0)+len(added), 'excluded_urls': sorted(excluded)})
    return {'added_count': root['source_adjustments']['added_count'], 'excluded_count': len(excluded)}
