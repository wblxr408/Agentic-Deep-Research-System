"""Exact versioned PDF follow-ups inside the original public research execution."""
from __future__ import annotations

from copy import deepcopy
from urllib.parse import urlsplit

POLICY = 'adrs-public-versioned-pdf-supplement-v1'


def enabled(config) -> bool:
    """Return True when organization_research enables versioned public PDF supplement."""
    return isinstance(config, dict) and config.get('public_work_supplement_policy') == POLICY


_OA_ACADEMIC_HOSTS = frozenset({
    'arxiv.org', 'www.arxiv.org', 'export.arxiv.org',
    'aclanthology.org', 'openreview.net', 'proceedings.mlr.press',
    'usenix.org', 'www.usenix.org', 'biorxiv.org', 'www.biorxiv.org',
    'medrxiv.org', 'www.medrxiv.org', 'ncbi.nlm.nih.gov', 'pmc.ncbi.nlm.nih.gov',
    'europepmc.org', 'hal.science', 'zenodo.org', 'proceedings.neurips.cc',
    'papers.nips.cc', 'ojs.aaai.org', 'dl.acm.org', 'ieeexplore.ieee.org',
    'journals.plos.org', 'www.mdpi.com', 'www.frontiersin.org',
})


def _validate_oa_pdf_url(url: str) -> str | None:
    """Validate public HTTPS OA PDF URL via unified SSRF egress guard (no live DNS on pure check)."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        from app.security.egress import validate_egress_url, EgressSecurityError
        validate_egress_url(url, resolve=False, require_https=True)
    except (ImportError, ValueError):
        pass
    except Exception:
        return None
    parsed = urlsplit(url)
    host = (parsed.hostname or '').lower()
    if parsed.scheme != 'https' or not host:
        return None
    path_low = parsed.path.lower()
    if host in _OA_ACADEMIC_HOSTS or host.startswith('ojs.'):
        if (path_low.endswith('.pdf') or '/pdf/' in path_low or path_low.startswith('/pdf')
                or (host == 'openreview.net' and path_low == '/pdf' and 'id=' in parsed.query)):
            return url
    return None


def versioned_locator(url, *, allow_unversioned: bool = False):
    from app.discovery_handoff import _arxiv_document
    if not isinstance(url,str):
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or parsed.netloc not in {'arxiv.org','www.arxiv.org','export.arxiv.org'}
                or parsed.query or parsed.fragment):
            return None
        item = _arxiv_document(url)
    except ValueError:
        return None
    if not item or '/' in item[0]:
        return None
    if item[1]:
        return item
    if allow_unversioned:
        return (item[0], None, item[2])
    return None


def public_browser_source(source):
    from app.data_governance import source_observation
    from app.external_evidence import PUBLIC_TRANSPORTS
    return (source.get('source_type') == 'web' and source.get('collected_by') == 'browser'
            and source.get('source_backend') in PUBLIC_TRANSPORTS and source_observation(source)['data_class'] == 'public')


def versioned_pdf_links(parent):
    parent_url = parent.get('source_url') or ''
    locator = versioned_locator(parent_url, allow_unversioned=True)
    meta = parent.get('acquisition') or {}
    records = [*(meta.get('research_link_records') or []), *(meta.get('public_link_records') or [])]
    links = [*(meta.get('document_links') or []), *(meta.get('pdf_links') or []),
             *(row.get('url') for row in records if isinstance(row,dict))]
    if meta.get('oa_pdf_url'):
        links.append(meta['oa_pdf_url'])
    if locator and locator[2] in {'html', 'abs'}:
        matched = {
            link for link in links
            if versioned_locator(link, allow_unversioned=(locator[1] is None)) == (*locator[:2], 'pdf')
        }
        if not matched and locator[1] is None:
            # Synthesize canonical arXiv PDF URL for unversioned abstract pages
            matched.add(f'https://arxiv.org/pdf/{locator[0]}.pdf')
        return matched
    # Non-arXiv OA academic pages: accept verified HTTPS OA PDF links from academic venues
    oa_matches = set()
    for link in links:
        checked = _validate_oa_pdf_url(link)
        if checked:
            oa_matches.add(checked)
    return oa_matches


def bound_linked_pdf(parent, source):
    """A versioned arXiv parent can only confer fields from its explicit same-version PDF."""
    from app.discovery_handoff import _arxiv_document
    locator = _arxiv_document(parent.get('source_url'))
    if (not locator or not locator[1] or locator[2] not in {'abs','html'} or
            (source.get('acquisition') or {}).get('format')!='pdf'):
        return None
    # Recognized legacy versions also own this decision. Their uncheckable
    # links stay empty, so they cannot inherit generic publisher attachments.
    requested = (source.get('acquisition') or {}).get('requested_url')
    return requested in versioned_pdf_links(parent) and matches_returned_pdf({'url':requested},source)


def limit_technical_fields(data, requested):
    """Keep array positions stable for the original provider's passage-reference paths."""
    cards = data.get('technical_cards')
    if not isinstance(cards,list):
        return
    for index,card in enumerate(cards):
        if not isinstance(card,dict):
            continue
        output_id = card.get('output_id')
        fields = card.get('fields')
        allowed = requested.get(output_id,()) if isinstance(output_id,str) else ()
        cards[index] = {'output_id':output_id,'fields':{name:value for name,value in fields.items()
            if name in allowed} if isinstance(fields,dict) else {}}


