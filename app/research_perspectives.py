"""STORM/Co-STORM research-question adaptation for the existing bounded DAG.

Perspectives organize questions, not identities or permission-bearing agents.
Upstream: stanford-oval/storm, persona_generator.py and knowledge curation.
No upstream code is copied; authority and runtime remain ADRS's root workflow.
"""
from copy import deepcopy
import json
import unicodedata
from pydantic import BaseModel, Field, field_validator, ValidationError


FOLLOWUP_LIMIT = 3
MAX_PERSPECTIVES = 6


def perspective_limits(state: dict | None) -> tuple[int, int]:
    """Scale perspective & follow-up limits to the frozen ExecutionScopeContract."""
    contract = ((state or {}).get('query_understanding') or {}).get('scope_contract') or {}
    max_perspectives = contract.get('max_perspectives')
    followup_limit = contract.get('followup_limit')
    p_lim = max(0, min(MAX_PERSPECTIVES, int(max_perspectives))) if isinstance(max_perspectives, int) else MAX_PERSPECTIVES
    f_lim = max(0, min(FOLLOWUP_LIMIT, int(followup_limit))) if isinstance(followup_limit, int) else FOLLOWUP_LIMIT
    return p_lim, f_lim


def _source_card_version(source: dict | None) -> str:
    """Stable content/version digest resilient to benign checkpoint metadata enrichment."""
    from app.query_understanding import identity

    if not isinstance(source, dict):
        return ''
    acq = source.get('acquisition') or {}
    return identity({
        'evidence_id': source.get('evidence_id'),
        'source_url': source.get('source_url'),
        'source_content_version': acq.get('source_content_version'),
        'parse_version_id': acq.get('parse_version_id'),
        'content': source.get('content') or '',
    })


def question_key(text):
    """Normalize surface differences without conflating 1.2 with 12 or < with >."""
    text = unicodedata.normalize('NFKC', str(text or '')).casefold()
    return ' '.join(text.split()).rstrip('?!.。').strip()


def _select_followups(root, rows, *, limit: int = FOLLOWUP_LIMIT):
    """Allocate one shared allowance after evidence/owner checks, in round-robin order."""
    effective_limit = max(0, min(FOLLOWUP_LIMIT, int(limit)))
    seen = {'', question_key(root), *(question_key(row['question']) for row in rows)}
    pending = []
    for row in rows:
        card = row.get('curation')
        if card:
            pending.append((card, iter(card['followup_questions'])))
            card['followup_questions'] = []
    unique = duplicates = 0
    while pending:
        remaining = []
        for card, questions in pending:
            for question in questions:
                key = question_key(question)
                if key in seen:
                    duplicates += 1
                    continue
                seen.add(key)
                unique += 1
                if unique <= effective_limit:
                    card['followup_questions'].append(question)
                remaining.append((card, questions))
                break
        pending = remaining
    reason = (
        'limit_reached' if unique > effective_limit
        else 'duplicates_removed' if duplicates
        else 'open_questions' if unique
        else 'no_open_questions'
    )
    return {'limit': effective_limit, 'offered': min(unique, effective_limit), 'reason': reason}


class ResearchPerspective(BaseModel):
    perspective_id: str = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')
    label: str = Field(min_length=1, max_length=120)
    question: str = Field(min_length=1, max_length=1200)
    rationale: str = Field(min_length=1, max_length=600)

    model_config = {'extra': 'forbid'}

    @field_validator('label', 'question', 'rationale')
    @classmethod
    def meaningful_text(cls, value):
        if not value.strip():
            raise ValueError('research_perspective_requires_text')
        return value.strip()


def validate_perspectives(perspectives, nodes):
    ids = [item.perspective_id for item in perspectives]
    if len(set(ids)) != len(ids):
        raise ValueError('duplicate_research_perspective')
    for node in nodes:
        if len(set(node.perspective_ids)) != len(node.perspective_ids):
            raise ValueError('duplicate_node_perspective')
        if not set(node.perspective_ids) <= set(ids):
            raise ValueError('unknown_node_perspective')