def exact_read(state, dag, output, source_ids):
    from app.graph.state import StepStatus
    from app.organization_deep_dive import _full_text
    nodes = {node.node_id:node for node in dag.nodes if node.node_type == 'browser' and node.status == StepStatus.DONE}
    parent_nodes = {key:row['node_id'] for row in (state.get('accepted_tool_operations') or {}).values()
                    if row.get('status') == 'accepted' and row.get('node_id') in nodes for key in row.get('evidence_ids', [])}
    candidates = {}
    for source in state.get('collected_evidence', []):
        key = source.get('evidence_id')
        if key not in source_ids or key not in parent_nodes or not public_browser_source(source):
            continue
        url = source.get('source_url')
        locator = versioned_locator(url, allow_unversioned=True)
        meta = source.get('acquisition') or {}
        is_arxiv_landing = bool(locator and locator[2] in {'abs', 'html'})
        pdf_links = versioned_pdf_links(source)
        if ((not is_arxiv_landing and not pdf_links) or url not in output.get('source_urls', [])
                or nodes[parent_nodes[key]].query != url or meta.get('coverage') == 'discovery_only'
                or not source.get('content') or _full_text(source)):
            continue
        for link in pdf_links:
            candidates[link] = {'url':link,'evidence_id':key,'parent_node_id':parent_nodes[key],
                                'output_id':output['output_id'],'parent_url':url}
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def matches_returned_pdf(target, source):
    from app.organization_deep_dive import _full_text
    from app.publication_opening import current_arxiv_date
    meta = source.get('acquisition') or {}
    if not public_browser_source(source) or not _full_text(source) or meta.get('format') != 'pdf':
        return False
    if meta.get('requested_url') != target['url']:
        return False
    locator = versioned_locator(target['url'], allow_unversioned=True)
    if locator:
        src_loc = versioned_locator(source.get('source_url'), allow_unversioned=True)
        fin_loc = versioned_locator(meta.get('final_url'), allow_unversioned=True)
        if not src_loc or not fin_loc or src_loc[0] != locator[0] or fin_loc[0] != locator[0]:
            return False
        if locator[1] is not None:
            if src_loc != locator or fin_loc != locator:
                return False
            stamp = current_arxiv_date(source, '', include_mirrors=True)
            return bool(stamp and (stamp['arxiv_id'], stamp['version']) == locator[:2])
        stamp = current_arxiv_date(source, '', include_mirrors=True)
        return bool(not stamp or stamp.get('arxiv_id') == locator[0])
    # Non-arXiv OA PDF validation: must be validated HTTPS academic PDF on same origin
    if not _validate_oa_pdf_url(target['url']):
        return False
    final_url = meta.get('final_url') or source.get('source_url') or ''
    return bool(_validate_oa_pdf_url(final_url) and urlsplit(final_url).hostname == urlsplit(target['url']).hostname)


class PublicReadScheduled(Exception):
    def __init__(self, dag, manifest, rows):
        self.dag, self.manifest, self.rows = dag, manifest, rows
        super().__init__('public_work_pdf_read_scheduled')


def root_identity(state):
    return [str(value) for value in [state['task_id'],state['session']['owner_id'],state['session']['execution_id']]]


def resume_public_read(state, previous, evidence, bind):
    """Allow only the original prefix followed by this one accepted read."""
    from app.llm_budget import TokenBudgetExceeded
    workflow = deepcopy(previous)
    handoff = workflow['public_work_reads']
    before = handoff['base_count']
    if handoff['root'] != root_identity(state) or bind(evidence[:before]) != handoff['base_binding']:
        raise TokenBudgetExceeded('analysis_sources_changed')
    pending = handoff.get('pending')
    if pending:
        from app.graph.state import deserialize_dag, StepStatus
        manifest = state.get('plan_manifest') or {}
        target = next((item for item in manifest.get('source_reads',[]) if item['node_id']==pending['node_id']),{})
        if (pending['plan_version']!=manifest.get('plan_version') or not target.get('public_work_read')
                or any(pending.get(k)!=v for k,v in target['public_work_read'].items())):
            raise TokenBudgetExceeded('analysis_sources_changed')
        count = pending['before_count']
        if bind(evidence[:count]) != workflow['binding']:
            raise TokenBudgetExceeded('analysis_sources_changed')
        rows = [row for row in (state.get('accepted_tool_operations') or {}).values()
                if row.get('node_id') == pending['node_id'] and row.get('plan_version') == pending['plan_version']]
        approved = [key for row in rows if row.get('status') == 'accepted' for key in row.get('evidence_ids') or []]
        additions = evidence[count:]
        if {item.evidence_id for item in additions} != set(approved) or len(approved) > 1 or any(
                not matches_returned_pdf(pending,item.model_dump(mode='json')) for item in additions):
            raise TokenBudgetExceeded('analysis_sources_changed')
        dag = deserialize_dag(state['dag'])
        node = next((node for node in dag.nodes if node.node_id==pending['node_id']),None)
        if (not rows and node and node.status in {StepStatus.PENDING,StepStatus.RUNNING}
                and node.node_id not in (state.get('completed_nodes') or [])
                and not (state.get('budget_state') or {}).get('hard_stop_reason')):
            raise PublicReadScheduled(dag,manifest,[])
        handoff.setdefault('outcomes',{})[pending['output_id']] = {
            'node_id':pending['node_id'],'url':pending['url'],'evidence_ids':approved,
            'reason':None if approved else 'public_pdf_not_acquired'}
        del handoff['pending']
        workflow.update(binding=bind(evidence),status='running')
    elif workflow['binding'] != bind(evidence):
        raise TokenBudgetExceeded('analysis_sources_changed')
    return workflow