def perspective_manifest(dag):
    """Project only retained tool steps; an uncovered question stays visible."""
    validate_perspectives(dag.perspectives, dag.nodes)
    return [
        {
            **item.model_dump(),
            'node_ids': [
                node.node_id for node in dag.nodes
                if node.node_type in {'search', 'browser', 'rag', 'mcp'}
                and item.perspective_id in node.perspective_ids
            ],
        }
        for item in dag.perspectives
    ]


def preserve_uncovered_questions(previous, dag, manifest):
    """Keep the frozen questions when a replacement plan supplies no perspectives."""
    if dag.perspectives or not previous or not previous.get('perspectives'):
        return
    if any(previous.get(key) != manifest.get(key) for key in ('task_id', 'execution_id', 'interpretation_id')):
        return
    from app.query_understanding import identity

    dag.perspectives = [
        ResearchPerspective.model_validate({key: item[key] for key in ResearchPerspective.model_fields})
        for item in previous['perspectives'][:MAX_PERSPECTIVES]
    ]
    for node in dag.nodes:
        node.perspective_ids = []
    for step in manifest['steps']:
        step.pop('perspective_ids', None)
    manifest['perspectives'] = perspective_manifest(dag)
    manifest['adjustments'].append({
        'reason': 'previous_questions_unassigned_in_revision',
        'root_budget_changed': False,
    })
    manifest.pop('plan_version')
    manifest['plan_version'] = identity(manifest)


def perspective_context(state):
    return _perspective_view(state)[0]


def _perspective_view(state):
    """Bind questions to root-admitted material that is still accessible now."""
    manifest = state.get('plan_manifest') or {}
    from app.planning_control import retained_material_by_node
    from app.query_understanding import identity

    by_node = retained_material_by_node(state)
    result = []
    curation = (state.get('method_workflow') or {}).get('perspective_curation') or {}
    cards = (
        curation.get('cards', [])
        if (
            curation.get('owner_id') == (state.get('session') or {}).get('owner_id')
            and curation.get('task_id') == state.get('task_id')
        )
        else []
    )
    sources = {item['evidence_id']: item for item in state.get('collected_evidence') or []}
    for perspective in manifest.get('perspectives') or []:
        evidence_ids = sorted({item for node_id in perspective['node_ids'] for item in by_node.get(node_id, ())})
        view = {
            **perspective,
            'evidence_ids': evidence_ids,
            'coverage': 'material_collected_not_verified' if evidence_ids else 'uncovered',
        }
        card = next(
            (
                item for item in cards
                if item['perspective_id'] == perspective['perspective_id']
                and item['question'] == perspective['question']
            ),
            None,
        )
        if (
            card
            and card['evidence_ids']
            and set(card['evidence_ids']) <= set(evidence_ids)
            and all(
                card['source_versions'].get(key) in {_source_card_version(sources[key]), identity(sources[key])}
                for key in card['evidence_ids']
            )
        ):
            view['curation'] = {key: deepcopy(card[key]) for key in ('summary', 'evidence_ids', 'followup_questions')}
            view['curation']['semantics'] = 'material_organization_not_verified_claims'
        result.append(view)
    _, followup_limit = perspective_limits(state)
    return result, _select_followups(state.get('user_query'), result, limit=followup_limit)


def perspective_replan_hints(state):
    """Supply bounded evidence gaps and explicit Co-STORM user guidance on replan."""
    from app.security.prompt_security import untrusted_context

    questions = perspective_context(state)
    focus = str((state.get('verification') or {}).get('revision_focus') or '').strip()[:500]
    unresolved = [
        {'perspective_id': row['perspective_id'], 'question': question}
        for row in questions
        for question in (row.get('curation') or {}).get('followup_questions', ())
    ]
    owner_id = (state.get('session') or {}).get('owner_id')
    raw_guidance = (state.get('method_workflow') or {}).get('perspective_guidance') or []
    user_guidance = [
        {'perspective_id': row.get('perspective_id'), 'guidance': row['guidance']}
        for row in raw_guidance
        if isinstance(row, dict) and row.get('guidance') and (not owner_id or row.get('owner_id') == owner_id)
    ][-8:]
    if not focus and not unresolved and not user_guidance:
        return ''
    payload = json.dumps(
        {
            'revision_focus': focus,
            'unresolved_questions': unresolved,
            **({'user_guidance': user_guidance} if user_guidance else {}),
        },
        ensure_ascii=False,
    )
    return untrusted_context('research_gaps', payload.replace('<', '&lt;').replace('>', '&gt;'))


class CurationCard(BaseModel):
    model_config = {'extra': 'forbid'}
    perspective_id: str = Field(min_length=1, max_length=64)
    summary: str = Field(min_length=1, max_length=1000)
    evidence_ids: list[str] = Field(min_length=1, max_length=16)
    followup_questions: list[str] = Field(default_factory=list, max_length=3)

    @field_validator('followup_questions')
    @classmethod
    def bounded_questions(cls, questions):
        if any(not q.strip() or len(q) > 500 for q in questions):
            raise ValueError('curation_question_invalid')
        return list(dict.fromkeys(q.strip() for q in questions))


CURATION_INSTRUCTIONS = '''
In this SAME review, optional perspective_curation is a list of up to six cards:
{"perspective_id":"supplied ID", "summary":"brief organization of what the
observed material discusses and its unresolved limits", "evidence_ids":["supplied
material ID for this question"], "followup_questions":["specific unresolved question"]}.
Use only the supplied question-to-material links and original evidence. A shared
source may inform several questions. Cards organize research; they do not certify
claims. Max 1000 characters per summary, 16 source IDs, and 3 follow-ups of at most
500 characters each. Keep follow-ups within the original research scope; omit
cards without source material. The main review contract takes priority.
'''


def ingest_curation(state, payload):
    """Accept organization of admitted sources without granting truth or tools."""
    if payload is None:
        return {}
    questions = {item['perspective_id']: item for item in perspective_context(state)}
    sources = {item['evidence_id']: item for item in state.get('collected_evidence') or []}
    max_perspectives, _ = perspective_limits(state)
    cards, rejected, seen = [], [], set()
    for raw in payload if isinstance(payload, list) and len(payload) <= max(1, max_perspectives) else [None]:
        try:
            card = CurationCard.model_validate(raw)
            question = questions.get(card.perspective_id)
            if (
                not question
                or card.perspective_id in seen
                or not set(card.evidence_ids) <= set(question['evidence_ids'])
            ):
                raise ValueError('curation_material_not_admitted_for_question')
            seen.add(card.perspective_id)
            cards.append({
                **card.model_dump(),
                'question': question['question'],
                'source_versions': {key: _source_card_version(sources[key]) for key in card.evidence_ids},
            })
        except (ValueError, ValidationError):
            rejected.append('curation_card_or_material_invalid')
    workflow = deepcopy(state.get('method_workflow') or {})
    workflow['perspective_curation'] = {
        'owner_id': (state.get('session') or {}).get('owner_id'),
        'task_id': state['task_id'],
        'cards': cards,
        'rejected': rejected,
    }
    return {'method_workflow': workflow}


def knowledge_map(state):
    """Public owner view; invoke only after current source access filtering."""
    from app.data_governance import display_url

    sources = {item['evidence_id']: item for item in state.get('collected_evidence') or []}
    questions, followup_policy = _perspective_view(state)
    used = {key for question in questions for key in question['evidence_ids']}
    guidance = ((state.get('method_workflow') or {}).get('perspective_guidance') or [])
    tree_children = []
    for q in questions:
        curation = q.get('curation') or {}
        followups = [
            {'node_id': f"{q['perspective_id']}:followup:{idx}", 'kind': 'followup', 'question': fq, 'status': 'unresolved'}
            for idx, fq in enumerate(curation.get('followup_questions') or [])
        ]
        user_notes = [g for g in guidance if g.get('perspective_id') == q['perspective_id']]
        tree_children.append({
            'node_id': q['perspective_id'],
            'kind': 'perspective',
            'label': q['label'],
            'question': q['question'],
            'coverage': q['coverage'],
            'evidence_ids': q['evidence_ids'],
            'summary': curation.get('summary') or '',
            'user_guidance': [g['guidance'] for g in user_notes],
            'children': followups,
        })
    global_guidance = [g['guidance'] for g in guidance if not g.get('perspective_id')]
    return {
        'plan_version': (state.get('plan_manifest') or {}).get('plan_version'),
        'questions': questions,
        'followup_policy': followup_policy,
        'knowledge_tree': {
            'root_question': state.get('user_query') or '',
            'global_guidance': global_guidance,
            'children': tree_children,
        },
        'materials': [
            {
                'evidence_id': key,
                'title': sources[key].get('source_title') or 'Retained material',
                'url': display_url(sources[key].get('source_url') or ''),
                'start': 0,
                'end': min(700, len(sources[key].get('content') or '')),
            }
            for key in sorted(used)
        ],
        'semantics': 'material_organization_not_verified_claims',
    }


def apply_user_guidance(state, guidance: str, *, perspective_id: str | None = None):
    """Co-STORM bounded user guidance injection into the existing knowledge tree."""
    text = str(guidance or '').strip()
    if not text or len(text) > 600:
        raise ValueError('perspective_guidance_invalid')
    if perspective_id is not None:
        known = {item['perspective_id'] for item in (state.get('plan_manifest') or {}).get('perspectives') or []}
        if perspective_id not in known:
            raise ValueError('unknown_node_perspective')
    workflow = deepcopy(state.get('method_workflow') or {})
    entries = list(workflow.get('perspective_guidance') or [])
    entry = {'perspective_id': perspective_id, 'guidance': text, 'owner_id': (state.get('session') or {}).get('owner_id')}
    if entry not in entries:
        entries.append(entry)
    workflow['perspective_guidance'] = entries[-16:]
    return {'method_workflow': workflow}


PLANNER_INSTRUCTIONS = '''
For a question that benefits from different research perspectives, use the
STORM/Co-STORM pattern within this SAME bounded DAG: identify distinct questions
from the user's purpose, inspect the available related-topic/source leads,
and assign evidence operations to those questions. Use no more perspectives
than needed (maximum six). Do not invent expert identities or force business,
teaching and student personas onto every task. A simple lookup needs none.
Return optional top-level perspectives: [{"perspective_id":"reproduction",
"label":"Reproducibility", "question":"Which experiments fit the user's resources?",
"rationale":"Why this question matters for this user's scope"}].
Each evidence node can include perspective_ids:["reproduction"]. Share an
operation across perspectives when it retrieves the same material; do not issue
duplicate calls for separate personas. On replanning, use observed evidence gaps
and explicit user direction to ask follow-up questions within the frozen scope.
These are public research questions, never hidden reasoning, new permissions,
additional budget or claims that an answer has already been verified.
'''


def planner_perspective_instructions(scope_contract: dict | None = None) -> str:
    """Emit scale-aware perspective guidance aligned with ExecutionScopeContract."""
    max_p = (scope_contract or {}).get('max_perspectives')
    if isinstance(max_p, int):
        if max_p <= 0:
            return '\nThis task is a concise/direct lookup: do not emit extra research perspectives.'
        return PLANNER_INSTRUCTIONS.replace('maximum six', f'maximum {max_p}')
    return PLANNER_INSTRUCTIONS
