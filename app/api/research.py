"""
Research API endpoints: SSE streaming and research session management.
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
import logging
import uuid
from collections.abc import AsyncGenerator
from typing import Any, Literal

import asyncpg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from app.channels.models import ChannelName
from sse_starlette.sse import EventSourceResponse

from app.config import get_settings
from app.core.time import utc_now_naive
from app.db.connection import get_db_pool
from app.db.json import dumps_json
from app.db.matching import load_matching_snapshot, save_matching_snapshot
from app.db.presets import (PresetInput, PresetUpdate, load_preset, insert_preset, preset_record,
    ExportFeedback, PreferenceUpdate, SuggestionDecision, change_preference, load_user_preference)
from app.db.report_delivery import TemplateSave,load_template,save_template,template_record
from app.disclosure import projection,redact_text,report_history_projection,research_result_projection
from app.research_quality import QualityFeedback,quality_view,compare_quality
from app.db.research_quality import load_quality_state,load_feedback,save_feedback
from app.execution_control import controlled_execution,current_control,check_execution,signal_cancellation
from app.db.execution_control import cancel_execution,receipt_budget
from app.governance import RuntimePersistence
from app.governance.runtime import normalize_tool_audit_rows
from app.graph.compiler import compile_research_graph
from app.graph.state import (
    RuntimeStatus,
    TaskStatus,
    create_initial_state,
)
from app.guardrails import (
    build_guardrail_decision,
    build_review_status,
    compose_guardrail_prompt,
    get_research_budget,
    normalize_research_length,
)
from app.observability.sse_manager import get_sse_manager
from app.research_scope import (
    OrganizationScopePreview,
    OrganizationScopePreviewRequest,
    preview_organization_scope,
)
from app.research_evaluation import (
    EvaluationContext, EvaluationPreview, EvaluationRequest, OpenAlexNormalization, OpenAlexNormalizationRequest,
    applicability, normalize_openalex, preview_evaluation, public_sources, scheme_catalogue,
)
from app.research_matching import (
    MatchingPreview, MatchingPreviewRequest, MatchingSnapshotCreated, MatchingSnapshotInput,
    WeightConfigurationPreview, WeightConfigurationRequest, load_preset_catalogue, preview_weights, score_matching_snapshot,
)
from app.security.auth import Principal, require_principal
from app.model_scope import bind_owner_model, owner_model_execution
from app.organization_runtime import OrganizationResearchRequest, freeze_organization_request
from app.organization_taxonomy import ReclassificationRequest, freeze_taxonomy, classify_publications
from app.organization_relationships import RelationshipPreviewRequest, build_relationship_view
from app.organization_deep_dive import TechnicalPreviewRequest, build_technical_cards
from app.organization_trends import TrendPreviewRequest, build_trend_view
from app.organization_actions import ActionPreviewRequest, build_action_view
from app.organization_statistics import build_statistics, apply_statistics
from app.skills import get_skill_registry
from app.query_understanding import QueryOptions, DeliveryRequest, interpret_query, context_entities, identity
from app.planning_control import PlanningPolicy
from app.skills.stages import compile_stage_skills, preparation_view

logger = logging.getLogger(__name__)


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


router = APIRouter(prefix="/api/v1/research", tags=["research"], dependencies=[Depends(require_principal)])
principal_dependency = Depends(require_principal)

from app.api.layout_samples import router as layout_samples_router
router.include_router(layout_samples_router)
from app.api.research_methods import router as research_methods_router
router.include_router(research_methods_router)


@router.get('/analysis/catalog')
def organization_analysis_catalogue():
    """Read-only question/module options; no new data or tool permissions."""
    from app.organization_purpose import analysis_catalogue
    return analysis_catalogue()


@router.get('/delivery-templates')
async def list_delivery_templates(principal:Principal=principal_dependency):
    pool=await get_db_pool()
    async with pool.acquire() as conn:
        rows=await conn.fetch('''SELECT DISTINCT ON(template_id) * FROM research_delivery_templates
            WHERE owner_id=$1::uuid ORDER BY template_id,version DESC''',_principal_id(principal))
    return {'items':[template_record(row) for row in rows],'scope':'current_owner_only_project_label_is_not_shared_acl'}


@router.post('/delivery-templates',status_code=201)
async def create_delivery_template(request:TemplateSave,principal:Principal=principal_dependency):
    pool=await get_db_pool()
    async with pool.acquire() as conn,conn.transaction():
        try:return await save_template(conn,_principal_id(principal),request)
        except ValueError as error:raise HTTPException(409,str(error)) from error


@router.get('/delivery-templates/{template_id}/versions')
async def delivery_template_versions(template_id:uuid.UUID,principal:Principal=principal_dependency):
    pool=await get_db_pool()
    async with pool.acquire() as conn:
        rows=await conn.fetch('''SELECT * FROM research_delivery_templates WHERE owner_id=$1::uuid
            AND template_id=$2::uuid ORDER BY version DESC''',_principal_id(principal),str(template_id))
    if not rows:raise HTTPException(404,'Template not found')
    return {'items':[template_record(row) for row in rows]}


@router.get('/delivery-templates/{template_id}')
async def get_delivery_template(template_id:uuid.UUID,version:int|None=Query(default=None,ge=1),principal:Principal=principal_dependency):
    pool=await get_db_pool()
    async with pool.acquire() as conn:result=await load_template(conn,_principal_id(principal),template_id,version)
    if not result:raise HTTPException(404,'Template not found')
    return result


@router.put('/delivery-templates/{template_id}')
async def revise_delivery_template(template_id:uuid.UUID,request:TemplateSave,principal:Principal=principal_dependency):
    pool=await get_db_pool()
    async with pool.acquire() as conn,conn.transaction():
        try:return await save_template(conn,_principal_id(principal),request,template_id)
        except ValueError as error:raise HTTPException(404 if str(error)=='template_not_found' else 409,str(error)) from error


@router.post('/presets', status_code=201)
async def create_personal_preset(request: PresetInput, principal: Principal = principal_dependency):
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        return await insert_preset(connection, principal.id, request)


@router.get('/presets')
async def list_personal_presets(principal: Principal = principal_dependency):
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        rows = await connection.fetch('SELECT DISTINCT ON (preset_id) * FROM organization_weight_presets WHERE owner_id=$1::uuid ORDER BY preset_id,version DESC', principal.id)
    return {'items': [preset_record(row) for row in rows]}


@router.get('/presets/{preset_id}')
async def get_personal_preset(preset_id: uuid.UUID, version: int | None = Query(default=None, ge=1), principal: Principal = principal_dependency):
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        result = await load_preset(connection, principal.id, str(preset_id), version)
    if result is None:
        raise HTTPException(status_code=404, detail='Preset not found')
    return result


@router.get('/presets/{preset_id}/versions')
async def personal_preset_versions(preset_id: uuid.UUID, principal: Principal = principal_dependency):
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        rows = await connection.fetch('SELECT * FROM organization_weight_presets WHERE preset_id=$1::uuid AND owner_id=$2::uuid ORDER BY version DESC', str(preset_id), principal.id)
    if not rows:
        raise HTTPException(status_code=404, detail='Preset not found')
    return {'items': [preset_record(row) for row in rows]}


@router.put('/presets/{preset_id}')
async def update_personal_preset(preset_id: uuid.UUID, request: PresetUpdate, principal: Principal = principal_dependency):
    pool = await get_db_pool()
    async with pool.acquire() as connection, connection.transaction():
        # One owner's edits serialize on its existing identity row. Old revisions
        # are immutable, and an expected version prevents a stale second writer.
        await connection.fetchval('SELECT id FROM auth_principals WHERE id=$1::uuid FOR UPDATE', principal.id)
        latest = await load_preset(connection, principal.id, str(preset_id))
        if latest is None:
            raise HTTPException(status_code=404, detail='Preset not found')
        if request.expected_version != latest['version']:
            raise HTTPException(status_code=409, detail='Preset version changed')
        return await insert_preset(connection, principal.id, request, identifier=str(preset_id), version=latest['version'] + 1)


@router.post("/scope/preview", response_model=OrganizationScopePreview)
def preview_research_scope(request: OrganizationScopePreviewRequest) -> OrganizationScopePreview:
    """Validate supplied organization records and preview attribution without I/O."""
    return preview_organization_scope(request)


@router.post("/evaluation/preview", response_model=EvaluationPreview)
def preview_research_evaluation(request: EvaluationRequest) -> EvaluationPreview:
    """Apply exact-identity evaluation adapters to public snapshots or provided records."""
    return preview_evaluation(request)


@router.post("/evaluation/openalex/normalize", response_model=OpenAlexNormalization)
def normalize_openalex_evaluation(request: OpenAlexNormalizationRequest) -> OpenAlexNormalization:
    """Convert a supplied OpenAlex work into provider-specific paper metrics."""
    return normalize_openalex(request)


@router.post("/weights/preview", response_model=WeightConfigurationPreview)
def preview_research_weights(request: WeightConfigurationRequest) -> WeightConfigurationPreview:
    """Normalize versioned preference weights without fetching or ranking candidates."""
    return preview_weights(request)


@router.get('/weights/catalog')
def weight_editor_catalogue():
    """Read the same versioned defaults as research creation, without model/network I/O."""
    catalogue = load_preset_catalogue()
    return {'version': catalogue.version, 'presets': {
        key: preview_weights(WeightConfigurationRequest(preset=key), catalogue).model_dump(mode='json')
        for key in catalogue.presets}}


@router.post('/evaluation/applicability')
def evaluation_context(request: EvaluationContext):
    """Classify context without inventing a work identity or pretending to query it."""
    sources = public_sources()
    return {'request': request.model_dump(mode='json'), 'live_fetch': False,
        'exact_identity_checked': False, 'items': [
            {**scheme.model_dump(mode='json'), 'applicable': applicability(scheme.scheme_id, request)[0],
             'reason': applicability(scheme.scheme_id, request)[1],
             'source_access': 'public_sample' if any(source.scheme_id == scheme.scheme_id for source in sources) else 'import_only',
             'source_versions': [{'edition': source.edition, 'metric_year': source.metric_year,
                                  'provider': source.provider, 'source_url': str(source.source_url)}
                                 for source in sources if source.scheme_id == scheme.scheme_id]}
            for scheme in scheme_catalogue()]}


@router.post("/matching/snapshots", response_model=MatchingSnapshotCreated, status_code=201)
async def create_matching_snapshot(request: MatchingSnapshotInput, principal: Principal = principal_dependency):
    """Freeze explicitly supplied evidence; optional session binding must belong to this owner."""
    if request.origin != 'explicit_records' or request.source_execution_id or request.bridge_version or request.bridge_notes:
        raise HTTPException(status_code=422, detail='研究来源标记只能由保存会话生成，不能由调用方声明。')
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        identifier = await save_matching_snapshot(connection, principal.id, request)
    if identifier is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return MatchingSnapshotCreated(snapshot_id=identifier, evidence_cutoff=request.evidence_cutoff,
                                   schema_version=request.schema_version)


@router.post("/matching/preview", response_model=MatchingPreview)
async def preview_research_matching(request: MatchingPreviewRequest, principal: Principal = principal_dependency):
    """Reweight the owner's frozen snapshot without collection, models or writes."""
    pool = await get_db_pool()
    async with pool.acquire() as connection:
        snapshot = await load_matching_snapshot(connection, principal.id, str(request.snapshot_id))
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Matching snapshot not found")
    return await asyncio.to_thread(score_matching_snapshot, snapshot, request.configuration, str(request.snapshot_id))


@router.post('/{session_id}/matching/snapshot')
async def create_session_matching_snapshot(session_id: uuid.UUID, principal: Principal = principal_dependency):
    """Freeze this owner's saved outputs once per completed execution, without collection."""
    from app.research_matching_bridge import BRIDGE_VERSION, snapshot_from_research
    pool = await get_db_pool()
    async with pool.acquire() as connection, connection.transaction():
        row = await connection.fetchrow('''SELECT id,status,execution_id,completed_at,review_status,final_report
            FROM research_sessions WHERE id=$1::uuid AND owner_id=$2::uuid FOR UPDATE''',str(session_id),principal.id)
        if row is None:
            raise HTTPException(status_code=404, detail='Session not found')
        if row['status'] != 'completed' or not row['final_report'] or row['completed_at'] is None:
            raise HTTPException(status_code=409, detail='请等本次研究完成，再冻结证据重排。')
        review = _json_object(row['review_status'])
        config = review.get('organization_research')
        if not config:
            raise HTTPException(status_code=409, detail='这份会话不是组织研究。')
        identifier = await connection.fetchval('''SELECT id FROM research_matching_snapshots
            WHERE session_id=$1::uuid AND owner_id=$2::uuid AND payload->>'bridge_version'=$3
              AND payload->>'source_execution_id'=$4 LIMIT 1''',str(session_id),principal.id,BRIDGE_VERSION,str(row['execution_id']))
        if identifier:
            snapshot = await load_matching_snapshot(connection,principal.id,str(identifier))
        else:
            state = _json_object(await connection.fetchval('SELECT state_snapshot_json FROM session_runtime_state WHERE session_id=$1::uuid',str(session_id)))
            try:
                snapshot = snapshot_from_research(str(session_id),str(row['execution_id']),row['completed_at'],
                    config,review.get('organization_result'),state)
            except (ValueError, KeyError, TypeError) as error:
                raise HTTPException(status_code=409, detail=str(error)) from error
            identifier = await save_matching_snapshot(connection,principal.id,snapshot)
    return {'snapshot_id':str(identifier),'snapshot':snapshot.model_dump(mode='json'),
            'initial_configuration':config['effective_weights']}


ACCUMULATING_STATE_KEYS = {
    "agent_trace",
    "tool_histories",
    "collected_evidence",
    "search_results",
    "browser_results",
    "rag_results",
    "aggregated_evidence",
    "node_outcomes",
    "pending_approvals",
}

KNOWN_STATE_KEYS = {
    'tool_handoffs', 'tool_result_envelopes', 'accepted_tool_operations',
    'planning_policy', 'plan_manifest', 'plan_history', 'iteration_control',
    'query_understanding',
    'method_workflow', 'research_method_status',
    'evidence_ledger',
    'evidence_access_gaps',
    "organization_research",
    "organization_result",
    "task_id",
    "user_query",
    "created_at",
    "status",
    "session",
    "dag",
    "current_executing_nodes",
    "completed_nodes",
    "node_outcomes",
    "tool_histories",
    "collected_evidence",
    "search_results",
    "browser_results",
    "rag_results",
    "aggregated_evidence",
    "verification",
    "revision_needed",
    "revision_count",
    "analysis",
    "final_report",
    "citations",
    "guardrail_decision",
    "evidence_status",
    "review_status",
    "user_confirmed",
    "use_internal_docs",
    "rag_group",
    "retrieval_policy",
    "runtime_status",
    "budget_state",
    "pending_approvals",
    "agent_trace",
    "guardrail_trace",
    "crawl_telemetry",
    "discovered_urls_count",
    "fetched_pages_count",
    "errors",
}


def _principal_id(principal: Principal | Any) -> str | None:
    """Keep direct unit calls compatible; HTTP requests always receive a Principal."""
    return principal.id if isinstance(principal, Principal) else None


def _iter_state_updates(chunk: dict[str, Any]):
    """Yield state update mappings from raw LangGraph stream chunks."""
    if any(key in KNOWN_STATE_KEYS for key in chunk):
        yield chunk
        return

    for value in chunk.values():
        if isinstance(value, dict):
            yield value


def _normalize_citations(value: Any) -> list[dict[str, Any]]:
    """Return citations as a list of dicts regardless of stored shape."""
    if isinstance(value,str):
        try:value=json.loads(value)
        except ValueError:return []
    if isinstance(value, list):
        normalized: list[dict[str, Any]] = []
        for item in value:
            if isinstance(item, dict):
                normalized.append(item)
            else:
                normalized.append({"value": item})
        return normalized
    if isinstance(value, dict):
        return [value]
    return []


def _normalize_tool_audit_rows(
    session_id: str,
    tool_histories: list[dict[str, Any]],
    node_outcomes: list[dict[str, Any]],
) -> list[tuple[Any, ...]]:
    """Backward-compatible wrapper around governance runtime normalization."""
    return normalize_tool_audit_rows(
        session_id=session_id,
        tool_histories=tool_histories,
        node_outcomes=node_outcomes,
    )


# ==============================================================
# Request/Response Models
# ==============================================================

from app.research_limits import ResearchLimits, BudgetRevision, recommend_limits, selected_budget, read_budget, revise_budget


class ResearchRequest(BaseModel):
    """Request body for starting a research task."""
    query: str = Field(..., min_length=5, max_length=2000, description="Research query")
    channels: list[ChannelName] = Field(default_factory=list, max_length=8)
    organization_research: OrganizationResearchRequest | None = None
    query_options: QueryOptions = Field(default_factory=QueryOptions)
    delivery: DeliveryRequest = Field(default_factory=DeliveryRequest)
    # An untouched form sends [] even though it displays defaults. Legacy API
    # clients omit the marker and retain explicit-field semantics. Stored tasks
    # already contain the resolved values and must not reapply new preferences.
    delivery_explicit_fields: tuple[Literal['formats', 'output_length', 'output_kind',
        'template', 'drawing_mode', 'channels'], ...] | None = Field(default=None, max_length=6, exclude=True)
    query_preview_id: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    planning_policy: PlanningPolicy = Field(default_factory=PlanningPolicy)
    budget_limits: ResearchLimits | None = None

    @field_validator('query')
    @classmethod
    def nonblank_query(cls, value):
        if len(value.strip()) < 5:
            raise ValueError('query needs at least five non-padding characters')
        return value.strip()

    @model_validator(mode='after')
    def constrained_corpus_channels(self):
        if self.organization_research and self.organization_research.corpus.source_scope:
            if any(channel != 'web' for channel in self.channels):
                raise ValueError('restricted corpus currently supports web transport; choose source groups independently')
        return self

    @field_validator("channels")
    @classmethod
    def unique_channels(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("channels must be unique")
        return value
    session_id: str | None = Field(default=None, description="Optional new session ID; existing IDs may only confirm their original pending request")
    max_revision: int = Field(default=3, ge=1, le=5, description="Max revision loops")
    user_confirmed: bool = Field(default=False, description="User confirmed high-risk task")
    confirmation_token: str | None = Field(default=None, max_length=256, description="Server-issued HMAC confirmation token for high-risk tasks (A2AB-06)")
    use_internal_docs: bool = Field(
        default=False,
        description="Supplement public web research with the current user's internal documents.",
    )
    rag_group: str | None = Field(
        default=None,
        max_length=100,
        description="Internal document group filter, used only when use_internal_docs is true.",
    )
    output_length: str = Field(
        default="medium",
        description="Output length: short, medium, long.",
    )
    enabled_skill_ids: list[str] = Field(
        default_factory=list, max_length=32,
        description="Explicitly enable selected skill IDs for this session.",
    )
    disabled_skill_ids: list[str] = Field(
        default_factory=list, max_length=32,
        description="Explicitly disable selected skill IDs for this session.",
    )
    skill_tenant_id: str | None = Field(
        default=None,
        max_length=100,
        description="Optional tenant scope for skill resolution.",
    )
    skill_project_id: str | None = Field(
        default=None,
        max_length=100,
        description="Optional project scope for skill resolution.",
    )


class ResearchStatus(BaseModel):
    """Response for research status query."""
    session_id: str
    status: str
    created_at: str
    updated_at: str | None = None
    runtime_status: str | None = None
    requires_confirmation: bool = False
    pending_approval_count: int = 0
    budget_state: dict[str, Any] | None = None
    last_error_category: str | None = None
    execution_id:str|None=None
    cancellation:dict[str,Any]|None=None


class CancellationRequest(BaseModel):
    request_id:uuid.UUID
    execution_id:uuid.UUID|None


class UserResumeRequest(CancellationRequest):
    add_source_urls: list[str] = Field(default_factory=list, max_length=5)
    exclude_evidence_ids: list[str] = Field(default_factory=list, max_length=30)
    discussion_id: str | None = Field(default=None, min_length=1, max_length=200)
    search_query: str | None = Field(default=None, min_length=1, max_length=300)

    @model_validator(mode='after')
    def discussion_action(self):
        if self.discussion_id is None:
            if self.search_query is not None:
                raise ValueError('discussion_required_for_search')
        elif (self.execution_id is None or not self.discussion_id.strip() or self.exclude_evidence_ids
                or bool(self.add_source_urls) == (self.search_query is not None)
                or (self.search_query is not None and not self.search_query.strip())):
            raise ValueError('invalid_discussion_action')
        return self

    @field_validator('add_source_urls', 'exclude_evidence_ids')
    @classmethod
    def bounded_adjustment_values(cls, values):
        if any(not value.strip() or len(value)>2048 for value in values):
            raise ValueError('invalid_source_adjustment_value')
        return values


def _same_research_request(stored, current):
    """Only omit newly introduced defaults for legacy pending confirmations."""
    previous, actual = dict(stored), dict(current)
    defaults = {'query_options': QueryOptions().model_dump(mode='json'),
        'delivery': DeliveryRequest().model_dump(mode='json'), 'query_preview_id': None,
        'planning_policy': PlanningPolicy().model_dump(mode='json'),'budget_limits':None}
    for key, default in defaults.items():
        if key not in previous and actual.get(key) == default:
            actual.pop(key, None)
        elif isinstance(previous.get(key), dict) and isinstance(actual.get(key), dict) and isinstance(default, dict):
            narrowed = dict(actual[key])
            for field, fallback in default.items():
                if field not in previous[key] and narrowed.get(field) == fallback:
                    narrowed.pop(field, None)
            actual[key] = narrowed
    return previous == actual


def _task_tool_allowlist(skill_context: dict, decision_tools: list[str]) -> list[str]:
    compilation = skill_context.get('stage_compilation')
    if compilation is not None:
        return list(compilation.get('dispatch_tools', [])) if compilation.get('ready') else []
    return skill_context.get('effective_tool_allowlist') or decision_tools


class ResearchResponse(BaseModel):
    """Response for research creation."""
    session_id: str
    status: str
    message: str
    requires_confirmation: bool = False
    confirmation_token: str | None = None
    output_length: str = "medium"
    budget: dict[str, bool | int | float | str | None] = Field(default_factory=dict)
    skill_context: dict[str, Any] = Field(default_factory=dict)
    scope_contract: dict[str, Any] | None = None
    parser_meta: dict[str, Any] | None = None
    crawl_telemetry: dict[str, Any] | None = None


class ToolCallAuditRecord(BaseModel):
    """Single persisted tool call audit row."""
    call_id: str
    session_id: str
    node_id: str | None = None
    agent_type: str
    tool_name: str
    args_json: dict[str, Any] = Field(default_factory=dict)
    args_hash: str | None = None
    status: str
    error_category: str | None = None
    error_message: str | None = None
    retry_count: int = 0
    result_summary: str | None = None
    result_hash: str | None = None
    tokens_used: int = 0
    cost_usd: float = 0.0
    decision_id: str | None = None
    approved_by: str | None = None
    server_fingerprint: str | None = None
    safety_json: dict[str, Any] = Field(default_factory=dict)
    usage_source: str | None = None
    estimated: bool = False
    started_at: str | None = None
    completed_at: str | None = None
    created_at: str | None = None


class ApprovalRequestRecord(BaseModel):
    approval_id: str
    session_id: str
    node_id: str | None = None
    tool_name: str
    risk_level: str
    reason: str | None = None
    request_payload_json: dict[str, Any] = Field(default_factory=dict)
    rendered_summary_json: dict[str, Any] | None = None
    action_digest: str | None = None
    task_revision: int | None = None
    expires_at: str | None = None
    consumed_at: str | None = None
    status: str
    requested_at: str | None = None
    resolved_at: str | None = None
    resolved_by: str | None = None
    comment: str | None = None


class ApprovalActionRequest(BaseModel):
    action: str = Field(..., pattern="^(approve|reject)$")
    approved_by: str = Field(..., min_length=1, max_length=100)
    comment: str | None = Field(default=None, max_length=1000)
    expected_revision: int | None = Field(default=None, ge=0)
    action_digest: str | None = Field(default=None, max_length=128)


# ==============================================================
# SSE Event Streaming
# ==============================================================

async def research_event_generator(
    session_id: str,
    *,
    authorize=None,
    execution_id=None,
    enforce_execution=False,
    last_event_id=None,
    principal_id: str | None = None,
    token_id: str | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """
    SSE event generator for research progress.
    Yields events as SSE-compatible dictionaries.
    """
    sse = get_sse_manager()

    try:
        # Stream events from the queue / durable PG LISTEN bus
        options: dict[str, Any] = {
            "authorize": authorize,
            "last_event_id": last_event_id,
            "principal_id": principal_id,
            "token_id": token_id,
        }
        if enforce_execution:
            options["execution_id"] = execution_id
        async for event in sse.stream(session_id, **options):
            yield event
    except asyncio.CancelledError:
        logger.info(f"SSE stream cancelled for session {session_id}")
        raise


async def _owned_session_exists(session_id: str, owner_id: str) -> bool:
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return bool(await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM research_sessions WHERE id = $1::uuid AND owner_id = $2::uuid)",
            session_id,
            owner_id,
        ))


@router.get("/stream/{session_id}")
async def stream_research(
    session_id: str,
    request: Request,
    last_event_id: str | None = Query(default=None, max_length=128),
    principal: Principal = principal_dependency,
):
    """
    SSE endpoint for real-time research progress streaming.

    Clients should connect with:
        const eventSource = new EventSource(`/api/v1/research/stream/${sessionId}`);

    Event types:
    - connected: Initial connection confirmation
    - agent_start/end: Agent execution lifecycle
    - thought: LLM reasoning process
    - tool_call/result/error: Tool invocations
    - state_update: Workflow state changes
    - reflection: Reflection result
    - replan_diff: Adaptive replan diff summary
    - web_crawl_wave: Live multi-wave wide web crawl telemetry (discovered/fetched/domains)
    - report_chunk / report_draft_chunk: Report content chunks
    - lease_expired: Finite SSE lease rotation marker (client reconnects with last_event_id)
    - done: Task completion
    - workflow_error: Workflow/business error occurred
    """
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        binding = await conn.fetchrow(
            "SELECT execution_id FROM research_sessions WHERE id=$1::uuid AND owner_id=$2::uuid",
            session_id,
            principal.id,
        )
    if binding is None:
        raise HTTPException(status_code=404, detail="Session not found")
    execution_id = str(binding["execution_id"]) if binding["execution_id"] else None
    resolved_last_event_id = request.headers.get("last-event-id") or last_event_id
    token_prefix = principal.credential_hash[:16] if getattr(principal, "credential_hash", None) else None
    from app.security.auth import stream_principal_valid
    async def stream_grant():
        from app.observability.sse_manager import StreamAccessGrant
        from dataclasses import replace
        from app.security.auth import has_scope, token_scopes
        allowed = await stream_principal_valid(principal, session_id, execution_id=execution_id,
                                               enforce_execution=True)
        current = principal
        if allowed and principal.auth_type in {"session", "api_token"}:
            token = principal.auth_type == "api_token"
            table = "auth_api_tokens" if token else "auth_sessions"
            fields = ", t.label, t.scopes" if token else ""
            async with pool.acquire() as conn:
                row = await conn.fetchrow(f"""SELECT p.role{fields} FROM {table} t
                    JOIN auth_principals p ON p.id=t.principal_id AND p.session_version=t.session_version
                    WHERE p.id=$1::uuid AND t.token_hash=$2 AND p.is_active AND t.revoked_at IS NULL
                    AND (t.expires_at IS NULL OR t.expires_at > NOW())""", principal.id, principal.credential_hash)
            if not row:
                return StreamAccessGrant(allowed=False)
            current = replace(principal, role=row["role"],
                              scopes=token_scopes(row["scopes"], row["label"]) if token else ())
        # A stream may lose permissions but must reconnect to gain new ones.
        def permitted(scope):
            return has_scope(principal, scope) and has_scope(current, scope)
        return StreamAccessGrant(
            allowed=allowed and permitted("research:read"), principal_id=str(principal.id),
            token_id=token_prefix, role="admin" if permitted("admin") else "user",
            allow_debug_trace=permitted("admin"),
            allow_raw_evidence=permitted("documents:read"),
        )

    return EventSourceResponse(
        research_event_generator(
            session_id,
            execution_id=execution_id,
            enforce_execution=True,
            last_event_id=resolved_last_event_id,
            principal_id=principal.id,
            token_id=token_prefix,
            authorize=stream_grant,
        ),
        media_type="text/event-stream",
    )


# ==============================================================
# Research Task Management
# ==============================================================

async def _prepare_query_understanding(conn, request: ResearchRequest, principal: Principal,
        skill_context: dict, budget: dict, decision):
    effective=selected_budget(budget,request.budget_limits)
    budget.clear();budget.update(effective)
    selected_preset = None
    selected_template = None
    if request.delivery.copied_from_template:
        origin=request.delivery.copied_from_template
        selected_template=await load_template(conn,_principal_id(principal),origin.template_id,origin.version)
        if not selected_template:
            raise HTTPException(404,'Template origin not found')
    if request.organization_research and request.organization_research.weight_preset:
        reference = request.organization_research.weight_preset
        selected_preset = await load_preset(conn, principal.id, str(reference.preset_id), reference.version)
        if selected_preset is None:
            raise HTTPException(status_code=404, detail='Preset not found')
    organization = freeze_organization_request(
        request.organization_research,
        selected_preset,
        deep=request.query_options.depth == 'deep' or request.query_options.scope_tier == 'comprehensive',
    )
    context = None
    if request.query_options.context_session_id:
        row = await conn.fetchrow('''SELECT review_status,request_payload,execution_id FROM research_sessions
            WHERE id=$1::uuid AND owner_id=$2::uuid''', str(request.query_options.context_session_id), principal.id)
        if not row:
            raise HTTPException(status_code=404, detail='Context session not found')
        try:
            context = context_entities(_json_object(row['review_status']), _json_object(row['request_payload']))
            context['configuration_id'] += ':' + str(row['execution_id'] or '')
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
    base_tools = set(decision.enabled_tools)
    if 'mcp' in base_tools:
        from app.governance.mcp import local_metrics_registered, rate_instruction
        from app.data_governance import PUBLIC_CHANNELS, text_class
        # Local tool output is retained as a document. A public-only model
        # cannot consume it, even when its input counts were public.
        if (not rate_instruction(request.query) or request.use_internal_docs or organization
                or request.query_options.data_policy.input_class != 'public'
                or request.query_options.data_policy.max_model_class == 'public'
                or text_class(request.query)[0] != 'public' or not set(request.channels) <= PUBLIC_CHANNELS
                or not await local_metrics_registered(conn)):
            base_tools.discard('mcp')
    if not request.use_internal_docs:
        base_tools.discard('rag')
    needed_stages = base_tools | {'planner','analyst','reflection','report'}
    if (request.delivery.template != 'markdown-v1' or request.delivery.drawing_mode != 'builtin'
            or any(format != 'markdown' for format in request.delivery.formats)):
        needed_stages.add('render')
    try:
        compilation = compile_stage_skills(skill_context, task_tools=base_tools,
            disciplines=list(((organization or {}).get('scope') or {}).get('disciplines') or request.query_options.disciplines),
            template=request.delivery.template, char_budget=request.planning_policy.stage_context_chars,
            needed_stages=needed_stages)
    except ValueError:
        raise HTTPException(status_code=422, detail='stage_skill_configuration_unavailable') from None
    skill_context['stage_compilation'] = compilation
    skill_context['effective_tool_allowlist'] = list(compilation['dispatch_tools'])
    if organization and (organization.get('corpus') or {}).get('collection_mode')=='rag_corpus':
        if not request.use_internal_docs or 'rag' not in compilation['dispatch_tools']:
            raise HTTPException(422,'rag_corpus_requires_selected_internal_documents_and_rag_permission')
        if request.query_options.internal_filter.any_of:
            raise HTTPException(422,'rag_corpus_source_reads_cannot_bypass_chunk_filters')
        from app.rag_corpus import freeze_members
        from app.organization_corpus import source_scope
        from app.channels.models import ChannelError
        try:
            manifest=await freeze_members(conn,principal.id,organization['corpus']['rag_source_ids'],
                group=request.rag_group,task_id=request.session_id,max_nodes=request.planning_policy.max_plan_nodes,
                read_max_chars=get_settings().document_parsing.max_chars)
            selected_scope=source_scope(organization)
            if selected_scope:
                for member in manifest['members']:selected_scope.admit(member['source_url'],for_read=False)
        except ChannelError as error:raise HTTPException(422,error.category) from None
        except ValueError as error:raise HTTPException(422,str(error)) from None
        organization={**organization,'corpus':{**organization['corpus'],'rag_membership':manifest}}
    from app.document_structure import VERSION as DOCUMENT_PARSER_VERSION
    parsing=get_settings().document_parsing
    rag_settings=get_settings().rag
    internal_settings={}
    if 'sparse' in request.query_options.internal_channels:
        internal_settings['sparse']={'model':rag_settings.sparse_model,'revision':rag_settings.sparse_revision,
            'max_input_tokens':rag_settings.sparse_max_input_tokens,'top_k':rag_settings.sparse_top_k}
    if set(request.query_options.internal_channels)&{'paired','late'}:
        from app.multivector import paired_configuration
        try:internal_settings['paired']=paired_configuration()
        except ValueError:internal_settings['paired']={'status':'unconfigured'}
    if 'image' in request.query_options.internal_channels:
        from app.multimodal import configuration as multimodal_configuration
        try:internal_settings['image']=multimodal_configuration()
        except ValueError:internal_settings['image']={'status':'unconfigured'}
    if 'beam' in request.query_options.internal_channels:
        from app.retrieval_beam import policy as beam_policy
        internal_settings['beam']=beam_policy()
    limits = {'budget': budget, 'max_revision': request.max_revision,
        'document_parser_policy':{'schema_version':DOCUMENT_PARSER_VERSION,**{key:getattr(parsing,key)
            for key in ('ocr_enabled','ocr_language','max_ocr_pages','max_chars','timeout_seconds')}},
        'planning_policy': request.planning_policy.model_dump(mode='json'),
        'skill_compilation_id': compilation['compilation_id'],
        'output_length': normalize_research_length(request.output_length).value,
        'channels': list(request.channels), 'use_internal_docs': request.use_internal_docs,
        'internal_retrieval_settings':internal_settings,
        'rag_group': request.rag_group if request.use_internal_docs else None,
        'effective_tool_allowlist': compilation['dispatch_tools']}
    try:
        snapshot = interpret_query(request.query, request.query_options, request.delivery,
            owner_id=principal.id, organization=organization, skill_context=skill_context,
            request_limits=limits, context=context)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    if selected_template:
        try:
            original=DeliveryRequest.model_validate(selected_template['configuration']).model_dump(mode='json')
        except ValueError:
            # A historical revision can remain a valid origin even if its old
            # configuration needs adjustment before a new task can use it.
            original=deepcopy(selected_template['configuration'])
        effective=request.delivery.model_dump(mode='json')
        # Origin metadata is not part of the editable layout itself. The task
        # keeps its actual layout/drawing configuration alongside this revision.
        original.pop('copied_from_template',None);effective.pop('copied_from_template',None)
        snapshot['delivery']['template_revision']={
            'template_id':selected_template['template_id'],'version':selected_template['version'],
            'modified_for_task':original!=effective,
            'effective_configuration':'frozen_in_this_delivery_snapshot'}
    snapshot['context_candidates'] = (context or {}).get('entities', [])
    if 'adrs-metrics:' in request.query and 'mcp' not in compilation['dispatch_tools']:
        snapshot['clarifications'].append({
            'id': 'comparison_unavailable',
            'blocking': False,
            'category': 'permission_limit',
            'message': '本次未启用本地比例计算。可以继续核对来源，不能将未计算的差异作为已验证结果。',
        })
    conflicts = [*compilation['conflicts'], *[{'stage': stage, **conflict}
        for stage, profile in compilation['profiles'].items() for conflict in profile['conflicts']]]
    snapshot['execution_preparation'] = {'skill_compilation_id': compilation['compilation_id'],
        'ready': compilation['ready'], 'conflicts': conflicts,
        'stages':preparation_view(compilation,skill_context),
        'planning_policy': request.planning_policy.model_dump(mode='json')}
    if not compilation['ready']:
        snapshot['ready'] = False
        names = {item['skill_id']: item.get('name', item['skill_id']) for item in skill_context.get('resolved_skills', [])}
        reasons = {'required_tools_not_permitted': '需要的工具不在当前许可内',
            'manual_skill_selected_and_excluded': '同时选择了启用和禁用',
            'explicit_skill_disables_stage_tool': '手选方法限制了本阶段需要的工具',
            'required_skill_context_exceeds_budget': '必要技能内容超出上下文预算',
            'registered_inline_reference_missing': '缺少已声明的内联参考内容',
            'manual_skill_unavailable_or_not_resolved': '手选技能不可用或尚未成功解析',
            'manual_skill_has_no_requested_stage': '手选技能不适用于本次执行阶段',
            'discipline_not_matched': '适用学科与本次研究不一致', 'discipline_not_declared': '缺少技能要求的学科信息',
            'different_template': '所选模板与技能适用模板不同',
            'registered_skill_sections_ambiguous': '已注册技能包含重复指令或参考章节'}
        for conflict in conflicts:
            snapshot['clarifications'].append({
                'id': 'stage_skill_conflict',
                'blocking': True,
                'category': 'permission_limit',
                'message': f"技能“{names.get(conflict.get('skill_id'), '当前选择')}”：{reasons.get(conflict['reason'], '配置无法生效')}。请调整技能选择、范围或上下文预算。",
                'skill_conflict': conflict,
            })
    if not compilation['dispatch_tools']:
        snapshot['ready'] = False
        snapshot['clarifications'].append({
            'id': 'no_eligible_evidence_tools',
            'blocking': True,
            'category': 'permission_limit',
            'message': '当前任务与技能限制的交集中没有可用取证工具，请调整选择；系统不会扩大许可启动研究。',
        })
    snapshot['ready'] = (
        bool(compilation['ready'])
        and bool(compilation['dispatch_tools'])
        and not any(item.get('blocking', True) for item in snapshot['clarifications'])
    )
    # Compute budget advice AFTER interpret_query using the frozen scope_contract as single source of truth
    scope_contract = snapshot.get('scope_contract') or {}
    advice_payload = request.model_dump(mode='json')
    if request.delivery_explicit_fields is not None:
        advice_payload['delivery_explicit_fields'] = list(request.delivery_explicit_fields)
    advice_opts = dict(advice_payload.get('query_options') or {})
    if scope_contract.get('tier'):
        advice_opts['scope_tier'] = scope_contract['tier']
    if scope_contract.get('effective_depth'):
        advice_opts['depth'] = scope_contract['effective_depth']
    if isinstance(scope_contract.get('max_sources'), int):
        advice_opts['target_source_cap'] = scope_contract['max_sources']
    advice_payload['query_options'] = advice_opts
    if (
        (request.delivery_explicit_fields is None and request.output_length == 'medium')
        or (request.delivery_explicit_fields is not None and 'output_length' not in request.delivery_explicit_fields)
    ) and scope_contract.get('effective_output_length') in {'short', 'medium', 'long'}:
        advice_payload['output_length'] = scope_contract['effective_output_length']
    advice = recommend_limits(advice_payload)
    snapshot['budget_advice'] = {
        **advice,
        'scope_contract': scope_contract,
        'selected': {key: budget[key] for key in ResearchLimits.model_fields},
        'selection': 'manual' if request.budget_limits else 'default',
    }
    snapshot['interpretation_id'] = identity({'query_contract': snapshot['interpretation_id'],
        'skill_compilation_id': compilation['compilation_id'],
        'budget_limits':snapshot['budget_advice']['selected'],
        **({'rag_corpus_scope_id':organization['corpus']['rag_membership']['scope_id']}
           if organization and (organization.get('corpus') or {}).get('collection_mode')=='rag_corpus' else {}),
        **({'template_revision':snapshot['delivery']['template_revision']} if selected_template else {})})
    return organization, snapshot


async def _session_skills(request: ResearchRequest, owner_id: str):
    return (await get_skill_registry(owner_id).resolve_for_session(
        query=request.query, manually_enabled_skill_ids=request.enabled_skill_ids,
        manually_disabled_skill_ids=request.disabled_skill_ids,
        tenant_id=request.skill_tenant_id, project_id=request.skill_project_id)).as_dict()


async def _resolve_delivery(request: ResearchRequest, principal: Principal, conn=None, skill_context=None):
    from app.research_learning import resolve_research_delivery

    unavailable = False
    try:
        async with asyncio.timeout(2):
            if conn is None:
                pool = await get_db_pool()
                async with pool.acquire() as reader:
                    profile = await load_user_preference(reader, principal.id)
            else:
                profile = await load_user_preference(conn, principal.id)
    except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError,
            ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        # Only the optional profile read can fall back. Skill permissions, owner
        # checks and task persistence still follow their normal error paths.
        logger.warning('Research preferences unavailable (%s)', type(exc).__name__)
        unavailable = True
        profile = None
    request, applied, resolution = resolve_research_delivery(request, profile)
    if unavailable:
        resolution['preferences_unavailable'] = True
    if 'delivery.drawing_mode' in applied and request.delivery.drawing_mode == 'auto_skill':
        # Never require a saved optional drawing method when the current
        # owner's registry has no renderer. Explicit choices still go through
        # normal stage compilation and permission checks.
        if skill_context is None:  # Only a standalone budget estimate.
            try:
                async with asyncio.timeout(2):
                    skill_context = await _session_skills(request, principal.id)
            except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError, ValueError, RuntimeError):
                skill_context = {}
        if not any('render' in item.get('stages', []) or (item.get('agent_hints') or {}).get('render')
                   for item in skill_context.get('resolved_skills') or []):
            request = request.model_copy(update={
                'delivery': request.delivery.model_copy(update={'drawing_mode': 'builtin'})})
            applied.remove('delivery.drawing_mode')
            resolution['drawing_fallback'] = 'no_resolved_renderer'
    metadata = {'delivery_resolution': resolution}
    if applied:
        metadata.update(applied_user_preferences=applied, preference_version=profile.get('version'))
    return request, metadata


@router.post('/budget/recommendation')
async def recommend_research_budget(request:ResearchRequest,principal:Principal=principal_dependency):
    from app.query_scale import resolve_scope_contract
    request, metadata = await _resolve_delivery(request, principal)
    payload = request.model_dump(mode='json')
    if request.delivery_explicit_fields is not None:
        payload['delivery_explicit_fields'] = list(request.delivery_explicit_fields)
    scope_contract = resolve_scope_contract(payload)
    resolution = metadata.get('delivery_resolution') or {}
    if (resolution.get('sources') or {}).get('output_length') == 'default':
        payload['output_length'] = scope_contract.effective_output_length
    advice = recommend_limits(payload)
    return {**advice, 'scope_contract': scope_contract.model_dump(mode='json')}


@router.get('/{session_id}/budget')
async def get_research_budget_view(session_id:uuid.UUID,principal:Principal=principal_dependency):
    pool=await get_db_pool()
    try:
        async with pool.acquire() as conn:
            _,_,_,view=await read_budget(conn,session_id,principal.id)
        return view
    except ValueError as error:
        if str(error)=='budget_original_deadline_unavailable':
            raise HTTPException(409, str(error)) from None
        raise HTTPException(404,'budget_task_not_found') from error


@router.post('/{session_id}/budget')
async def update_research_budget(session_id:uuid.UUID,payload:BudgetRevision,principal:Principal=principal_dependency):
    pool=await get_db_pool()
    try:
        async with pool.acquire() as conn,conn.transaction():
            return await revise_budget(conn,session_id,principal.id,payload)
    except ValueError as error:
        raise HTTPException(404 if str(error)=='budget_task_not_found' else 409,str(error)) from None


@router.post('/understanding')
async def preview_query_understanding(request: ResearchRequest, principal: Principal = principal_dependency):
    """Read-only interpretation; no new research, tools or model calls."""
    try:
        async with asyncio.timeout(15):
            decision = build_guardrail_decision(request.query + '\n' + request.query_options.additional_constraints, user_confirmed=request.user_confirmed)
            skill_context = await _session_skills(request, principal.id)
            pool = await get_db_pool()
            async with pool.acquire() as conn:
                request, metadata = await _resolve_delivery(request, principal, conn, skill_context)
                organization, snapshot = await _prepare_query_understanding(conn, request, principal, skill_context,
                    get_research_budget(normalize_research_length(request.output_length)), decision)
                resolution = metadata.get('delivery_resolution') or {}
                sc = snapshot.get('scope_contract') or {}
                if (
                    (resolution.get('sources') or {}).get('output_length') == 'default'
                    and sc.get('tier_source') in {'explicit_option', 'query_deterministic', 'query_llm_parser'}
                    and sc.get('effective_output_length') in {'short', 'medium', 'long'}
                ):
                    resolution['output_length'] = sc['effective_output_length']
                    resolution['sources']['output_length'] = 'manual' if sc['tier_source'] == 'explicit_option' else 'query'
                snapshot.update(metadata)
    except TimeoutError:
        raise HTTPException(status_code=503, detail='query_preview_temporarily_unavailable') from None
    from app.channels.models import ChannelError
    from app.data_governance import authorize_network, network_context
    from app.organization_corpus import admit_corpus_request
    from app.organization_purpose import MODULES
    corpus = (organization or {}).get('corpus') or {}
    tools = set(skill_context.get('effective_tool_allowlist') or [])
    slots = snapshot['slots']
    strategy = snapshot['research_strategy']
    organizations = strategy.get('investigation') == 'organization_and_work'
    searches_allowed = 'search' in tools and corpus.get('collection_mode') != 'seeds_only'
    searches = (strategy.get('source_followup') or {}).get('discovery_queries') if (
        searches_allowed and snapshot['data_governance']['initial_class'] == 'public') else {}
    modules = strategy['analysis_order']
    source_urls = []
    if 'browser' in tools:
        context = network_context({'query_understanding':snapshot})
        for url in dict.fromkeys([*(corpus.get('effective_seed_urls') or []), *slots['url_hints']]):
            try:
                admit_corpus_request(url, organization)
                authorize_network(url, context, operation='read')
            except (ChannelError, ValueError):
                continue
            source_urls.append(url)
            if len(source_urls) == 8:
                break
    snapshot['execution_readiness'] = {'provider_balance': 'unchecked', 'provider_availability': 'unchecked'}
    sc = snapshot.get('scope_contract') or {}
    snapshot['research_preview'] = projection({
        'source_urls': source_urls,
        'searches': searches or {},
        'source_kinds': [*(['public_web'] if searches_allowed else []),
            *(['original_publications'] if organizations and searches_allowed and 'browser' in tools else []),
            *(['task_documents'] if request.use_internal_docs and ('rag' in tools or corpus.get('collection_mode')=='rag_corpus') else [])],
        'question_modules': modules, 'questions': {key:MODULES[key][1] for key in modules},
        'verification': 'organization' if organizations else 'sources',
        'scope_tier': sc.get('tier', 'standard'),
        'max_sources': sc.get('max_sources', 12),
        'recommended_rounds': int(sc.get('max_replans_cap', 1)) + 1,
    })
    return snapshot


@router.get("")
async def list_research_sessions(
    status: str | None = Query(
        default=None,
        pattern="^(pending|running|completed|paused|failed|canceled)$",
    ),
    q: str | None = Query(default=None, max_length=200),
    pinned_only: bool = Query(default=False),
    folder: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    principal: Principal = principal_dependency,
):
    """
    List research sessions belonging strictly to the authenticated principal (A2AB-03 v1.0).
    """
    owner_id = principal.id
    cleaned_q = q.strip() if q and q.strip() else None
    cleaned_folder = folder.strip() if folder and folder.strip() else None
    escaped_q = (
        cleaned_q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        if cleaned_q
        else None
    )
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            await conn.execute("SET LOCAL statement_timeout = '15s'")
            total = await conn.fetchval(
                """
                SELECT COUNT(*)
                FROM research_sessions s
                WHERE s.owner_id = $1::uuid
                  AND ($2::text IS NULL OR s.status = $2)
                  AND ($3::text IS NULL OR s.user_query ILIKE '%' || $3 || '%' ESCAPE '\\'
                       OR COALESCE(s.review_status#>>'{user_meta,title}', '') ILIKE '%' || $3 || '%' ESCAPE '\\')
                  AND (NOT $4::boolean OR COALESCE((s.review_status#>>'{user_meta,pinned}')::boolean, false))
                  AND ($5::text IS NULL OR COALESCE(s.review_status#>>'{user_meta,folder}', '') = $5)
                """,
                owner_id,
                status,
                escaped_q,
                pinned_only,
                cleaned_folder,
            )
            rows = await conn.fetch(
                """
                WITH page AS (
                    SELECT
                        s.id,
                        s.user_query,
                        s.status,
                        s.created_at,
                        s.updated_at,
                        s.completed_at,
                        s.total_tokens,
                        s.review_status,
                        COALESCE((s.review_status#>>'{user_meta,pinned}')::boolean, false) AS is_pinned,
                        s.review_status#>>'{user_meta,title}' AS custom_title,
                        s.review_status#>>'{user_meta,folder}' AS custom_folder,
                        s.review_status#>'{user_meta,tags}' AS custom_tags,
                        (s.final_report IS NOT NULL AND length(btrim(left(s.final_report, 64))) > 0) AS has_report,
                        CASE WHEN jsonb_typeof(s.citations) = 'array' THEN jsonb_array_length(s.citations) ELSE 0 END AS inline_citation_count
                    FROM research_sessions s
                    WHERE s.owner_id = $1::uuid
                      AND ($2::text IS NULL OR s.status = $2)
                      AND ($3::text IS NULL OR s.user_query ILIKE '%' || $3 || '%' ESCAPE '\\'
                           OR COALESCE(s.review_status#>>'{user_meta,title}', '') ILIKE '%' || $3 || '%' ESCAPE '\\')
                      AND (NOT $4::boolean OR COALESCE((s.review_status#>>'{user_meta,pinned}')::boolean, false))
                      AND ($5::text IS NULL OR COALESCE(s.review_status#>>'{user_meta,folder}', '') = $5)
                    ORDER BY COALESCE((s.review_status#>>'{user_meta,pinned}')::boolean, false) DESC,
                             COALESCE(s.updated_at, s.created_at) DESC, s.id DESC
                    LIMIT $6 OFFSET $7
                ),
                cit_counts AS (
                    SELECT c.session_id, COUNT(*) AS cnt
                    FROM citations c
                    WHERE c.session_id IN (SELECT id FROM page)
                    GROUP BY c.session_id
                )
                SELECT
                    p.id::text AS session_id,
                    p.user_query AS query,
                    p.custom_title,
                    p.is_pinned,
                    p.custom_folder,
                    p.custom_tags,
                    p.status,
                    COALESCE(r.runtime_status, p.status) AS runtime_status,
                    COALESCE(r.pending_approval_count, 0) AS pending_approval_count,
                    r.terminal_failure_reason,
                    p.created_at,
                    p.updated_at,
                    p.completed_at,
                    COALESCE(b.used_total_tokens, p.total_tokens, 0) AS used_total_tokens,
                    COALESCE(p.review_status#>>'{budget_state,unlimited}', p.review_status#>>'{initial_budget,unlimited}', 'false') = 'true' AS unlimited,
                    b.max_total_tokens,
                    COALESCE(b.used_tool_calls, 0) AS used_tool_calls,
                    b.max_tool_calls,
                    b.hard_stop_reason,
                    p.has_report,
                    GREATEST(COALESCE(cc.cnt, 0), p.inline_citation_count) AS citation_count
                FROM page p
                LEFT JOIN session_budget_state b ON b.session_id = p.id
                LEFT JOIN session_runtime_state r ON r.session_id = p.id
                LEFT JOIN cit_counts cc ON cc.session_id = p.id
                ORDER BY p.is_pinned DESC, COALESCE(p.updated_at, p.created_at) DESC, p.id DESC
                """,
                owner_id,
                status,
                escaped_q,
                pinned_only,
                cleaned_folder,
                limit,
                offset,
            )
    items = []
    for row in rows:
        raw_tags = row["custom_tags"]
        if isinstance(raw_tags, str):
            try:
                raw_tags = json.loads(raw_tags)
            except Exception:
                raw_tags = []
        tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
        items.append({
            "session_id": row["session_id"],
            "query": row["query"],
            "title": row["custom_title"] or row["query"],
            "pinned": bool(row["is_pinned"]),
            "folder": row["custom_folder"] or "",
            "tags": tags,
            "status": row["status"],
            "runtime_status": row["runtime_status"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
            "completed_at": row["completed_at"].isoformat() if row["completed_at"] else None,
            "used_total_tokens": int(row["used_total_tokens"] or 0),
            "unlimited": bool(row.get("unlimited")),
            "max_total_tokens": row["max_total_tokens"],
            "used_tool_calls": int(row["used_tool_calls"] or 0),
            "max_tool_calls": row["max_tool_calls"],
            "citation_count": int(row["citation_count"] or 0),
            "has_report": bool(row["has_report"]),
            "stop_reason": row["hard_stop_reason"] or row["terminal_failure_reason"],
            "pending_approval_count": int(row["pending_approval_count"] or 0),
        })
    return {
        "items": items,
        "total": int(total or 0),
        "limit": limit,
        "offset": offset,
    }


@router.post("", response_model=ResearchResponse)
async def create_research(
    request: ResearchRequest,
    background_tasks: BackgroundTasks,
    principal: Principal = principal_dependency,
):
    return await _create_research(request, principal)


async def _create_research(request: ResearchRequest, principal: Principal, *, schedule=None):
    """
    Start a new research task.

    Creates a research session, saves it to the database,
    and dispatches the LangGraph workflow to run in background.
    """
    from app.api.admin import is_kill_switch_active
    from app.guardrails.policy import issue_confirmation_token

    ks_active, ks_reason = is_kill_switch_active(owner_id=_principal_id(principal), session_id=request.session_id)
    if ks_active:
        raise HTTPException(status_code=503, detail=ks_reason or "kill_switch_active")

    await bind_owner_model(principal.id)
    from app.llm_client import get_llm_client_config
    try:
        model_config = get_llm_client_config()
        if not model_config.get('api_key') and model_config.get('provider') != 'ollama':
            raise ValueError('personal_model_configuration_required')
    except ValueError:
        raise HTTPException(409, 'personal_model_configuration_required') from None
    from app.research_methods import admit_requested_methods, MethodConfigurationError
    try:
        method_routing = admit_requested_methods(request.query_options, query=request.query,
            use_internal_docs=request.use_internal_docs)
    except MethodConfigurationError as exc:
        raise HTTPException(409, detail={'category':'research_method_configuration_required',
            'method':exc.method, 'reason':exc.reason}) from None
    # Generate or use provided session ID
    session_id = request.session_id or str(uuid.uuid4())
    execution_id = str(uuid.uuid4())
    pool = await get_db_pool()
    skill_context = await _session_skills(request, _principal_id(principal))
    async with pool.acquire() as pref_conn:
        request, metadata = await _resolve_delivery(request, principal, pref_conn, skill_context)
    guardrail_text = request.query + '\n' + request.query_options.additional_constraints
    decision = build_guardrail_decision(
        guardrail_text,
        user_confirmed=request.user_confirmed,
        confirmation_token=request.confirmation_token,
        owner_id=_principal_id(principal),
        require_signed_confirmation=True,
    )
    issued_confirmation_token = (
        issue_confirmation_token(_principal_id(principal), guardrail_text, policy_version=decision.policy_version)
        if decision.must_confirm
        else None
    )
    output_length = normalize_research_length(request.output_length)
    budget = get_research_budget(output_length)
    logger.info(f"Creating research session: {session_id}, query: {request.query[:50]}")

    # Save to database
    request_payload = request.model_dump(mode="json", exclude={"session_id", "user_confirmed", "confirmation_token"})
    if request.organization_research and request.organization_research.weight_preset:
        request_payload['organization_research']['weight_preset'] = request.organization_research.weight_preset.model_dump(mode='json')
        request_payload['organization_research'].pop('weights', None)
    async with pool.acquire() as conn, conn.transaction():
        pending = None
        if request.session_id and not decision.must_confirm:
            pending = await conn.fetchrow('''SELECT status,review_status,request_payload,skill_context FROM research_sessions
                WHERE id=$1::uuid AND owner_id=$2::uuid FOR UPDATE''',session_id,principal.id)
        if (pending and pending['status'] == 'pending'
                and _json_object(pending['review_status']).get('requires_confirmation')
                and _same_research_request(_json_object(pending['request_payload']), request_payload)):
            original_review = _json_object(pending['review_status'])
            # A pending request keeps the budget offered at creation.
            # Pending records predating frozen budgets keep the prior v2 policy.
            budget = deepcopy(original_review.get('initial_budget') or {**budget,'budget_policy_version':2})
            organization_research = original_review.get('organization_research')
            query_understanding = original_review.get('query_understanding')
            skill_context = _json_object(pending['skill_context'])
            method_routing = original_review.get('model_routing') or method_routing
        else:
            try:
                async with asyncio.timeout(15):
                    organization_research, query_understanding = await _prepare_query_understanding(
                        conn, request, principal, skill_context, budget, decision)
            except TimeoutError:
                raise HTTPException(status_code=503, detail='query_configuration_temporarily_unavailable') from None
            query_understanding.update(metadata)
            resolution = (query_understanding.get('delivery_resolution') or {})
            sc = (query_understanding.get('scope_contract') or {})
            if (
                (resolution.get('sources') or {}).get('output_length') == 'default'
                and sc.get('tier_source') in {'explicit_option', 'query_deterministic', 'query_llm_parser'}
                and sc.get('effective_output_length') in {'short', 'medium', 'long'}
            ):
                output_length = normalize_research_length(sc['effective_output_length'])
                resolution['output_length'] = output_length.value
                resolution['sources']['output_length'] = 'manual' if sc['tier_source'] == 'explicit_option' else 'query'
            if not query_understanding['ready']:
                raise HTTPException(status_code=409, detail={'category':'query_clarification_required','understanding':query_understanding})
            if request.query_preview_id and request.query_preview_id != query_understanding['interpretation_id']:
                raise HTTPException(status_code=409, detail={'category':'query_preview_changed','understanding':query_understanding})
        requires_confirmation = bool(decision.must_confirm)
        review_status = build_review_status(
            blocked=requires_confirmation,
            requires_confirmation=requires_confirmation,
            approved=not requires_confirmation,
            reason="pending_confirmation" if requires_confirmation else None,
            risk_level=decision.risk_level,
            intent=decision.intent,
            prompt_profile=decision.prompt_profile,
        )
        review_status["auth_version"] = int(getattr(principal, "session_version", 1) or 1)
        review_status["policy_version"] = decision.policy_version
        if issued_confirmation_token:
            review_status["confirmation_token"] = issued_confirmation_token
        review_status["organization_research"] = organization_research
        review_status['query_understanding'] = query_understanding
        review_status['initial_budget'] = deepcopy(budget)
        if (query_understanding or {}).get('applied_user_preferences'):
            review_status['applied_user_preferences'] = query_understanding['applied_user_preferences']
            review_status['preference_version'] = query_understanding.get('preference_version')
        if method_routing:
            from app.model_routing import validate_current, native_candidate
            from app.data_governance import model_class
            from app.llm_budget import TokenBudgetExceeded
            method_routing = {**method_routing,
                'data_class':model_class(query_understanding['data_governance']['initial_class']),
                'deep':(query_understanding.get('slots') or {}).get('depth')=='deep',
                'complexity':(query_understanding.get('complexity') or {}).get('level','moderate')}
            try:
                validate_current(method_routing)
                for method in ('self_rag','search_r1'):
                    if method in (query_understanding.get('research_methods') or {}):
                        native_candidate(method,method_routing)
            except TokenBudgetExceeded as exc:
                raise HTTPException(409,detail={'category':'research_method_configuration_required',
                    'method':'native','reason':exc.reason}) from None
            review_status['model_routing'] = deepcopy(method_routing)
        inserted = await conn.fetchrow(
            """
            INSERT INTO research_sessions (id, user_query, status, guardrail_decision, guardrail_trace,
                                           evidence_status, review_status, prompt_profile, prompt_template,
                                            enabled_tools, skill_context, owner_id, created_at, updated_at, request_payload, execution_id)
            VALUES ($1::uuid, $2, $3, $4::jsonb, $5::jsonb, $6::jsonb, $7::jsonb, $8, $9, $10::jsonb, $11::jsonb, $12::uuid, $13, $13, $14::jsonb, $15::uuid)
            ON CONFLICT (id) DO NOTHING
            RETURNING id
            """,
            session_id,
            request.query,
            "pending" if requires_confirmation else "running",
            dumps_json(decision.model_dump()),
            dumps_json([]),
            dumps_json(None),
            dumps_json(review_status),
            decision.prompt_profile.value,
            compose_guardrail_prompt(request.query, decision),
            dumps_json(_task_tool_allowlist(skill_context, decision.enabled_tools)),
            dumps_json(skill_context),
            _principal_id(principal),
            utc_now_naive(),
            dumps_json(request_payload),
            execution_id,
        )
        if not inserted:
            existing = await conn.fetchrow(
                "SELECT status, review_status, request_payload, skill_context FROM research_sessions WHERE id = $1::uuid AND owner_id = $2::uuid FOR UPDATE",
                session_id, _principal_id(principal),
            )
            if not existing:
                raise HTTPException(status_code=404, detail="Session not found")
            if not ((not requires_confirmation) and existing["status"] == "pending"
                    and _json_object(existing["review_status"]).get("requires_confirmation")
                    and _same_research_request(_json_object(existing["request_payload"]), request_payload)):
                raise HTTPException(status_code=409, detail="session_already_exists")
            skill_context = _json_object(existing["skill_context"])
            original_review = _json_object(existing["review_status"])
            budget = deepcopy(original_review.get('initial_budget') or {**budget,'budget_policy_version':2})
            review_status['initial_budget'] = deepcopy(budget)
            organization_research = original_review.get("organization_research")
            review_status["organization_research"] = organization_research
            query_understanding = _json_object(existing['review_status']).get('query_understanding')
            review_status['query_understanding'] = query_understanding
            await conn.execute(
                "UPDATE research_sessions SET status = 'running', review_status = $1::jsonb, updated_at = $2, execution_id = $5::uuid WHERE id = $3::uuid AND owner_id = $4::uuid AND status = 'pending'",
                dumps_json(review_status), utc_now_naive(), session_id, _principal_id(principal), execution_id,
            )

        # Validate before commit: response failures must not orphan a running root.
        response=ResearchResponse(
            session_id=session_id,
            status='pending_confirmation' if requires_confirmation else 'running',
            message='High-risk request requires user confirmation before execution.' if requires_confirmation else
                f'Research task started. Connect to /api/v1/research/stream/{session_id} for updates.',
            requires_confirmation=requires_confirmation,
            confirmation_token=issued_confirmation_token,
            output_length=output_length.value,
            budget=budget,
            skill_context=skill_context,
            scope_contract=(query_understanding or {}).get('scope_contract'),
            parser_meta=(query_understanding or {}).get('parser_meta'),
        )

        if not requires_confirmation:
            from app.research_jobs import enqueue
            await enqueue(conn,
                session_id=session_id,query=request.query,max_revision=request.max_revision,
                user_confirmed=not requires_confirmation,use_internal_docs=request.use_internal_docs,
                rag_group=request.rag_group if request.use_internal_docs else None,
                output_length=output_length.value,skill_context=skill_context,
                owner_id=_principal_id(principal),channels=request.channels,execution_id=execution_id,
                organization_research=organization_research,query_understanding=query_understanding,initial_budget=budget,
                frozen_model_routing=method_routing,
            )
        if schedule is not None:
            from app.research_product import finish_schedule
            if str(schedule["owner_id"]) != str(principal.id):
                raise ValueError("schedule_owner_changed")
            await finish_schedule(conn, schedule, session_id,
                                  "confirmation_required" if requires_confirmation else None)

    return response


@router.get("/status/{session_id}", response_model=ResearchStatus)
async def get_research_status(session_id: str, principal: Principal = principal_dependency):
    """Get the current status of a research session."""
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT rs.id, rs.execution_id, rs.user_query, rs.status, rs.review_status, rs.created_at, rs.updated_at, rs.completed_at,
                   sbs.max_total_tokens, sbs.max_cost_usd, sbs.max_tool_calls, sbs.max_wall_clock_seconds,
                   sbs.used_total_tokens, sbs.used_cost_usd, sbs.used_tool_calls,
                   sbs.elapsed_wall_clock_seconds, sbs.hard_stop_reason
            FROM research_sessions
            rs
            LEFT JOIN session_budget_state sbs ON sbs.session_id = rs.id
            WHERE rs.id = $1::uuid AND rs.owner_id = $2::uuid
            """,
            session_id, _principal_id(principal),
        )

    if not row:
        raise HTTPException(status_code=404, detail="Session not found")

    review_status = _json_object(row.get("review_status"))
    budget_state = review_status.get("budget_state") or review_status.get("initial_budget")
    if row.get("max_tool_calls") is not None and not (budget_state or {}).get('unlimited'):
        budget_state = {
            **(budget_state or {}),
            "max_total_tokens": int(row.get("max_total_tokens") or 0),
            "max_cost_usd": float(row.get("max_cost_usd") or 0.0),
            "max_tool_calls": int(row.get("max_tool_calls") or 0),
            "max_wall_clock_seconds": int(row.get("max_wall_clock_seconds") or 0),
            "used_total_tokens": int(row.get("used_total_tokens") or 0),
            "used_cost_usd": float(row.get("used_cost_usd") or 0.0),
            "used_tool_calls": int(row.get("used_tool_calls") or 0),
            "elapsed_wall_clock_seconds": int(row.get("elapsed_wall_clock_seconds") or 0),
            "hard_stop_reason": row.get("hard_stop_reason"),
        }
    pending_approval_count = int(review_status.get("pending_approval_count", 0) or 0)
    return ResearchStatus(
        session_id=str(row["id"]),
        execution_id=str(row['execution_id']) if row['execution_id'] else None,
        cancellation=projection(review_status.get('cancellation')),
        status=row["status"],
        created_at=row["created_at"].isoformat(),
        updated_at=row["updated_at"].isoformat() if row["updated_at"] else None,
        runtime_status=review_status.get("runtime_status"),
        requires_confirmation=bool(review_status.get("requires_confirmation", False)),
        pending_approval_count=pending_approval_count,
        budget_state=budget_state,
        last_error_category=review_status.get("last_error_category"),
    )


@router.get('/{session_id}/classifications')
async def get_classification_versions(session_id: uuid.UUID, principal: Principal = principal_dependency):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT review_status FROM research_sessions WHERE id=$1::uuid AND owner_id=$2::uuid',
            str(session_id), _principal_id(principal))
    if row is None:
        raise HTTPException(404, 'Session not found')
    review = _json_object(row['review_status'])
    findings=review.get('organization_result') or {}
    initial = findings.get('classification')
    if initial and findings.get('statistics'):
        initial={**initial,'statistics':findings['statistics']}
    return {'versions': ([initial] if initial else []) + review.get('classification_versions', [])}


@router.get('/{session_id}/ingestion')
async def get_ingestion_ledger(session_id:uuid.UUID,include_content:bool=False,principal:Principal=principal_dependency):
    """Only the authorized task's retained versions; never acquire or reindex."""
    from app.evidence_ingestion import reconcile_evidence_ledger, ledger_view
    pool=await get_db_pool()
    async with pool.acquire() as conn:
        row=await conn.fetchrow('''SELECT s.owner_id,r.state_snapshot_json FROM research_sessions s
            LEFT JOIN session_runtime_state r ON r.session_id=s.id WHERE s.id=$1::uuid AND s.owner_id=$2::uuid''',
            str(session_id),_principal_id(principal))
    if row is None:raise HTTPException(404,'Session not found')
    state=_json_object(row['state_snapshot_json'])
    ledger=state.get('evidence_ledger');persisted=bool(ledger)
    owner_id=str(row['owner_id'])
    if ledger and (ledger.get('owner_id')!=owner_id or ledger.get('session_id')!=str(session_id)):
        raise HTTPException(409,'ingestion_scope_conflict')
    if not ledger:
        ledger=reconcile_evidence_ledger(state,None,owner_id=owner_id,session_id=str(session_id))
    config=state.get('organization_research') or {}
    from app.rag_corpus import with_current_declared_dispositions
    result=state.get('organization_result') or {}
    corpus=with_current_declared_dispositions(result.get('corpus'),config,result,state.get('collected_evidence') or [])
    view=ledger_view(ledger,include_content=include_content)
    from app.research_source_adjustments import excluded_evidence, excluded_source_urls
    excluded=excluded_source_urls(state)
    if excluded:
        for source in view['sources'].values():
            if any(excluded_evidence({**source,'acquisition':version.get('acquisition')},excluded)
                   for version in source['versions'].values()):
                source['excluded_from_analysis']=True
    return {'persisted':persisted,'origin':'saved_task_ledger' if persisted else 'explicit_legacy_snapshot_projection',
        'view':view,'corpus':corpus,
        'declared_scope':{key:config.get(key) for key in ('scope','corpus')},
        'effects':{'network_requests':0,'model_calls':0,'index_writes':0}}


async def _owned_retained_version(session_id,evidence_id,owner_id):
    from app.evidence_ingestion import reconcile_evidence_ledger
    pool=await get_db_pool()
    async with pool.acquire() as conn:
        row=await conn.fetchrow('''SELECT r.state_snapshot_json FROM research_sessions s
            LEFT JOIN session_runtime_state r ON r.session_id=s.id WHERE s.id=$1::uuid AND s.owner_id=$2::uuid''',str(session_id),owner_id)
    if row is None:raise HTTPException(404,'Retained evidence not found')
    state=_json_object(row['state_snapshot_json'])
    ledger=state.get('evidence_ledger') or reconcile_evidence_ledger(state,None,owner_id=owner_id,session_id=str(session_id))
    if ledger.get('owner_id')!=owner_id or ledger.get('session_id')!=str(session_id):raise HTTPException(409,'retained_evidence_scope_conflict')
    event=ledger.get('events',{}).get(evidence_id)
    if not event:raise HTTPException(404,'Retained evidence not found')
    source=ledger['sources'][event['source_id']]
    return source,source['versions'][event['version_id']]


class ArchiveTaskEvidenceRequest(BaseModel):
    model_config={'extra':'forbid'}
    request_id:uuid.UUID
    version_id:str=Field(min_length=1,max_length=260)
    group_name:str=Field(min_length=1,max_length=100)
    name:str|None=Field(default=None,min_length=1,max_length=300)

    @field_validator('group_name','name')
    @classmethod
    def bounded_label(cls,value):
        if value is None:return None
        value=value.strip()
        if not value or any(ord(char)<32 for char in value):raise ValueError('archive label must be nonblank without control characters')
        return value


@router.post('/{session_id}/evidence/{evidence_id}/archive')
async def archive_task_evidence(session_id:uuid.UUID,evidence_id:str,payload:ArchiveTaskEvidenceRequest,
        principal:Principal=principal_dependency):
    from app.api.documents import _ingest_source
    from app.db.retrieval_indexes import IndexPolicy
    from app.retrieval_features import FeaturePolicy
    from app.source_lifecycle import RetentionPolicy,lock_owner,prior_operation,record_operation
    from app.organization_corpus import source_scope
    from app.channels.execution import public_url
    from app.channels.models import ChannelError
    owner=_principal_id(principal)
    source,version=await _owned_retained_version(session_id,evidence_id,owner)
    if version['version_id']!=payload.version_id:raise HTTPException(409,'retained_version_changed')
    if source['source_type']!='web' or version.get('coverage')=='discovery_only' or not version.get('content','').strip():
        raise HTTPException(422,'archive_requires_acquired_public_source_text_not_search_lead_or_generated_report')
    fingerprint=identity({'session_id':str(session_id),'evidence_id':evidence_id,**payload.model_dump(mode='json')})
    pool=await get_db_pool()
    async with pool.acquire() as conn,conn.transaction():
        await lock_owner(conn,owner)
        try:previous=await prior_operation(conn,owner,payload.request_id,fingerprint)
        except ValueError as error:raise HTTPException(409,str(error)) from None
        if previous:return previous
        row=await conn.fetchrow('''SELECT r.state_snapshot_json FROM research_sessions s JOIN session_runtime_state r ON r.session_id=s.id
            WHERE s.id=$1::uuid AND s.owner_id=$2::uuid''',str(session_id),owner)
        if row is None:raise HTTPException(404,'Retained evidence not found')
        state=_json_object(row['state_snapshot_json'])
        from app.external_evidence import archive_version_allowed
        ledger=state.get('evidence_ledger') or {}
        if not archive_version_allowed(source,version,ledger.get('events') or {}):
            raise HTTPException(409,'archive_requires_confirmed_public_transport_acquisition')
        try:
            policy=source_scope(state.get('organization_research'))
            (policy.admit if policy else public_url)(source.get('source_url') or '')
        except (ChannelError,ValueError,TypeError):raise HTTPException(409,'current_public_source_scope_not_established') from None
        archived=await _ingest_source(name=payload.name or str(source.get('title') or source['source_url'])[:300],
            group_name=payload.group_name,source_type='web',file_ext='md',content=version['content'],owner_id=owner,connection=conn,
            index_policy=IndexPolicy(mode='direct'),feature_policy=FeaturePolicy(dense=False),
            retention_policy=RetentionPolicy(reuse_scope='group'),revision_intake_key=str(payload.request_id),
            metadata={'url':source['source_url'],'title':source.get('title'),
                'research_evidence_origin':{'session_id':str(session_id),'evidence_id':evidence_id,
                    'version_id':version['version_id'],'coverage':version.get('coverage'),
                    'collected_at':version.get('collected_at'),'acquisition':version.get('acquisition')},
                'archival_semantics':'acquired_retained_text_not_network_bytes_or_independent_fact_verification'})
        from hashlib import sha256
        result={**archived,'source_version_id':version['version_id'],
            'archived_content_hash':sha256(version['content'].encode('utf-8')).hexdigest(),'replayed':False,
            'effects':{'network_requests':0,'model_calls':0,'automatic_search_index':False},
            'retention':'owned_group_direct_only_explicitly_archived'}
        await record_operation(conn,owner,payload.request_id,fingerprint,archived['source_id'],
            'archive_task_evidence','explicit_user_archive_of_retained_source_text',result)
        return result


@router.get('/{session_id}/evidence/{evidence_id}')
async def get_retained_evidence_quote(session_id:uuid.UUID,evidence_id:str,start:int=0,end:int|None=None,
        principal:Principal=principal_dependency):
    source,version=await _owned_retained_version(session_id,evidence_id,_principal_id(principal))
    text=version['content'];end=min(start+2000,len(text)) if end is None else end
    if not 0<=start<=end<=len(text) or end-start>4000:raise HTTPException(422,'retained_quote_range_must_be_within_source_and_4000_chars')
    return {'session_id':str(session_id),'evidence_id':evidence_id,'version_id':version['version_id'],
        'source_url':source['source_url'],'source_title':source['title'],'text':text[start:end],'start':start,'end':end,
        'offset_unit':'task_retained_evidence_character','coverage':version['coverage'],
        'upstream_locator':{key:(version.get('acquisition') or {}).get(key) for key in ('source_document_id','parse_version_id','chunk_reference','returned_span')},
        'semantics':'retained_source_excerpt_not_fact_verification','effects':{'model_calls':0,'network_requests':0,'index_writes':0}}


@router.get('/{session_id}/evidence/{evidence_id}/chunks')
async def preview_retained_evidence_chunks(session_id:uuid.UUID,evidence_id:str,principal:Principal=principal_dependency):
    from app.evidence_chunks import build_chunk_plan
    source,version=await _owned_retained_version(session_id,evidence_id,_principal_id(principal))
    acquisition=version.get('acquisition') or {}
    view=build_chunk_plan(version['content'],acquisition.get('document_structure') or acquisition,version['version_id'],size=1800,overlap=150)
    return {'persisted':False,'origin':'current_chunk_policy_on_immutable_retained_version','view':view,
        'source_url':source['source_url'],'effects':{'model_calls':0,'network_requests':0,'index_writes':0,'original_report_modified':False}}


async def _owned_analysis_source(session_id: uuid.UUID, owner_id: str):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('''SELECT s.id,s.execution_id,s.completed_at,s.status,s.review_status,r.state_snapshot_json
            FROM research_sessions s LEFT JOIN session_runtime_state r ON r.session_id=s.id
            WHERE s.id=$1::uuid AND s.owner_id=$2::uuid''',str(session_id),owner_id)
    if row is None:
        raise HTTPException(404,'Session not found')
    if row['status']!='completed':
        raise HTTPException(409,'research_must_be_completed')
    review=_json_object(row['review_status'])
    review['analysis_source_context']={'session_id':str(row['id']),
        'execution_id':str(row['execution_id']) if row['execution_id'] else None,
        'completed_at':row['completed_at'].isoformat() if row['completed_at'] else None}
    if not review.get('organization_research'):
        raise HTTPException(409,'organization_research_required')
    return review, _json_object(row['state_snapshot_json']).get('collected_evidence',[])


@router.get('/{session_id}/relationships')
async def get_relationship_view(session_id: uuid.UUID, principal: Principal = principal_dependency):
    review,evidence=await _owned_analysis_source(session_id,_principal_id(principal))
    findings=review.get('organization_result') or {}
    if findings.get('relationship_view'):
        return {'persisted':True,'view':findings['relationship_view']}
    return {'persisted':False,'view':build_relationship_view(review['organization_research'],findings,evidence,
        origin='explicit_legacy_snapshot_projection')}


@router.post('/{session_id}/relationships/preview')
async def preview_relationship_claims(session_id: uuid.UUID,payload:RelationshipPreviewRequest,principal:Principal=principal_dependency):
    """Review bounded claims against this owner's original sources; never write facts."""
    review,evidence=await _owned_analysis_source(session_id,_principal_id(principal))
    if not evidence:
        raise HTTPException(409,'retained_source_evidence_unavailable')
    return {'persisted':False,'view':build_relationship_view(review['organization_research'],
        review.get('organization_result') or {},evidence,payload.model_dump(mode='json'),origin='caller_proposals_not_verified_facts')}


@router.get('/{session_id}/technical-reading')
async def get_technical_reading(session_id:uuid.UUID,principal:Principal=principal_dependency):
    review,evidence=await _owned_analysis_source(session_id,_principal_id(principal))
    findings=review.get('organization_result') or {}
    if findings.get('technical_reading'):return {'persisted':True,'view':findings['technical_reading']}
    return {'persisted':False,'view':build_technical_cards(review['organization_research'],findings,evidence)}


@router.post('/{session_id}/technical-reading/preview')
async def preview_technical_reading(session_id:uuid.UUID,payload:TechnicalPreviewRequest,principal:Principal=principal_dependency):
    review,evidence=await _owned_analysis_source(session_id,_principal_id(principal))
    if not evidence:raise HTTPException(409,'retained_source_evidence_unavailable')
    return {'persisted':False,'view':build_technical_cards(review['organization_research'],review.get('organization_result') or {},
        evidence,payload.model_dump(mode='json'))}


@router.get('/{session_id}/trends')
async def get_trend_view(session_id:uuid.UUID,principal:Principal=principal_dependency):
    review,evidence=await _owned_analysis_source(session_id,_principal_id(principal))
    findings=review.get('organization_result') or {}
    if findings.get('trend_view'):return {'persisted':True,'view':findings['trend_view']}
    return {'persisted':False,'view':build_trend_view(review['organization_research'],findings,evidence)}


@router.post('/{session_id}/trends/preview')
async def preview_trend_view(session_id:uuid.UUID,payload:TrendPreviewRequest,principal:Principal=principal_dependency):
    review,evidence=await _owned_analysis_source(session_id,_principal_id(principal))
    if not evidence:raise HTTPException(409,'retained_source_evidence_unavailable')
    return {'persisted':False,'view':build_trend_view(review['organization_research'],review.get('organization_result') or {},
        evidence,payload.model_dump(mode='json'))}


def _action_source_state(review,evidence):
    provenance=review['analysis_source_context']
    return {'task_id':provenance['session_id'],'session':{'execution_id':provenance['execution_id']},
        'status':'completed','completed_at':provenance['completed_at'],'collected_evidence':evidence}


@router.get('/{session_id}/statistics')
async def get_statistics(session_id:uuid.UUID,classification_snapshot_id:str|None=None,principal:Principal=principal_dependency):
    """Consume immutable counts; old snapshots get an explicitly read-only projection."""
    review,evidence=await _owned_analysis_source(session_id,_principal_id(principal))
    findings=review.get('organization_result') or {}
    initial=findings.get('classification') or {}
    if classification_snapshot_id and classification_snapshot_id!=initial.get('snapshot_id'):
        selected=next((item for item in review.get('classification_versions',[])
            if item['snapshot_id']==classification_snapshot_id),None)
        if selected is None:raise HTTPException(404,'Classification snapshot not found')
        if selected.get('statistics'):return {'persisted':True,'view':selected['statistics']}
        findings={**findings,'classification':selected}
    elif findings.get('statistics'):
        return {'persisted':True,'view':findings['statistics']}
    provenance=review['analysis_source_context']
    source_id=provenance['session_id']+':'+str(provenance['execution_id'] or 'execution-not-recorded')
    return {'persisted':False,'origin':'explicit_legacy_snapshot_projection',
        'view':build_statistics(review['organization_research'],findings,evidence,source_id=source_id)}


@router.get('/{session_id}/actions')
async def get_action_view(session_id:uuid.UUID,principal:Principal=principal_dependency):
    review,evidence=await _owned_analysis_source(session_id,_principal_id(principal))
    findings=review.get('organization_result') or {}
    if findings.get('actions'):return {'persisted':True,'view':findings['actions']}
    return {'persisted':False,'view':build_action_view(review['organization_research'],findings,evidence,
        findings.get('action_proposals'),state=_action_source_state(review,evidence))}


@router.post('/{session_id}/actions/preview')
async def preview_action_view(session_id:uuid.UUID,payload:ActionPreviewRequest,principal:Principal=principal_dependency):
    review,evidence=await _owned_analysis_source(session_id,_principal_id(principal))
    if not evidence:raise HTTPException(409,'retained_source_evidence_unavailable')
    return {'persisted':False,'view':build_action_view(review['organization_research'],review.get('organization_result') or {},
        evidence,{'action_cards':payload.model_dump(mode='json')['action_cards']},
        requirements=payload.requirements if 'requirements' in payload.model_fields_set else None,
        weights=payload.weights,state=_action_source_state(review,evidence))}


@router.post('/{session_id}/classifications', status_code=201)
async def reclassify_research(session_id: uuid.UUID, payload: ReclassificationRequest, principal: Principal = principal_dependency):
    """Same owner's retained evidence only; append versions without tools or model calls."""
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow('''SELECT status,review_status FROM research_sessions
            WHERE id=$1::uuid AND owner_id=$2::uuid FOR UPDATE''', str(session_id), _principal_id(principal))
        if row is None:
            raise HTTPException(404, 'Session not found')
        if row['status'] != 'completed':
            raise HTTPException(409, 'research_must_be_completed')
        review = _json_object(row['review_status'])
        config, findings = review.get('organization_research'), review.get('organization_result') or {}
        if not config or not (findings.get('scope_result') or {}).get('outputs'):
            raise HTTPException(409, 'no_accepted_publication_sample')
        try:
            taxonomy = freeze_taxonomy(payload.taxonomy, config['scope']['disciplines'])
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        initial = findings.get('classification')
        saved = review.get('classification_versions', [])
        versions = ([initial] if initial else []) + saved
        for prior in versions:
            if prior['taxonomy']['version'] == taxonomy['version']:
                if prior['taxonomy'] != taxonomy:
                    raise HTTPException(409, 'taxonomy_version_already_has_different_rules')
                return prior
        if len(versions) >= 20:
            raise HTTPException(409, 'classification_version_limit_20')
        state = await conn.fetchval('SELECT state_snapshot_json FROM session_runtime_state WHERE session_id=$1::uuid', str(session_id))
        evidence = _json_object(state).get('collected_evidence', [])
        if not evidence:
            raise HTTPException(409, 'retained_source_evidence_unavailable')
        snapshot = classify_publications(taxonomy, findings, evidence, config['scope'], reason=payload.reason,
            previous=versions[-1] if versions else None)
        statistics=build_statistics(config,{**findings,'classification':snapshot},evidence,source_id=str(session_id))
        snapshot={**apply_statistics({**findings,'classification':snapshot},statistics)['classification'],
            'statistics':statistics}
        await conn.execute('''UPDATE research_sessions SET review_status=jsonb_set(review_status,'{classification_versions}',$3::jsonb)
            WHERE id=$1::uuid AND owner_id=$2::uuid''', str(session_id), _principal_id(principal), dumps_json(saved + [snapshot]))
    return snapshot


@router.get('/{session_id}/reports')
async def retained_report_versions(session_id:uuid.UUID,principal:Principal=principal_dependency):
    pool=await get_db_pool();owner=_principal_id(principal)
    async with pool.acquire() as conn:
        if not await conn.fetchval('SELECT 1 FROM research_sessions WHERE id=$1::uuid AND owner_id=$2::uuid',str(session_id),owner):
            raise HTTPException(404,'Session not found')
        rows=await conn.fetch('''SELECT report_id,sequence,created_at,payload->>'status' AS status,
            payload->>'kind' AS kind,payload->'audit'->>'supported_claims' AS supported_claims,
            payload->'audit'->>'total_claims' AS total_claims FROM research_report_versions
            WHERE session_id=$1::uuid AND owner_id=$2::uuid ORDER BY sequence DESC''',str(session_id),owner)
    return {'items':[{**dict(row),'created_at':row['created_at'].isoformat()} for row in rows],
        'effects':{'model_calls':0,'network_collection':0,'fact_ingestion':False}}


@router.get('/{session_id}/reports/{report_id}')
async def retained_report_version(session_id:uuid.UUID,report_id:str,principal:Principal=principal_dependency):
    pool=await get_db_pool()
    async with pool.acquire() as conn:
        row=await conn.fetchrow('''SELECT v.* FROM research_report_versions v JOIN research_sessions s ON s.id=v.session_id
            AND s.owner_id=v.owner_id WHERE v.session_id=$1::uuid AND v.owner_id=$2::uuid AND v.report_id=$3''',
            str(session_id),_principal_id(principal),report_id)
    if not row:raise HTTPException(404,'Report version not found')
    payload=report_history_projection(_json_object(row['payload']))
    from app.research_delivery import report_for_reading
    return {**payload,'reader_report':report_for_reading(payload['report'],payload.get('citations')) if payload['kind']=='report' else None,
        'report_id':row['report_id'],'sequence':row['sequence'],
        'created_at':row['created_at'].isoformat()}


@router.get('/quality/compare')
async def compare_retained_quality(session_ids:list[uuid.UUID]=Query(min_length=2,max_length=8),principal:Principal=principal_dependency):
    if len(set(session_ids))!=len(session_ids):raise HTTPException(422,'duplicate_quality_comparison_session')
    pool=await get_db_pool()
    try:
        async with pool.acquire() as conn,conn.transaction(isolation='repeatable_read',readonly=True):
            states=[await load_quality_state(conn,value,_principal_id(principal)) for value in session_ids]
        return projection(compare_quality(states))
    except ValueError as error:raise HTTPException(404 if str(error)=='quality_task_not_found' else 409,str(error)) from error


@router.get('/{session_id}/quality')
async def retained_quality(session_id:uuid.UUID,principal:Principal=principal_dependency):
    pool=await get_db_pool();owner=_principal_id(principal)
    try:
        async with pool.acquire() as conn,conn.transaction(isolation='repeatable_read',readonly=True):
            state=await load_quality_state(conn,session_id,owner)
            feedback=await load_feedback(conn,session_id,owner)
        return projection(quality_view(state,feedback))
    except ValueError as error:raise HTTPException(404 if str(error)=='quality_task_not_found' else 409,str(error)) from error


@router.post('/{session_id}/cancel')
async def cancel_research(session_id:uuid.UUID,payload:CancellationRequest,principal:Principal=principal_dependency):
    pool=await get_db_pool()
    try:
        async with pool.acquire() as conn,conn.transaction():
            result=await cancel_execution(conn,session_id,_principal_id(principal),payload)
    except ValueError as error:raise HTTPException(404 if str(error)=='cancel_task_not_found' else 409,str(error)) from error
    signal_cancellation(session_id,result['execution_id'])
    if not result.get('replayed') and result.get('transitioned'):
        await get_sse_manager().publish(str(session_id),'done',{**result,'runtime_status':'canceled'})
    return result


@router.post('/{session_id}/pause')
async def pause_research(session_id:uuid.UUID,payload:CancellationRequest,principal:Principal=principal_dependency):
    from app.db.research_pause import request_pause
    pool=await get_db_pool()
    try:
        async with pool.acquire() as conn,conn.transaction():
            result=await request_pause(conn,session_id,_principal_id(principal),payload)
    except ValueError as error:
        raise HTTPException(404 if str(error)=='pause_task_not_found' else 409,str(error)) from error
    if not result.get('replayed'):
        await get_sse_manager().publish(str(session_id),'control_update',result)
    return result


@router.post('/{session_id}/feedback')
async def retain_quality_feedback(session_id:uuid.UUID,payload:QualityFeedback,principal:Principal=principal_dependency):
    pool=await get_db_pool()
    try:
        async with pool.acquire() as conn,conn.transaction():
            return await save_feedback(conn,session_id,_principal_id(principal),payload)
    except ValueError as error:raise HTTPException(404 if str(error)=='quality_task_not_found' else 409,str(error)) from error


def _report_export_view(safe):
    # Explicitly select the disclosed surfaces. Never include restart parameters
    # or the original retained-material endpoints in an export.
    return {
        'schema_version':'adrs-report-export-v3','disclosure':safe['disclosure'],
        **{key:safe.get(key) for key in ('session_id','query','status','created_at','completed_at','report',
            'citations','delivery_view','organization_research','organization_result','classification_versions',
            'query_understanding','plan_manifest','plan_history','iteration_control','budget_state','crawl_telemetry')},
        'research_record':{'stored_report':safe['report'],'report_audit':safe.get('report_audit'),
            'editorial':safe.get('report_editorial')},
    }


def _render_research_detail(result):
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse, Response

    # Apply FastAPI's datetime, decimal and private-field rules only once.
    # The export then points at the encoded values instead of a second tree.
    payload = jsonable_encoder({k: v for k, v in result.items() if k != 'export_view'})
    payload['export_view'] = _report_export_view(payload)
    try:
        import orjson
        # Encode directly to UTF-8, avoiding a whole-report Unicode buffer.
        return Response(orjson.dumps(payload), media_type='application/json')
    except (ImportError, TypeError):
        # Retain the framework encoder for unsupported values such as very
        # large Python integers and deployments without the optional binary.
        return JSONResponse(payload)


@router.get("/{session_id}", name="get_research_result")
async def _research_detail_http(session_id: str, principal: Principal = principal_dependency):
    result = await get_research_result(session_id, principal)
    return await asyncio.to_thread(_render_research_detail, result)


async def get_research_result(session_id: str, principal: Principal = principal_dependency):
    """Get the final research result via single-join projection (PRF-07)."""
    pool = await get_db_pool()
    owner_id = _principal_id(principal)
    async with pool.acquire() as conn, conn.transaction():
        from app.research_jobs import reconcile
        await reconcile(conn, session_id=session_id, owner_id=owner_id)
        # Single LEFT JOIN over session_runtime_state, research_execution_jobs, and session_budget_state
        # eliminates 15 correlated subqueries and repeated multi-MB TOAST decompressions.
        row = await conn.fetchrow(
            """
            SELECT s.id, s.execution_id, s.user_query, s.status, s.final_report, s.citations,
                   s.agent_trace, s.review_status, s.created_at, s.completed_at,
                   s.skill_context, s.request_payload,
                   j.status AS dispatch_status,
                   COALESCE(
                       j.payload -> 'frozen_model_routing' ->> 'primary_model',
                       j.payload -> 'resume_state' -> 'model_routing' ->> 'primary_model'
                   ) AS planned_model,
                   (j.status = 'running' AND j.lease_until > NOW()) AS durable_execution_active,
                   r.state_snapshot_json -> 'model_routing' ->> 'primary_model' AS checkpoint_model,
                   r.state_snapshot_json -> 'dag' AS execution_plan,
                   r.state_snapshot_json -> 'analysis_workflow' AS analysis_workflow,
                   CASE
                       WHEN r.state_snapshot_json #>> '{organization_result,report_candidate,report_context,version}'
                            = 'adrs-long-synthesis-v1'
                       THEN r.state_snapshot_json #> '{organization_result,report_candidate,report_context}'
                       ELSE NULL
                   END AS writing_progress,
                   r.state_snapshot_json -> 'research_method_status' AS research_method_status,
                   r.state_snapshot_json -> 'crawl_telemetry' AS crawl_telemetry,
                   (jsonb_typeof(r.state_snapshot_json -> 'plan_manifest') = 'object'
                       AND COALESCE(r.state_snapshot_json ->> 'analysis', '') = '') AS has_source_adjustment_plan,
                   r.state_snapshot_json -> 'session' ->> 'report_resume_attempts' AS report_resume_attempts,
                   r.state_snapshot_json -> 'session' ->> 'audit_resume_attempts' AS audit_resume_attempts,
                   r.state_snapshot_json -> 'session' AS root_session,
                   CASE WHEN s.status = 'paused'
                         AND s.review_status->>'reason' = 'final_report_needs_revision'
                         AND s.review_status #>> '{organization_result,report_context,version}' = 'adrs-long-synthesis-v1'
                        THEN r.state_snapshot_json END AS report_revision_state,
                   r.last_heartbeat_at AS execution_heartbeat,
                   CASE WHEN (
                       (s.status IN ('running', 'failed') AND r.last_heartbeat_at < NOW() - INTERVAL '120 seconds')
                       OR (s.status = 'paused' AND s.review_status->>'reason' IN (
                           'no_evidence', 'token_limit', 'tool_call_limit', 'cost_limit', 'wall_clock_limit',
                           'time_budget_exhausted', 'token_budget_exhausted', 'tool_budget_exhausted',
                           'model_time_budget_exhausted', 'model_token_budget_exhausted', 'model_time_reservation_exhausted'
                       ))
                       OR (s.status = 'failed'
                           AND s.review_status #>> '{workflow_failure,category}' = 'execution_deadline_expired')
                   ) THEN r.state_snapshot_json ELSE NULL END AS interruption_state,
                   b.used_total_tokens AS live_used_total_tokens,
                   b.used_cost_usd AS live_used_cost_usd,
                   b.used_tool_calls AS live_used_tool_calls
            FROM research_sessions s
            LEFT JOIN session_runtime_state r ON r.session_id = s.id
            LEFT JOIN session_budget_state b ON b.session_id = s.id
            LEFT JOIN LATERAL (
                SELECT status, payload, lease_until
                FROM research_execution_jobs
                WHERE execution_id = s.execution_id
                LIMIT 1
            ) j ON TRUE
            WHERE s.id = $1::uuid AND s.owner_id = $2::uuid
            """,
            session_id,
            owner_id,
        )
        if not row:
            raise HTTPException(status_code=404, detail="Session not found")
        citation_rows = await conn.fetch(
            """
            SELECT citation_id, source_url, source_title, source_type,
                   extracted_evidence, relevance_score, access_timestamp
            FROM citations
            WHERE session_id = $1::uuid
            ORDER BY CAST(SPLIT_PART(citation_id, ':', 2) AS INTEGER)
            """,
            session_id,
        )
        model_receipts = await conn.fetch(
            """SELECT payload, execution_id FROM research_model_receipts
               WHERE session_id = $1::uuid AND owner_id = $2::uuid
               ORDER BY updated_at, call_id""",
            session_id,
            owner_id,
        )
        tool_receipts = await conn.fetch(
            """SELECT payload FROM research_tool_receipts
               WHERE session_id = $1::uuid AND owner_id = $2::uuid
               ORDER BY updated_at, operation_id""",
            session_id,
            owner_id,
        )

    workflow=_json_object(row.get('analysis_workflow'))
    phase_failures=(workflow.get('failed_attempts') or {}).get(workflow.get('active_phase')) or []
    phase_admission=(phase_failures[-1].get('admission') if phase_failures else None)
    frozen_citations=_normalize_citations(row['citations'])
    locators={item.get('citation_id'):item.get('locator') for item in frozen_citations if item.get('locator')}
    citations = projection([{**dict(citation),'locator':locators.get(citation['citation_id'])} for citation in citation_rows] if citation_rows else frozen_citations)

    review_status = _json_object(row.get("review_status"))
    from app.research_delivery import MANUAL_DRAFT, report_digest, audited_revision
    report_sha256 = report_digest(row["final_report"])
    manual_draft = review_status.get("audit_status") == MANUAL_DRAFT
    if row["status"] == "completed" and (manual_draft or not audited_revision(
            row["final_report"], review_status.get("final_report_audit"))):
        review_status.pop("final_report_audit", None)
    from app.disclosure import redact_text
    current_model = next((receipt for item in reversed(model_receipts)
        if item['execution_id'] == row['execution_id'] and (receipt := _json_object(item['payload'])).get('model')
        and receipt.get('dispatch_status') == 'dispatch_attempted'), {})
    from app.skills.usage import method_usage_view
    method_usage=method_usage_view(_json_object(row.get('skill_context')),
        [_json_object(item['payload']) for item in model_receipts],
        [_json_object(item['payload']) for item in tool_receipts],row['status'])
    from app.research_diagnostics import diagnose_stop
    interrupted_state=_json_object(row.get('interruption_state'))
    revision_state=_json_object(row.get('report_revision_state'))
    if revision_state:
        session=revision_state.get('session') or {}
        if (not owner_id or str(session.get('owner_id'))!=str(owner_id)
                or session.get('session_id')!=session_id or revision_state.get('task_id')!=session_id
                or session.get('execution_id')!=str(row['execution_id'])
                or revision_state.get('user_query')!=row['user_query']
                or revision_state.get('skill_context')!=_json_object(row.get('skill_context'))
                or revision_state.get('final_report')!=row['final_report']
                or revision_state.get('status')!='paused' or revision_state.get('runtime_status')!='report_paused'
                or revision_state.get('pending_approvals')):
            revision_state={}
    pause_diagnosis=diagnose_stop({**interrupted_state,**revision_state,'status':row['status'],'runtime_status':review_status.get('runtime_status'),
        'explicit_source_cap':(_json_object(row.get('request_payload')).get('query_options') or {}).get('target_source_cap'),
        'execution_id':str(row['execution_id']) if row['execution_id'] else None,
        'durable_execution_active':row.get('durable_execution_active'),
        'created_at':row['created_at'].isoformat(),'session':_json_object(row.get('root_session')),
        'review_status':review_status,'budget_state':review_status.get('budget_state'),
        'analysis_workflow':workflow,'pending_approvals':[{}]*min(1,int(review_status.get('pending_approval_count') or 0))})
    from app.model_provider_errors import analysis_billing_rejection
    analysis_blocked_by_billing = bool(analysis_billing_rejection(workflow))
    has_model_allowance = bool(pause_diagnosis and not pause_diagnosis.get('blockers') and (
        pause_diagnosis.get('unlimited') or ((pause_diagnosis.get('remaining_seconds') or 0)>0
            and (pause_diagnosis.get('remaining_tokens') or 0)>=1024)))
    can_continue_analysis = bool(row['status']=='paused' and workflow.get('status')=='paused'
        and workflow.get('schema_version')=='adrs-analysis-questions-v2'
        and workflow.get('stop_reason') in {'analysis_output_incomplete','analysis_provider_unavailable',
            'model_output_limit','insufficient_context_budget','analysis_checkpoint_unavailable'}
        and int((workflow.get('attempts') or {}).get(workflow.get('active_phase'),10))<10
        and has_model_allowance
        and (phase_admission or {}).get('reason')!='no_acquired_source_fits')
    restart_source = _json_object(row.get('request_payload'))
    phase_modules=((review_status.get('organization_research') or restart_source.get('organization_research') or {}).get('modules') or [])
    def phase_order(item):
        # JSONB object ordering is not the order in which questions ran.
        parts=item[0].split(':')
        batch=int(parts[-1]) if parts[-1].isdigit() else 1
        if parts[0]=='extract_publications':return (0,0,batch,0,item[0])
        module=parts[1] if len(parts)>1 else ''
        return (1,phase_modules.index(module) if module in phase_modules else len(phase_modules),batch,
            int('conditions' in parts),item[0])
    from app.research_delivery import build_delivery_view
    source_media=None
    if row['status']=='completed' and (review_status.get('organization_result') or {}).get('source_media'):
        from app.source_media import owned_delivery_snapshot,hydrate_source_media
        try:
            media_state=await owned_delivery_snapshot(session_id,_principal_id(principal),
                execution_id=row['execution_id'],report=row['final_report'])
            async with pool.acquire() as conn:
                source_media=await hydrate_source_media(conn,media_state,review_status.get('organization_result'),_principal_id(principal))
        except ValueError as error:
            source_media={'status':'blocked','pages':[],'reason':str(error)}
    delivery_view = build_delivery_view(task_id=str(row['id']), execution_id=str(row['execution_id']) if row['execution_id'] else None,
        query=row['user_query'], report=row['final_report'], citations=citations,
        understanding=review_status.get('query_understanding'), organization_result=review_status.get('organization_result'),
        audit=review_status.get('final_report_audit'),source_media=source_media) if row['status'] == 'completed' and row['final_report'] else None
    from app.long_report import public_progress, retryable_contract
    from app.research_limits import active_elapsed_seconds as compute_active_elapsed_seconds
    context = (review_status.get('organization_result') or {}).get('report_context')
    effective_budget = dict(review_status.get('budget_state') or review_status.get('initial_budget') or {})
    if row.get('live_used_total_tokens') is not None:
        effective_budget['used_total_tokens'] = max(
            int(effective_budget.get('used_total_tokens') or 0),
            int(row['live_used_total_tokens'] or 0),
        )
    if row.get('live_used_cost_usd') is not None:
        effective_budget['used_cost_usd'] = round(
            max(
                float(effective_budget.get('used_cost_usd') or 0.0),
                float(row['live_used_cost_usd'] or 0.0),
            ),
            6,
        )
    if row.get('live_used_tool_calls') is not None:
        effective_budget['used_tool_calls'] = max(
            int(effective_budget.get('used_tool_calls') or 0),
            int(row['live_used_tool_calls'] or 0),
        )
    live_active_elapsed = compute_active_elapsed_seconds({'status': row['status']}, effective_budget)
    if live_active_elapsed is not None:
        effective_budget['active_elapsed_seconds'] = round(live_active_elapsed, 2)
    result = {
        "session_id": str(row["id"]),
        "active_elapsed_seconds": effective_budget.get('active_elapsed_seconds'),
        "crawl_telemetry": _json_object(row.get('crawl_telemetry')) or review_status.get('crawl_telemetry') or None,
        'long_report_progress': public_progress(context) or public_progress(_json_object(row.get('writing_progress'))),
        'interruption_recovery_available':False,
        'execution_id':str(row['execution_id']) if row['execution_id'] else None,
        'cancellation':review_status.get('cancellation'),
        'checkpoint_seq':int(_json_object(row.get('root_session')).get('checkpoint_seq') or 0),
        'user_control':review_status.get('user_control'),
        'pause_diagnosis':pause_diagnosis,
        'stop_reason':(review_status.get('reason') or review_status.get('last_error_category') or workflow.get('stop_reason'))
            if row['status'] in {'paused','failed','canceled'} else None,
        "query": row["user_query"],
        "status": row["status"],
        'dispatch_status': row.get('dispatch_status'),
        'planned_model': redact_text(row.get('planned_model') or row.get('checkpoint_model')),
        'last_dispatched_model': redact_text(current_model.get('model')),
        'classification_versions': review_status.get('classification_versions', []),
        "runtime_status": ('running' if row['status']=='running' and row['durable_execution_active']
                           and review_status.get('runtime_status') in {'retryable_failed','terminal_failed'}
                           and not (review_status.get('budget_state') or {}).get('hard_stop_reason')
                           else review_status.get('runtime_status')),
        "report": row["final_report"],
        'delivery_view': delivery_view,
        "citations": citations,
        "agent_trace": json.loads(row["agent_trace"]) if isinstance(row["agent_trace"], str) else row["agent_trace"],
        "tool_audit_summary": review_status.get("tool_audit_summary", {}),
        'ingestion':review_status.get('ingestion'),
        "skill_context": _json_object(row.get("skill_context")),
        'method_usage':method_usage,
        "organization_research": review_status.get("organization_research"),
        "organization_result": review_status.get("organization_result"),
        'query_understanding': review_status.get('query_understanding'),
        'plan_manifest': review_status.get('plan_manifest'),
        'plan_history': review_status.get('plan_history', []),
        'research_method_status': _json_object(row.get('research_method_status')) or review_status.get('research_method_status'),
        'iteration_control': review_status.get('iteration_control'),
        'planning_policy': review_status.get('planning_policy'),
        'workflow_failure':projection(review_status.get('workflow_failure')),
        'operational_events':projection(review_status.get('operational_events',[])),
        'report_audit': review_status.get('final_report_audit'),
        'report_sha256': report_sha256,
        'audit_status': (MANUAL_DRAFT if manual_draft and review_status.get("report_sha256") == report_sha256
                         else review_status.get('audit_status') if review_status.get('final_report_audit')
                         else 'unaudited'),
        'report_editorial': review_status.get('report_editorial'),
        'budget_state': effective_budget or None,
        "execution_plan": _json_object(row.get("execution_plan")),
        'analysis_progress':{'phase':workflow.get('active_phase'),'status':workflow.get('status'),
            **({'reading_selection':{'selected_count':len(workflow['representative_reading']['selected_output_ids']),
                'accepted_count':workflow['representative_reading']['accepted_output_count']}}
                if workflow.get('representative_reading') else {}),
            'stop_reason':workflow.get('stop_reason') if workflow.get('status')=='paused' else None,
            'last_admission':projection(phase_admission),
            'completed_steps':len(workflow.get('completed') or {}),
            'phases':[{'phase':phase,'status':'completed' if phase in (workflow.get('completed') or {}) else
                'paused' if workflow.get('status')=='paused' else 'running',
                'attempts':attempts,'summary':redact_text(str(((workflow.get('completed') or {}).get(phase) or {}).get('analysis_text') or '')[:320])}
                for phase,attempts in sorted((workflow.get('attempts') or {}).items(),key=phase_order)[:100]]} if workflow else None,
        'analysis_recovery_available':can_continue_analysis and not analysis_blocked_by_billing,
        'analysis_billing_recovery_available':can_continue_analysis and analysis_blocked_by_billing,
        'report_recovery_available':bool(row['status'] in {'failed','paused'} and workflow.get('status')=='completed'
            and review_status.get('output_stage')=='report' and review_status.get('report_payload_kind')=='partial_response'
            and (((review_status.get('organization_result') or {}).get('module_report') or {}).get('issues')
                or review_status.get('last_error_category')=='llm_stream_interrupted'
                or retryable_contract(review_status,context))
            and int(row.get('report_resume_attempts') or 0)<1),
        'audit_recovery_available':bool(row['status']=='paused' and workflow.get('status')=='completed'
            and review_status.get('output_stage')=='report' and review_status.get('report_payload_kind')=='report'
            and review_status.get('reason')=='final_audit_incomplete'
            and bool((review_status.get('final_report_audit') or {}).get('audit_incomplete'))
            and not (review_status.get('disclosure') or {}).get('requires_reaudit')
            and has_model_allowance
            and int(row.get('audit_resume_attempts') or 0)<1),
        "created_at": row["created_at"].isoformat(),
        "completed_at": row["completed_at"].isoformat() if row["completed_at"] else None,
    }
    # Reflect owner progress continuation in the workbench; the POST route
    # still performs authoritative binding, lease and allowance checks.
    continuation_root=_json_object(row.get('root_session'))
    from app.research_source_adjustments import source_adjustments_available
    result['source_adjustments_available'] = source_adjustments_available({'session':continuation_root,
        'status':result['status'],'runtime_status':result['runtime_status'],'dag':result['execution_plan'],
        'plan_manifest':row.get('has_source_adjustment_plan'),'analysis_workflow':workflow,
        'organization_research':result['organization_research'],
        'pending_approvals':bool(review_status.get('pending_approval_count'))})
    result['source_adjustments'] = review_status.get('source_adjustments')
    continuation_result=review_status.get('organization_result') or {}
    continuation_sections=set(continuation_result.get('report_section_drafts') or {})
    continuation_record=continuation_result.get('module_report') or {}
    issue_baseline=continuation_root.get('report_continuation_contract_issues')
    if issue_baseline is None and continuation_record.get('repair_history'):
        issue_baseline=len(continuation_record['repair_history'][0].get('issues') or [])
    progress=(continuation_sections>set(continuation_root.get('report_continuation_sections') or [])
        or issue_baseline is not None and len(continuation_record.get('issues') or [])<issue_baseline)
    if (row['status'] in {'failed','paused'} and workflow.get('status')=='completed'
            and continuation_sections and progress and review_status.get('reason') in {
                'section_evidence_bundle_exceeds_context','section_repair_original_allowance_insufficient',
                'section_writing_original_allowance_insufficient','report_contract_invalid'}
            and review_status.get('retryable') is not False
            and (not public_progress(context) or review_status.get('reason')!='report_contract_invalid'
                 or int(row.get('report_resume_attempts') or 0)<1)
            and has_model_allowance):
        result['report_recovery_available']=True
    if review_status.get('reason') in {'report_contract_invalid','final_report_needs_revision'} and public_progress(context):
        result['report_recovery_available']=(pause_diagnosis or {}).get('action')=='report'
    if interrupted_state:
        from app.research_interruption import acquisition_resume_node,planner_throttling_repair,budget_checkpoint_node
        checkpoint=budget_checkpoint_node(interrupted_state)
        result['budget_recovery_available']=bool(checkpoint and not row.get('durable_execution_active'))
        result['interruption_recovery_available']=acquisition_resume_node(
            {'status':row['status'],'execution_id':row['execution_id'],'created_at':row['created_at'],
                'last_heartbeat_at':row.get('execution_heartbeat'),'durable_execution_active':row.get('durable_execution_active')},interrupted_state,
            review_status.get('budget_state') or {}) is not None
        if result['interruption_recovery_available']:
            result['interruption_recovery_reason']=('search_retry' if checkpoint and review_status.get('reason')=='no_evidence'
                else 'budget_checkpoint' if checkpoint else 'planner_rate_limited' if planner_throttling_repair(
                {'status':row['status'],'execution_id':row['execution_id']},interrupted_state) else 'worker_interrupted')
    safe = await asyncio.to_thread(research_result_projection, result)
    safe['export_view'] = _report_export_view(safe)
    safe['restart_parameters']={'query':row['user_query'],**{key:restart_source[key] for key in (
        'channels','max_revision','output_length','use_internal_docs','rag_group',
        'enabled_skill_ids','disabled_skill_ids','skill_tenant_id','skill_project_id','query_options','delivery','planning_policy',
        'organization_research') if key in restart_source}}
    if restart_source.get('budget_limits'):
        try:
            safe['restart_parameters']['budget_limits']=ResearchLimits.model_validate(restart_source['budget_limits']).model_dump()
        except ValueError:
            pass  # Legacy extensions can exceed new-task limits.
    return safe


@router.post('/{session_id}/layout-preview')
async def preview_report_layout(session_id:uuid.UUID, delivery:DeliveryRequest, principal:Principal=principal_dependency):
    """Preview one owner's completed report against a declarative layout, without a model or writes."""
    if delivery.layout is None:
        raise HTTPException(422,'layout_preview_requires_layout')
    retained=await get_research_result(str(session_id),principal)
    if retained.get('status')!='completed' or not retained.get('report'):
        raise HTTPException(409,'layout_preview_requires_completed_report')
    understanding=deepcopy(retained.get('query_understanding') or {})
    snapshot=delivery.model_dump(mode='json')
    understanding['delivery']={**snapshot,'descriptor_id':identity(snapshot)}
    from app.research_delivery import build_delivery_view
    view=build_delivery_view(task_id=str(session_id),execution_id=retained.get('execution_id'),
        query=retained.get('query') or '',report=retained['report'],citations=retained.get('citations') or [],
        understanding=understanding,organization_result=retained.get('organization_result'),audit=retained.get('report_audit'),
        source_media=(retained.get('delivery_view') or {}).get('source_media'))
    return projection({'binding':view['layout_binding'],'charts':view['charts'],
        'effects':{'model_calls':0,'network_calls':0,'permissions_changed':False}})


async def _source_download_state(session_id, principal, *, allow_draft: bool = False):
    from app.research_delivery import MANUAL_DRAFT
    from app.source_media import owned_delivery_snapshot

    retained = await get_research_result(str(session_id), principal)
    view = retained.get('delivery_view') or {}
    manual = retained.get('audit_status') == MANUAL_DRAFT
    if (retained.get('status') != 'completed' or not retained.get('report') or not view
            or (manual and not allow_draft)
            or (not manual and not view.get('delivery_complete'))
            or (retained.get('disclosure') or {}).get('requires_reaudit')
            or (view.get('source_media') or {}).get('status') == 'blocked'):
        raise HTTPException(409, 'source_package_report_not_deliverable')
    try:
        state = await owned_delivery_snapshot(session_id, _principal_id(principal),
            execution_id=retained.get('execution_id'), report=retained['report'])
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return retained, state


@router.get('/{session_id}/source-assets/{asset_id}')
async def download_original_source(session_id:uuid.UUID,asset_id:uuid.UUID,principal:Principal=principal_dependency):
    from fastapi.responses import Response
    from app.db.source_assets import current_original
    _,state=await _source_download_state(session_id,principal)
    evidence=next((item for item in state.get('collected_evidence',[]) if
        str(((item.get('acquisition') or {}).get('source_asset') or {}).get('asset_id'))==str(asset_id)),None)
    if evidence is None:raise HTTPException(404,'source_asset_not_found')
    try:
        pool=await get_db_pool()
        async with pool.acquire() as conn:
            original=await current_original(conn,session_id,_principal_id(principal),evidence)
    except ValueError as error:raise HTTPException(409,str(error)) from error
    return Response(original['original_bytes'],media_type='application/pdf',headers={
        'Content-Disposition':f'attachment; filename="original-{asset_id}.pdf"',
        'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


@router.get('/{session_id}/source-package')
async def download_source_package(session_id:uuid.UUID,principal:Principal=principal_dependency):
    from fastapi.responses import Response
    from app.db.source_assets import current_original
    from app.source_package import build_source_package
    retained,state=await _source_download_state(session_id,principal)
    originals=[];seen=set()
    pool=await get_db_pool()
    try:
        async with pool.acquire() as conn:
            for evidence in state.get('collected_evidence',[]):
                asset=(evidence.get('acquisition') or {}).get('source_asset') or {}
                if asset.get('status')!='retained' or asset.get('asset_id') in seen:continue
                original=await current_original(conn,session_id,_principal_id(principal),evidence)
                originals.append(original);seen.add(asset['asset_id'])
        payload=await asyncio.to_thread(build_source_package,retained['export_view'],state,originals)
        # Permission changes while assembling cannot release an outdated packet.
        from app.source_media import owned_delivery_snapshot
        await owned_delivery_snapshot(session_id,_principal_id(principal),execution_id=retained.get('execution_id'))
    except ValueError as error:raise HTTPException(409,str(error)) from error
    return Response(payload,media_type='application/zip',headers={
        'Content-Disposition':f'attachment; filename="research-{session_id}-sources.zip"',
        'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


@router.get('/{session_id}/report.pdf')
async def download_report_pdf(session_id:uuid.UUID,part:Literal['main','appendix']='main',
        principal:Principal=principal_dependency, allow_draft: bool = False):
    from fastapi.responses import Response
    from app.report_pdf import export_pdf
    from app.source_media import owned_delivery_snapshot
    retained,_=await _source_download_state(session_id,principal,allow_draft=allow_draft)
    try:
        payload=await asyncio.to_thread(export_pdf,_publication_view(session_id, retained),part)
        await owned_delivery_snapshot(session_id,_principal_id(principal),
            execution_id=retained.get('execution_id'),report=retained['report'])
    except ValueError as error:raise HTTPException(409,str(error)) from error
    return Response(payload,media_type='application/pdf',headers={
        'Content-Disposition':f'attachment; filename="research-{session_id}-{part}.pdf"',
        'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


def _publication_view(session_id: uuid.UUID, retained: dict) -> dict:
    view = retained['delivery_view']
    if (str(view.get('task_id')) != str(session_id)
            or str(view.get('execution_id')) != str(retained.get('execution_id'))):
        raise HTTPException(409, 'source_media_task_binding_changed')
    from app.research_delivery import MANUAL_DRAFT, draft_render_input
    if retained.get('audit_status') == MANUAL_DRAFT:
        return draft_render_input(view)
    return view


@router.get('/{session_id}/report.pptx')
async def download_report_pptx(session_id:uuid.UUID,principal:Principal=principal_dependency, allow_draft: bool = False):
    """IMP-P2-1: Controlled PPTX export of an authorized delivery snapshot."""
    from fastapi.responses import Response
    from app.report_pptx import export_report_pptx
    from app.source_media import owned_delivery_snapshot
    retained,_=await _source_download_state(session_id,principal,allow_draft=allow_draft)
    try:
        view=_publication_view(session_id, retained)
        assets=((view.get('drawing') or {}).get('assets') if isinstance(view,dict) else None) or []
        layout=(view.get('layout_binding') or {}).get('layout') or view.get('layout')
        payload=await asyncio.to_thread(export_report_pptx,view,layout=layout,figure_assets=assets)
        await owned_delivery_snapshot(session_id,_principal_id(principal),
            execution_id=retained.get('execution_id'),report=retained['report'])
    except ValueError as error:raise HTTPException(409,str(error)) from error
    return Response(payload,media_type='application/vnd.openxmlformats-officedocument.presentationml.presentation',headers={
        'Content-Disposition':f'attachment; filename="research-{session_id}.pptx"',
        'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


@router.get('/{session_id}/report.{extension}')
async def download_publication(session_id: uuid.UUID, extension: Literal['md', 'html', 'tex', 'tex.pdf', 'tex.zip'],
                               style: Literal['panorama', 'ieee'] = 'panorama',
                               principal: Principal = principal_dependency, allow_draft: bool = False):
    """A2AB-05/08: publish an authorized report or explicitly render a disclosed draft."""
    from fastapi.responses import Response
    from app.report_publication import export_publication
    from app.source_media import owned_delivery_snapshot

    if style == 'ieee' and extension in {'html', 'md'}:
        raise HTTPException(422, 'unsupported_publication_style')
    retained, _ = await _source_download_state(session_id, principal,
        allow_draft=allow_draft and extension != 'tex.pdf')
    try:
        payload = await asyncio.to_thread(
            export_publication, _publication_view(session_id, retained), extension, style=style
        )
        await owned_delivery_snapshot(session_id, _principal_id(principal),
            execution_id=retained.get('execution_id'), report=retained['report'])
    except ValueError as error:
        code = str(error)
        status = {'tex_engine_unavailable': 503, 'tex_compile_busy': 503, 'tex_compile_timeout': 504,
                  'tex_compile_failed': 422, 'publication_output_limit': 413, 'publication_text_limit': 413,
                  'publication_image_limit': 413}.get(code, 409)
        raise HTTPException(status, code) from error
    media = {'md': 'text/markdown', 'html': 'text/html', 'tex': 'application/x-tex',
             'tex.pdf': 'application/pdf', 'tex.zip': 'application/zip'}
    return Response(payload, media_type=media[extension], headers={
        'Content-Disposition': f'attachment; filename="research-{session_id}.{extension}"',
        'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


@router.get('/preferences/me')
async def get_my_research_preferences(principal:Principal=principal_dependency):
    pool=await get_db_pool()
    async with pool.acquire() as conn:
        return await load_user_preference(conn, principal.id)


async def _change_preferences(principal, event):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        try:
            return await change_preference(conn, principal.id, event)
        except LookupError as error:
            raise HTTPException(404, str(error)) from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from None


@router.put('/preferences/me')
async def update_my_research_preferences(body: PreferenceUpdate, principal:Principal=principal_dependency):
    return await _change_preferences(principal, body)


@router.post('/preferences/me/feedback')
async def record_export_feedback(body: ExportFeedback | SuggestionDecision, principal:Principal=principal_dependency):
    return await _change_preferences(principal, body)


@router.get("/{session_id}/tool-calls", response_model=list[ToolCallAuditRecord])
async def get_research_tool_calls(session_id: str, principal: Principal = principal_dependency):
    """Get persisted per-call tool audit rows for a research session."""
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        session_exists = await conn.fetchrow(
            "SELECT id FROM research_sessions WHERE id = $1::uuid AND owner_id = $2::uuid",
            session_id, _principal_id(principal),
        )
        if not session_exists:
            raise HTTPException(status_code=404, detail="Session not found")

        rows = await conn.fetch(
            """
            SELECT call_id, session_id, node_id, agent_type, tool_name,
                   args_json, args_hash, status, error_category, error_message,
                   retry_count, result_summary, result_hash, tokens_used, cost_usd,
                   decision_id, approved_by, server_fingerprint, safety_json, usage_source, estimated,
                   started_at, completed_at, created_at
            FROM tool_call_audit
            WHERE session_id = $1::uuid
              AND EXISTS (
                  SELECT 1 FROM research_sessions
                  WHERE id = $1::uuid AND owner_id = $2::uuid
              )
            ORDER BY created_at ASC, call_id ASC
            """,
            session_id,
            _principal_id(principal),
        )

    result: list[ToolCallAuditRecord] = []
    for row in rows:
        result.append(ToolCallAuditRecord(
            call_id=row["call_id"],
            session_id=str(row["session_id"]),
            node_id=row["node_id"],
            agent_type=row["agent_type"],
            tool_name=row["tool_name"],
            args_json=projection(_json_object(row["args_json"])),
            args_hash=row["args_hash"],
            status=row["status"],
            error_category=row["error_category"],
            error_message=redact_text(row["error_message"]),
            retry_count=int(row["retry_count"] or 0),
            result_summary=redact_text(row["result_summary"]),
            result_hash=row["result_hash"],
            tokens_used=int(row["tokens_used"] or 0),
            cost_usd=float(row["cost_usd"] or 0.0),
            decision_id=row["decision_id"],
            approved_by=row["approved_by"],
            server_fingerprint=row["server_fingerprint"],
            safety_json=projection(_json_object(row["safety_json"])),
            usage_source=row["usage_source"],
            estimated=bool(row["estimated"]),
            started_at=row["started_at"].isoformat() if row["started_at"] else None,
            completed_at=row["completed_at"].isoformat() if row["completed_at"] else None,
            created_at=row["created_at"].isoformat() if row["created_at"] else None,
        ))
    return result


def _extract_resume_invariants_args(snapshot: dict[str, Any], review: dict[str, Any] | None = None) -> dict[str, Any]:
    """Collect expected auth/policy/skill/source digests from a paused checkpoint for A2AB-11-T4 verification."""
    rev = review or snapshot.get("review_status") or {}
    expected_auth = rev.get("auth_version") or (snapshot.get("session") or {}).get("auth_version")
    expected_policy = rev.get("policy_version") or (snapshot.get("guardrail_decision") or {}).get("policy_version")
    skill_digests: dict[str, str] = {}
    for item in (snapshot.get("skill_context") or {}).get("resolved_skills") or []:
        if isinstance(item, dict) and item.get("slug") and item.get("content_identity"):
            skill_digests[str(item["slug"])] = str(item["content_identity"])
    source_ids: list[str] = []
    for ev in snapshot.get("collected_evidence") or []:
        if isinstance(ev, dict):
            sid = (ev.get("acquisition") or {}).get("source_document_id")
            if sid:
                source_ids.append(str(sid))
    # Only frozen task/approval metadata is authoritative. Do not derive the
    # expected value from the current registry or model-provided tool arguments.
    digests = {}
    def remember(server, value):
        if not server or not isinstance(value, str) or not value:
            raise HTTPException(409, "resume_mcp_identity_missing")
        if digests.setdefault(str(server), value) != value:
            raise HTTPException(409, "resume_mcp_identity_conflict")

    for container in (snapshot, snapshot.get("session") or {}, snapshot.get("review_status") or {}, rev):
        for server, digest in (container.get("approved_mcp_digests") or {}).items():
            remember(server, digest)
    for item in [*(snapshot.get("pending_approvals") or []), *(snapshot.get("approval_decisions") or [])]:
        payload = item.get("request_payload") or {}
        if payload.get("server_id"):
            remember(payload["server_id"], item.get("approved_manifest_sha256") or payload.get("pinned_manifest_sha256")
                     or payload.get("manifest_digest") or payload.get("server_fingerprint"))
    for history in snapshot.get("tool_histories") or []:
        for call in history.get("tool_calls") or []:
            safety = call.get("safety_json") or {}
            if safety.get("mcp_server_id"):
                remember(safety["mcp_server_id"], safety.get("approved_manifest_sha256") or call.get("server_fingerprint"))
    for ev in snapshot.get("collected_evidence") or []:
        meta = ev.get("acquisition") or {}
        if meta.get("server_id") and meta.get("server_id") not in digests and meta.get("server_fingerprint"):
            remember(meta["server_id"], meta.get("manifest_digest") or meta["server_fingerprint"])
    return {
        "expected_mcp_digests": digests or None,
        "expected_auth_version": int(expected_auth) if expected_auth is not None else None,
        "expected_policy_version": str(expected_policy) if expected_policy else None,
        "expected_skill_digests": skill_digests or None,
        "referenced_source_ids": list(dict.fromkeys(source_ids)) or None,
    }


@router.get("/{session_id}/approvals", response_model=list[ApprovalRequestRecord])
async def get_research_approvals(session_id: str, principal: Principal = principal_dependency):
    """Get server-rendered, redacted approval requests bound to 3-tuple actionDigest (A2AB-06 / ASI09)."""
    from app.security.dlp import redact_payload
    from app.tools.contracts import compute_action_digest, render_approval_summary

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        session_row = await conn.fetchrow(
            """SELECT s.id, r.state_snapshot_json
               FROM research_sessions s LEFT JOIN session_runtime_state r ON r.session_id = s.id
               WHERE s.id = $1::uuid AND s.owner_id = $2::uuid""",
            session_id,
            _principal_id(principal),
        )
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")
        snapshot = _json_object(session_row["state_snapshot_json"])
        task_revision = int(snapshot.get("revision_count", 0) or 0)
        pending_map = {
            item.get("approval_id"): item
            for item in (snapshot.get("pending_approvals") or [])
            if isinstance(item, dict) and item.get("approval_id")
        }
        rows = await conn.fetch(
            """
            SELECT approval_id, session_id, node_id, tool_name, risk_level, reason,
                   request_payload_json, status, requested_at, resolved_at, resolved_by, comment
            FROM approval_requests
            WHERE session_id = $1::uuid
              AND EXISTS (
                  SELECT 1 FROM research_sessions
                  WHERE id = $1::uuid AND owner_id = $2::uuid
              )
            ORDER BY requested_at ASC, approval_id ASC
            """,
            session_id,
            _principal_id(principal),
        )
    records: list[ApprovalRequestRecord] = []
    for row in rows:
        raw_payload = _json_object(row["request_payload_json"])
        safe_payload = redact_payload(projection(raw_payload), redact_pii=True)
        bound = pending_map.get(row["approval_id"]) or {}
        policy_ver = str(bound.get("policy_version") or (snapshot.get("plan_manifest") or {}).get("plan_version") or "v1")
        auth_ver = int(bound.get("auth_version") or (snapshot.get("session") or {}).get("auth_version") or getattr(principal, "session_version", 1) or 1)
        digest = bound.get("action_digest") or raw_payload.get("action_digest") or compute_action_digest(
            session_id=str(row["session_id"]),
            node_id=str(row["node_id"] or ""),
            tool_name=str(row["tool_name"]),
            request_payload=raw_payload,
            task_revision=task_revision,
            auth_version=auth_ver,
            policy_version=policy_ver,
        )
        rendered = raw_payload.get("rendered_summary") or render_approval_summary(
            node_id=str(row["node_id"] or ""),
            tool_name=str(row["tool_name"]),
            request_payload=safe_payload,
            reason=str(row["reason"] or "action_requires_approval"),
            risk_level=str(row["risk_level"] or "high"),
        )
        rendered = redact_payload(rendered, redact_pii=True)
        records.append(
            ApprovalRequestRecord(
                approval_id=row["approval_id"],
                session_id=str(row["session_id"]),
                node_id=row["node_id"],
                tool_name=row["tool_name"],
                risk_level=row["risk_level"],
                reason=redact_text(row["reason"]),
                request_payload_json=safe_payload,
                rendered_summary_json=rendered,
                action_digest=str(digest),
                task_revision=task_revision,
                expires_at=raw_payload.get("expires_at") or bound.get("expires_at"),
                consumed_at=raw_payload.get("consumed_at") or bound.get("consumed_at"),
                status=row["status"],
                requested_at=row["requested_at"].isoformat() if row["requested_at"] else None,
                resolved_at=row["resolved_at"].isoformat() if row["resolved_at"] else None,
                resolved_by=row["resolved_by"],
                comment=redact_text(row["comment"]),
            )
        )
    return records


@router.post("/{session_id}/approvals/{approval_id}")
async def resolve_research_approval(
    session_id: str,
    approval_id: str,
    request: ApprovalActionRequest,
    http_request: Request,
    principal: Principal = principal_dependency,
    background_tasks: BackgroundTasks = None,
):
    """Resolve one bound decision with 3-tuple actionDigest, revision fencing, and 4-point resume drift gate (A2AB-06/11)."""
    from app.api.admin import is_kill_switch_active
    from app.governance.runtime import verify_resume_invariants
    from app.graph.approval import resume_approved_state
    from app.security.dlp import redact_payload
    from app.tools.contracts import compute_action_digest

    ks_active, ks_reason = is_kill_switch_active(owner_id=_principal_id(principal), session_id=session_id)
    if ks_active:
        raise HTTPException(status_code=503, detail=ks_reason or "kill_switch_active")

    expected_rev = request.expected_revision
    if expected_rev is None:
        raw_if_match = (http_request.headers.get("if-match") or "").strip().strip('"')
        if raw_if_match.isdigit():
            expected_rev = int(raw_if_match)

    pool = await get_db_pool()
    state_snapshot = None
    approval_payload = None
    computed_digest = None
    resolved_status = "approved" if request.action == "approve" else "rejected"
    execution_id = str(uuid.uuid4())
    async with pool.acquire() as conn, conn.transaction():
        session = await conn.fetchrow(
            """SELECT s.status, s.execution_id, s.review_status, r.state_snapshot_json
               FROM research_sessions s LEFT JOIN session_runtime_state r ON r.session_id = s.id
               WHERE s.id = $1::uuid AND s.owner_id = $2::uuid FOR UPDATE OF s""",
            session_id, principal.id,
        )
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        approval = await conn.fetchrow(
            """SELECT approval_id, session_id, node_id, tool_name, status, request_payload_json
               FROM approval_requests WHERE approval_id = $1 AND session_id = $2::uuid FOR UPDATE""",
            approval_id, session_id,
        )
        if not approval:
            raise HTTPException(status_code=404, detail="Approval request not found")
        if approval["status"] not in {"pending", "awaiting_approval"}:
            raise HTTPException(status_code=409, detail="Approval request already resolved")
        snapshot = _json_object(session["state_snapshot_json"])
        approval_payload = _json_object(approval["request_payload_json"])
        pending = {item["approval_id"]: item for item in snapshot.get("pending_approvals", [])}
        bound = pending.get(approval_id)
        if (session["status"] != "paused" or not bound
                or snapshot.get("session", {}).get("execution_id") != (str(session["execution_id"]) if session["execution_id"] else None)
                or bound.get("request_payload") != approval_payload):
            raise HTTPException(status_code=409, detail="approval_checkpoint_unavailable")
        if approval_payload.get("consumed_at") or bound.get("consumed_at"):
            raise HTTPException(status_code=409, detail="approval_already_consumed")
        raw_exp = approval_payload.get("expires_at") or bound.get("expires_at")
        if raw_exp:
            try:
                from datetime import datetime as _dt

                if utc_now_naive() > _dt.fromisoformat(str(raw_exp)):
                    raise HTTPException(status_code=409, detail="approval_expired")
            except ValueError:
                raise HTTPException(status_code=409, detail="approval_expired") from None

        current_revision = int(snapshot.get("revision_count", 0) or 0)
        if expected_rev is not None and expected_rev != current_revision:
            raise HTTPException(status_code=409, detail="approval_revision_mismatch")

        policy_ver = str(bound.get("policy_version") or (snapshot.get("plan_manifest") or {}).get("plan_version") or "v1")
        auth_ver = int(bound.get("auth_version") or (snapshot.get("session") or {}).get("auth_version") or getattr(principal, "session_version", 1) or 1)
        computed_digest = bound.get("action_digest") or approval_payload.get("action_digest") or compute_action_digest(
            session_id=str(session_id),
            node_id=str(approval["node_id"] or bound.get("node_id") or ""),
            tool_name=str(approval["tool_name"]),
            request_payload=approval_payload,
            task_revision=current_revision,
            auth_version=auth_ver,
            policy_version=policy_ver,
        )
        if request.action_digest and request.action_digest != computed_digest:
            raise HTTPException(status_code=409, detail="approval_action_digest_mismatch")

        # Validate before committing a decision, including the rejected case.
        proposed = {
            key: {
                **item,
                "status": resolved_status if key == approval_id else "approved",
                **({"action_digest": computed_digest} if key == approval_id else {}),
            }
            for key, item in pending.items()
        }
        try:
            resume_approved_state(snapshot, proposed, owner_id=principal.id, session_id=session_id)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=409, detail="invalid_approval_checkpoint") from exc
        await conn.execute(
            """UPDATE approval_requests SET status = $1, resolved_at = $2, resolved_by = $3, comment = $4
               WHERE approval_id = $5 AND session_id = $6::uuid AND status IN ('pending', 'awaiting_approval')""",
            resolved_status, utc_now_naive(), principal.username, request.comment, approval_id, session_id,
        )
        rows = await conn.fetch(
            "SELECT approval_id, status, request_payload_json, resolved_at, resolved_by, comment FROM approval_requests WHERE session_id = $1::uuid",
            session_id,
        )
        resolutions = {
            row["approval_id"]: {
                "status": row["status"],
                "request_payload": _json_object(row["request_payload_json"]),
                "resolved_by": row.get("resolved_by"),
                "comment": row.get("comment"),
                **({"action_digest": computed_digest} if row["approval_id"] == approval_id else {}),
            }
            for row in rows
            if row["approval_id"] in pending
        }
        if all(key in resolutions and resolutions[key]["status"] in {"approved", "rejected"} for key in pending):
            inv_kwargs = _extract_resume_invariants_args(snapshot, _json_object(session["review_status"]))
            invariants = await verify_resume_invariants(conn, session_id, _principal_id(principal), **inv_kwargs)
            if not invariants["ok"]:
                raise HTTPException(
                    status_code=409,
                    detail={"category": "resume_invariant_drift", "drifts": invariants["drifts"]},
                )
            try:
                state_snapshot = resume_approved_state(snapshot, resolutions, owner_id=principal.id, session_id=session_id)
            except (ValueError, KeyError, TypeError) as exc:
                raise HTTPException(status_code=409, detail="invalid_approval_checkpoint") from exc
            from app.planning_control import rebind_checkpoint_plan,PlanningError
            try:rebind_checkpoint_plan(state_snapshot,execution_id,state_snapshot['session']['execution_id'])
            except PlanningError as error:raise HTTPException(409,error.category) from None
            state_snapshot.setdefault('review_status',{}).update(plan_manifest=state_snapshot.get('plan_manifest'),plan_history=state_snapshot.get('plan_history'))
            state_snapshot["session"]["execution_id"] = execution_id
            await conn.execute(
                "UPDATE research_sessions SET status = 'running', completed_at = NULL, execution_id = $3::uuid, updated_at = NOW() WHERE id = $1::uuid AND owner_id = $2::uuid",
                session_id, principal.id, execution_id,
            )
            await conn.execute(
                "UPDATE session_runtime_state SET state_snapshot_json = $2::jsonb, runtime_status = 'running', public_status = 'running', pending_approval_count = 0 WHERE session_id = $1::uuid",
                session_id, dumps_json(state_snapshot),
            )
        if state_snapshot is not None:
            from app.research_jobs import enqueue
            await enqueue(conn,
                session_id=session_id,query=state_snapshot['user_query'],
                max_revision=int(state_snapshot.get('session',{}).get('max_revisions',3)),
                user_confirmed=bool(state_snapshot.get('user_confirmed',False)),
                use_internal_docs=bool(state_snapshot.get('use_internal_docs',False)),
                rag_group=state_snapshot.get('rag_group'),output_length=state_snapshot.get('output_length','medium'),
                skill_context=state_snapshot['skill_context'],owner_id=principal.id,
                channels=state_snapshot.get('session',{}).get('channels',[]),
                resume_state=state_snapshot,execution_id=execution_id)
    return {
        "approval_id": approval_id,
        "session_id": session_id,
        "status": resolved_status,
        "approved_by": principal.username,
        "action_digest": computed_digest,
        "request_payload": redact_payload(projection(approval_payload), redact_pii=True),
        "resumed": state_snapshot is not None,
    }


# ==============================================================
# Background Workflow Execution
# ==============================================================

class AnalysisResumeRequest(BaseModel):
    billing_resolved_for_execution_id: uuid.UUID | None = None


@router.post('/{session_id}/analysis/resume')
async def resume_research_analysis(session_id: str, background_tasks: BackgroundTasks,
                                   principal: Principal = principal_dependency,
                                   request: AnalysisResumeRequest | None = None):
    """Continue retained questions inside the original root's allowance."""
    return await _resume_retained_synthesis(session_id, background_tasks, principal, stage='analysis',
        billing_resolved_for=request.billing_resolved_for_execution_id if request else None)


@router.post('/{session_id}/resume')
async def resume_user_paused_research(session_id:uuid.UUID,payload:UserResumeRequest,
        background_tasks:BackgroundTasks,principal:Principal=principal_dependency):
    return await _resume_controlled_checkpoint(session_id,payload,background_tasks,principal)


@router.post('/{session_id}/interruption/resume')
async def resume_interrupted_acquisition(session_id:uuid.UUID,payload:CancellationRequest,
        background_tasks:BackgroundTasks,principal:Principal=principal_dependency):
    return await _resume_controlled_checkpoint(session_id,payload,background_tasks,principal,interruption=True)


@router.post('/{session_id}/discovery/resume')
async def resume_retained_discovery(session_id:uuid.UUID,payload:CancellationRequest,
        background_tasks:BackgroundTasks,principal:Principal=principal_dependency):
    return await _resume_controlled_checkpoint(session_id,payload,background_tasks,principal,discovery=True)


async def _resume_controlled_checkpoint(session_id,payload,background_tasks,principal,*,interruption=False,discovery=False):
    from app.api.admin import is_kill_switch_active
    from app.db.research_pause import RESUME_NODES
    from app.governance.runtime import verify_resume_invariants
    from app.graph.compiler import _build_budget_state
    from app.source_lifecycle import current_synthesis_state
    from app.db.execution_control import task_budget
    from app.research_source_adjustments import apply_source_adjustments, source_adjustments_available
    from datetime import UTC,datetime
    session_id=str(session_id); owner=_principal_id(principal)
    ks_active, ks_reason = is_kill_switch_active(owner_id=owner, session_id=session_id)
    if ks_active:
        raise HTTPException(status_code=503, detail=ks_reason or "kill_switch_active")
    pool=await get_db_pool()
    async with pool.acquire() as conn:
        record=await conn.fetchrow('''SELECT s.status,s.execution_id,s.created_at,s.review_status,
            s.request_payload->'query_options'->>'target_source_cap' AS explicit_source_cap,
            s.total_tokens,s.total_cost_usd,r.state_snapshot_json,r.checkpoint_seq,r.last_heartbeat_at,
            EXISTS(SELECT 1 FROM research_execution_jobs j WHERE j.execution_id=s.execution_id
                AND j.status='running' AND j.lease_until>NOW()) AS durable_execution_active
            FROM research_sessions s JOIN session_runtime_state r ON r.session_id=s.id
            WHERE s.id=$1::uuid AND s.owner_id=$2::uuid''',session_id,owner)
        if not record:raise HTTPException(404,'resume_task_not_found')
        inv_kwargs = _extract_resume_invariants_args(_json_object(record['state_snapshot_json']), _json_object(record['review_status']))
        invariants = await verify_resume_invariants(conn, session_id, owner, **inv_kwargs)
        if not invariants['ok']:
            raise HTTPException(status_code=409, detail={'category': 'resume_invariant_drift', 'drifts': invariants['drifts']})
        budget=await receipt_budget(conn,session_id,owner,task_budget(record))
    state=deepcopy(_json_object(record['state_snapshot_json']))
    root=state.get('session') or {}; review=_json_object(record['review_status'])
    control=review.get('user_control') or {}; node=root.get('user_resume_node')
    discussion = isinstance(payload, UserResumeRequest) and payload.discussion_id is not None
    discussion_report = state.get('final_report') if discussion else None
    adjust_sources = isinstance(payload, UserResumeRequest) and bool(
        discussion or payload.add_source_urls or payload.exclude_evidence_ids)
    editing_discovery = adjust_sources and state.get('runtime_status') != 'user_paused' and source_adjustments_available(state)
    if discussion:
        if (interruption or discovery or record['durable_execution_active'] or record['status'] != 'paused'
                or state.get('status') != 'paused' or state.get('runtime_status') != 'report_paused'):
            raise HTTPException(409, 'resume_checkpoint_not_recoverable')
        editing_discovery = True
    if editing_discovery:
        node='dag_executor'
    checkpoint = None
    if interruption:
        from app.research_interruption import acquisition_resume_node, budget_checkpoint_node
        node=acquisition_resume_node(record,state,budget)
        if node is None:raise HTTPException(409,'resume_interruption_not_available')
        checkpoint = budget_checkpoint_node(state)
    if discovery:
        from app.discovery_handoff import discovery_gap_recoverable
        from app.recovery_policy import ROOT_RECOVERY_LIMIT
        if (record['status'] != 'paused' or not discovery_gap_recoverable(state)
                or record['durable_execution_active']
                or int(root.get('automatic_recovery_attempts') or 0) >= ROOT_RECOVERY_LIMIT):
            raise HTTPException(409,'resume_discovery_not_available')
        node='dag_executor'
    if str(record['execution_id'])!=str(payload.execution_id):
        raise HTTPException(409,'resume_execution_changed_reload')
    if ((not interruption and not discovery and not editing_discovery and (record['status']!='paused' or state.get('runtime_status')!='user_paused'
            or control.get('state')!='paused' or control.get('resume_node')!=node))
            or (editing_discovery and record['status']!='paused')
            or node not in RESUME_NODES or state.get('pending_approvals')
            or str(root.get('owner_id'))!=owner or str(state.get('task_id'))!=session_id
            or str(root.get('session_id'))!=session_id
            or str(root.get('execution_id'))!=str(record['execution_id'])):
        raise HTTPException(409,'resume_checkpoint_not_recoverable')
    if any(budget.get(key) for key in ('inflight_model_requests','reserved_inflight_tokens','reserved_inflight_tool_calls')):
        raise HTTPException(409,'resume_receipts_pending')
    current=await current_synthesis_state(state)
    if current.get('collected_evidence')!=state.get('collected_evidence'):
        raise HTTPException(409,'resume_sources_changed')
    try:
        started=datetime.fromisoformat(state.get('created_at') or root['created_at'])
        if started.tzinfo:started=started.astimezone(UTC).replace(tzinfo=None)
        database_start=record['created_at']
        if database_start.tzinfo:database_start=database_start.astimezone(UTC).replace(tzinfo=None)
        started=min(started,database_start)
        if started>utc_now_naive():raise ValueError('future_start')
    except (ValueError,TypeError,KeyError):
        raise HTTPException(409,'resume_original_deadline_unavailable')
    state['created_at']=started.isoformat();state['budget_state']=budget
    budget=_build_budget_state(state)
    if (budget.get('hard_stop_reason') or
            (not budget.get('unlimited') and int(budget.get('used_total_tokens') or 0)>=int(budget.get('max_total_tokens') or 0)) or
            (budget.get('max_cost_usd') is not None and
             float(budget.get('used_cost_usd') or 0)>=float(budget['max_cost_usd']))):
        raise HTTPException(409,'resume_original_allowance_exhausted')
    if (interruption or discovery or adjust_sources) and state.get('model_routing'):
        await bind_owner_model(principal.id)
        from app.model_routing import validate_current
        from app.llm_budget import TokenBudgetExceeded
        try:validate_current(state['model_routing'])
        except TokenBudgetExceeded as error:
            raise HTTPException(409,{'category':error.reason,
                'model_configuration_change':getattr(error,'routing_change',None)}) from None
    if discovery:
        from app.discovery_handoff import prepare_discovery_gap
        from app.graph.compiler import _channel_budget, _effective_tool_allowlist
        calls,seconds=_channel_budget(state,[])
        try:
            state=prepare_discovery_gap(state,remaining_calls=calls,remaining_seconds=seconds,
                allowed_tools=_effective_tool_allowlist(state,state.get('guardrail_decision') or {}))
        except ValueError as error:raise HTTPException(409,str(error)) from None
        root=state['session']
    source_adjustments = None
    if adjust_sources:
        from app.channels.models import ChannelError
        from app.graph.compiler import _channel_budget, _effective_tool_allowlist
        calls, seconds = _channel_budget(state, [])
        try:
            allowed = _effective_tool_allowlist(state, state.get('guardrail_decision') or {})
            if discussion:
                from app.research_source_adjustments import apply_discussion_acquisition
                state['explicit_source_cap'] = record.get('explicit_source_cap')
                state['budget_state'] = budget
                source_adjustments = apply_discussion_acquisition(
                    state, discussion_id=payload.discussion_id, execution_id=str(payload.execution_id),
                    add_urls=payload.add_source_urls, search_query=payload.search_query,
                    remaining_calls=calls, remaining_seconds=seconds, allowed_tools=allowed)
                state.pop('explicit_source_cap', None)
                root = state['session']
                review = state['review_status']
                budget['model_stop_reason'] = None
            else:
                source_adjustments = apply_source_adjustments(state, add_urls=payload.add_source_urls,
                    exclude_ids=payload.exclude_evidence_ids, remaining_calls=calls, remaining_seconds=seconds,
                    allowed_tools=allowed)
        except ChannelError as error:
            raise HTTPException(422, error.category) from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
    execution_id=str(uuid.uuid4())
    from app.planning_control import rebind_checkpoint_plan,PlanningError
    from app.research_interruption import binding_repair,planner_throttling_repair
    throttled_planner=interruption and planner_throttling_repair(record,state)
    recovery_reason='planner_rate_limited' if throttled_planner else 'worker_interrupted'
    if checkpoint:
        from app.research_interruption import prepare_budget_checkpoint
        recovery_reason='search_retry' if review.get('reason')=='no_evidence' else 'budget_checkpoint'
        prepare_budget_checkpoint(state)
        for key in ('pause_diagnosis','blocked','allowed','evidence_count','evidence_status'):
            review.pop(key, None)
        if review.get('workflow_failure'):
            review['operational_events']=[*(review.get('operational_events') or []),review.pop('workflow_failure')][-32:]
    predecessor=((review.get('execution_recovery') or {}).get('previous_execution_id')
        if interruption and binding_repair(record,state) else None)
    try:rebind_checkpoint_plan(state,execution_id,record['execution_id'],recovery_predecessor=predecessor)
    except PlanningError as error:raise HTTPException(409,error.category) from None
    state.update(status='running',runtime_status='running',budget_state=budget)
    state['session']={**root,'status':'running','execution_id':execution_id}
    state['review_status']={**review,'runtime_status':'running','reason':None,'budget_state':budget,
        'user_control':{**control,'state':'resumed','resumed_at':utc_now_naive().isoformat(),
            'resume_request_id':str(payload.request_id),'execution_id':execution_id}}
    state['review_status'].update(plan_manifest=state.get('plan_manifest'),plan_history=state.get('plan_history'))
    if source_adjustments:
        state['review_status']['source_adjustments'] = source_adjustments
    if interruption:
        state['session'].update(user_resume_node=node,
            execution_recovery_attempts=int(root.get('execution_recovery_attempts') or 0)+1)
        if throttled_planner:
            state['session']['planner_recovery']={'reason':'provider_throttled_fixed_workflow','execution_id':execution_id}
        state.update(current_executing_nodes=[],executing_nodes=[],tool_handoffs={},tool_result_envelopes={})
        state['review_status']['user_control']=review.get('user_control')
        state['review_status']['last_error_category']=None
        state['review_status']['execution_recovery']={'reason':recovery_reason,'state':'resumed',
            'previous_execution_id':str(record['execution_id']),'execution_id':execution_id,
            'checkpoint_seq':int(record['checkpoint_seq']),'resume_node':node,
            'previous_outcome_count':len(state.get('node_outcomes') or []),
            'attempts':state['session']['execution_recovery_attempts'],'request_id':str(payload.request_id),
            'at':utc_now_naive().isoformat()}
    if discovery:
        state['session'].update(user_resume_node=node,
            automatic_recovery_attempts=int(root.get('automatic_recovery_attempts') or 0)+1)
        state['review_status']['user_control']=review.get('user_control')
        state['review_status']['automatic_recovery']={'policy':'discovery','status':'running',
            'attempts':state['session']['automatic_recovery_attempts'],'policy_attempts':1,'policy_limit':1,
            'action':'沿已保留的具体成果线索补读全文','previous_execution_id':str(record['execution_id'])}
        state.update(current_executing_nodes=[],executing_nodes=[],tool_handoffs={},tool_result_envelopes={})
    async with pool.acquire() as conn,conn.transaction():
        locked=await conn.fetchrow('''SELECT s.status,s.execution_id,r.checkpoint_seq,r.last_heartbeat_at,
            s.final_report, s.review_status #>> '{evidence_discussion,id}' AS discussion_id
            FROM research_sessions s JOIN session_runtime_state r ON r.session_id=s.id
            WHERE s.id=$1::uuid AND s.owner_id=$2::uuid FOR UPDATE OF s,r''',session_id,owner)
        if (not locked or locked['status']!=record['status'] or locked['execution_id']!=record['execution_id']
                or locked['checkpoint_seq']!=record['checkpoint_seq']):
            raise HTTPException(409,'resume_checkpoint_changed')
        if discussion and (locked['final_report'] != discussion_report or locked['discussion_id'] != payload.discussion_id):
            raise HTTPException(409,'evidence_question_changed')
        if interruption and not checkpoint:
            from app.research_interruption import heartbeat_expired
            from app.execution_control import execution_is_active
            latest_budget=await receipt_budget(conn,session_id,owner,budget)
            if (not heartbeat_expired(locked['last_heartbeat_at']) or execution_is_active(session_id,record['execution_id'])
                    or any(latest_budget.get(key) for key in ('inflight_model_requests','reserved_inflight_tokens','reserved_inflight_tool_calls'))
                    or any(latest_budget.get(key)!=budget.get(key) for key in ('used_total_tokens','used_tool_calls','used_cost_usd'))):
                raise HTTPException(409,'resume_checkpoint_changed')
        if discovery or adjust_sources or checkpoint:
            from app.execution_control import execution_is_active
            latest_budget=await receipt_budget(conn,session_id,owner,budget)
            job_active=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM research_execution_jobs
                WHERE execution_id=$1::uuid AND status='running' AND lease_until>NOW())''',record['execution_id'])
            if (job_active or execution_is_active(session_id,record['execution_id'])
                    or any(latest_budget.get(key) for key in ('inflight_model_requests','reserved_inflight_tokens','reserved_inflight_tool_calls'))
                    or any(latest_budget.get(key)!=budget.get(key) for key in ('used_total_tokens','used_tool_calls','used_cost_usd'))):
                raise HTTPException(409,'resume_checkpoint_changed')
        await conn.execute('''UPDATE research_sessions SET status='running',execution_id=$3::uuid,
            final_report=CASE WHEN $5::boolean THEN NULL ELSE final_report END,
            citations=CASE WHEN $5::boolean THEN '[]'::jsonb ELSE citations END,
            review_status=$4::jsonb,completed_at=NULL,updated_at=NOW()
            WHERE id=$1::uuid AND owner_id=$2::uuid''',session_id,owner,execution_id,dumps_json(state['review_status']),discussion)
        await conn.execute('''UPDATE session_runtime_state SET state_snapshot_json=$2::jsonb,
            public_status='running',runtime_status='running',last_heartbeat_at=NOW()
            WHERE session_id=$1::uuid''',session_id,dumps_json(state))
        from app.research_jobs import enqueue
        await enqueue(conn,session_id=session_id,query=state['user_query'],
            owner_id=owner,execution_id=execution_id,resume_state=state,resume_at='user_resume',
            max_revision=int(root.get('max_revisions',3)),user_confirmed=bool(state.get('user_confirmed')),
            use_internal_docs=bool(state.get('use_internal_docs')),rag_group=state.get('rag_group'),
            output_length=state.get('output_length','medium'),skill_context=state.get('skill_context'),
            channels=root.get('channels',[]))
    await get_sse_manager().begin_run(session_id)
    return {'session_id':session_id,'execution_id':execution_id,'status':'running','resumed':True}


class EvidenceReply(BaseModel):
    model_config = {'extra': 'forbid'}
    execution_id: uuid.UUID | None = None
    discussion_id: str | None = Field(default=None, min_length=1, max_length=100)
    reply: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode='after')
    def require_bound_reply(self):
        from app.disclosure import redact_text
        if self.model_fields_set and (not self.execution_id or not self.discussion_id or not self.reply
                                      or not self.reply.strip() or redact_text(self.reply) != self.reply):
            raise ValueError('invalid_evidence_reply')
        return self


@router.post('/{session_id}/report/resume')
async def resume_research_report(session_id: str, background_tasks: BackgroundTasks,
                                 principal: Principal = principal_dependency, payload: EvidenceReply | None = None):
    """Continue retained research, optionally answering the current evidence question."""
    return await _resume_retained_synthesis(session_id, background_tasks, principal, stage='report',
                                            answer=payload if payload and payload.reply else None)


class ClaimScopeExclusion(BaseModel):
    claim_id: str = Field(min_length=1,max_length=80)
    text: str = Field(min_length=1,max_length=12000)
    category: Literal['background','implementation_detail','secondary_measurement',
        'proposed_protocol','evaluative_phrasing','incidental_adoption']
    reason: str = Field(min_length=1,max_length=1000)


class ClaimReviewScopeAmendment(BaseModel):
    request_id: uuid.UUID
    expected_execution_id: uuid.UUID
    mode: Literal['essential'] = 'essential'
    instruction: str = Field(min_length=1,max_length=6000)
    exclusions: list[ClaimScopeExclusion] = Field(min_length=1,max_length=500)


class AuditResumeRequest(BaseModel):
    review_scope: ClaimReviewScopeAmendment | None = None


@router.post('/{session_id}/audit/resume')
async def resume_research_audit(session_id: str, background_tasks: BackgroundTasks,
                                principal: Principal = principal_dependency,
                                request: AuditResumeRequest | None = None):
    """Resume the unfinished review of this owner's unchanged draft once."""
    return await _resume_retained_synthesis(session_id, background_tasks, principal, stage='audit',
        scope_amendment=request.review_scope if request else None)


@router.post('/{session_id}/report/reader-revision')
async def revise_research_for_reader(session_id:str,background_tasks:BackgroundTasks,
        principal:Principal=principal_dependency):
    return await _resume_retained_synthesis(session_id,background_tasks,principal,stage='reader')


@router.post('/{session_id}/report/finalize-supported')
async def finalize_research_supported_prose(session_id:str,background_tasks:BackgroundTasks,
        principal:Principal=principal_dependency):
    return await _resume_retained_synthesis(session_id,background_tasks,principal,stage='supported')


@router.post('/{session_id}/delivery/resume')
async def complete_research_original_pages(session_id:str,background_tasks:BackgroundTasks,
        principal:Principal=principal_dependency):
    return await _resume_retained_synthesis(session_id,background_tasks,principal,stage='delivery')


class ReportRefinementRequest(BaseModel):
    expected_execution_id: str = Field(min_length=36,max_length=36)
    feedback: str = Field(min_length=20,max_length=6000)
    mode: Literal['full','coherence'] = 'full'


@router.post('/{session_id}/report/refine')
async def refine_completed_report(session_id:str,request:ReportRefinementRequest,
        background_tasks:BackgroundTasks,principal:Principal=principal_dependency):
    """Explicit owner editing of a completed version, reusing its research."""
    return await _resume_retained_synthesis(session_id,background_tasks,principal,
        stage='refine',refinement=request)


def _restore_pending_reader(state):
    """Select the bound, unfinished editorial operation before replacing its execution."""
    from app.db.report_delivery import retained_report_candidate
    from app.query_understanding import identity

    findings = state.get('organization_result') or {}
    module = findings.get('module_report') or {}
    current = (module.get('reader_repair_rounds') or [{}])[-1]
    if current.get('stop_reason'):
        raise HTTPException(409, current['stop_reason'])
    candidate = retained_report_candidate(state)
    candidate_module = (candidate or {}).get('module_report') or {}
    saved = (candidate_module.get('reader_repair_rounds') or [{}])[-1]
    if saved.get('round', 0) < current.get('round', 0):
        candidate = None
    elif saved.get('round') == current.get('round') and current.get('status') not in {None, 'running'}:
        if current.get('status') != 'awaiting_review' or saved.get('status') == 'running':
            candidate = None
    if candidate and saved.get('round'):
        if (candidate.get('execution_id') != state['session']['execution_id']
                or not isinstance(candidate.get('content'), str) or not candidate['content'].strip()
                or not isinstance(candidate.get('citations'), list)
                or saved.get('round') == current.get('round') and
                saved.get('input_report_id') != current.get('input_report_id')):
            raise HTTPException(409, 'reader_revision_binding_changed')
        module = candidate_module
        current = saved
    else:
        candidate = None
    if current.get('status') not in {'running', 'awaiting_review'}:
        decision = (findings.get('reader_quality') or {}).get('continuation') or {}
        reason = decision.get('reason') if decision.get('action') == 'stop' else None
        raise HTTPException(409, current.get('stop_reason') or reason or 'reader_revision_no_pending_operation')
    expected = current.get('input_report_id') if current['status'] == 'running' else current.get('candidate_report_id')
    if not module.get('raw_model_response') or expected != identity(module['raw_model_response']):
        raise HTTPException(409, 'reader_revision_binding_changed')
    if candidate:
        findings['module_report'] = module
        state['final_report'] = candidate['content']
        state['citations'] = candidate['citations']
        review = state.setdefault('review_status', {})
        audit = review.get('final_report_audit') or {}
        if (audit.get('module_contract') or {}).get('raw_model_response') != module['raw_model_response']:
            # Only the retained, separately bound fact-audit responses may be reused on this text.
            review['final_report_audit'] = {'audit_model': candidate['model'], 'needs_review': True}
    return candidate


async def _resume_retained_synthesis(session_id, background_tasks, principal, *, stage,refinement=None,
        scope_amendment=None,billing_resolved_for=None,answer=None):
    from datetime import UTC, datetime
    from app.graph.compiler import _build_budget_state, _stage_model_budget, _synthesis_question, _skill_prompt, _agent_skill_hints
    from app.graph.state import deserialize_evidence
    from app.research_context import analysis_binding, analysis_input_matches, workflow_packing_version
    from app.source_lifecycle import current_synthesis_state

    pool=await get_db_pool()
    async with pool.acquire() as conn:
        record=await conn.fetchrow('''SELECT s.status,s.execution_id,s.user_query,s.skill_context,s.created_at,
            r.state_snapshot_json,r.checkpoint_seq FROM research_sessions s
            JOIN session_runtime_state r ON r.session_id=s.id
            WHERE s.id=$1::uuid AND s.owner_id=$2::uuid''',session_id,principal.id)
    if not record:raise HTTPException(404,'Session not found')
    state=deepcopy(_json_object(record['state_snapshot_json']))
    root=state.get('session') or {}; workflow=state.get('analysis_workflow') or {}
    if stage=='analysis':
        from app.model_provider_errors import analysis_billing_rejection
        if analysis_billing_rejection(workflow):
            if billing_resolved_for is None:
                raise HTTPException(409,'analysis_billing_resolution_required')
            if str(billing_resolved_for) != str(record['execution_id']):
                raise HTTPException(409,'analysis_checkpoint_changed')
    report_resume=stage=='report'
    supported_finalization=stage=='supported'
    delivery_resume=stage=='delivery'
    explicit_refinement=stage=='refine'
    reader_revision=stage in {'reader','refine'}
    from app.report_quality import READER_REPAIR_PROGRESS_POLICY
    reader_progress_resume = (stage == 'reader' and
        (state.get('organization_research') or {}).get('reader_repair_progress_policy') == READER_REPAIR_PROGRESS_POLICY)
    reader_candidate = _restore_pending_reader(state) if reader_progress_resume else None
    audit_resume=stage in {'audit','reader','supported','delivery','refine'}
    report_stage=report_resume or audit_resume
    review=state.get('review_status') or {}
    module_report=(state.get('organization_result') or {}).get('module_report') or {}
    if scope_amendment is not None:
        from app.claim_verification import ESSENTIAL_REVIEW_POLICY,apply_review_scope,claim_scope_key
        from app.query_understanding import identity as scope_identity
        if (stage!='audit' or record['status']!='paused'
                or str(scope_amendment.expected_execution_id)!=str(record['execution_id'])):
            raise HTTPException(409,'claim_scope_execution_changed')
        old_audit=review.get('final_report_audit') or {}
        claims={row['claim_id']:row for row in old_audit.get('claims',[])}
        if len({item.claim_id for item in scope_amendment.exclusions})!=len(scope_amendment.exclusions):
            raise HTTPException(422,'duplicate_claim_scope_exclusion')
        exclusions=[]
        for item in scope_amendment.exclusions:
            claim=claims.get(item.claim_id)
            if not claim or item.text!=claim['text']:
                raise HTTPException(409,'claim_scope_text_changed')
            exclusions.append({'claim_key':claim_scope_key(claim),'claim_id':item.claim_id,
                'category':item.category,'reason':item.reason})
        scope={'policy':ESSENTIAL_REVIEW_POLICY,'mode':'essential','question':state.get('user_query'),
            'instruction':scope_amendment.instruction,'authority':'explicit_owner',
            'request_id':str(scope_amendment.request_id),'exclusions':exclusions}
        amendment_id=scope_identity(scope)
        prior=root.get('claim_scope_amendment') or {}
        if prior.get('request_id')==scope['request_id'] and prior.get('identity')!=amendment_id:
            raise HTTPException(409,'claim_scope_request_id_conflict')
        root['claim_scope_amendment']={'request_id':scope['request_id'],'identity':amendment_id,
            'source_execution_id':str(record['execution_id'])}
        module_report['claim_review_scope']=scope
        state['organization_result']['module_report']=module_report
        scoped_audit=apply_review_scope(old_audit,scope)
        review['final_report_audit']=scoped_audit
        if not scoped_audit.get('needs_review',True) and not scoped_audit.get('audit_incomplete'):
            quality={'policy':module_report.get('reader_quality_policy'),'status':'incomplete','passed':False,
                'binding':scope_identity({'scope':scope,'report':state.get('final_report')}),
                'reason':'reader_scope_changed'}
            scoped_audit['reader_quality']=quality
            state['organization_result']['reader_quality']=quality
            review['reason']='reader_quality_incomplete'
            state['runtime_status']='report_paused'
    phase=workflow.get('active_phase')
    reason=workflow.get('stop_reason')
    if report_stage:
        from app.db.report_delivery import report_binding,retained_report_candidate,retained_report_sections
    refinement_candidate=retained_report_candidate(state) if explicit_refinement else None
    refinement_failure=review.get('workflow_failure') or {}
    interrupted_refinement=bool(explicit_refinement and refinement_candidate
        and record['status']=='failed' and state.get('status')=='failed'
        and refinement_failure.get('category')=='worker_lease_expired'
        and refinement_failure.get('execution_id')==str(record['execution_id'])
        and refinement.mode=='coherence')
    audit_mode_recovery=False
    if (stage=='audit' and record['status']=='paused'
            and review.get('reason')=='report_candidate_binding_changed'
            and root.get('report_candidate_resume') and root.get('audit_resume_attempts')
            and not review.get('final_report_audit') and state.get('final_report')):
        # Older audit resumes inherited the writing mode and stopped before
        # dispatch. Recover only the identical owner's immutable report audit.
        async with pool.acquire() as conn:
            dispatched=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM research_model_receipts
                WHERE session_id=$1::uuid AND owner_id=$2::uuid AND execution_id=$3::uuid)''',
                session_id,principal.id,record['execution_id'])
            saved=await conn.fetchval('''SELECT payload FROM research_report_versions
                WHERE session_id=$1::uuid AND owner_id=$2::uuid AND payload->>'kind'='report'
                AND payload->>'report'=$3 AND payload->'audit'->>'audit_incomplete'='true'
                ORDER BY sequence DESC LIMIT 1''',session_id,principal.id,state['final_report'])
        saved=_json_object(saved)
        if (not dispatched and saved and saved.get('citations')==state.get('citations')
                and not (saved.get('disclosure') or {}).get('requires_reaudit')):
            audit_mode_recovery=True
            review.update(final_report_audit=saved['audit'],reason='final_audit_incomplete',
                report_payload_kind='report',audit_mode_recovery={'from_execution_id':str(record['execution_id']),
                    'saved_execution_id':saved['execution_id'],'paid_requests':0})
    candidate=retained_report_candidate(state) if report_resume else None
    section_candidates=retained_report_sections(state) if report_resume else {}
    quality_revision = bool(report_resume and not module_report and not state.get('organization_research')
        and review.get('reason') == 'final_report_needs_revision'
        and ((state.get('organization_result') or {}).get('report_context') or {}).get('version')
            == 'adrs-long-synthesis-v1')
    discussion = review.get('evidence_discussion')
    if answer:
        from app.evidence_discussion import validate_discussion
        if not quality_revision or str(record['execution_id']) != str(answer.execution_id):
            raise HTTPException(409, 'evidence_question_changed')
        try:
            discussion = validate_discussion(state, answer.discussion_id, answer.execution_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
    elif report_resume and discussion:
        raise HTTPException(409, 'evidence_answer_required')
    elif quality_revision:
        from app.db.report_delivery import bound_long_report_revision
        if not bound_long_report_revision(state, review, review.get('final_report_audit') or {}, root, workflow):
            raise HTTPException(409, 'report_candidate_binding_changed')
    legacy_report_repair=False
    if report_resume and record['status']=='failed':
        failure=review.get('workflow_failure') or {}
        # Repair only a retained report transport failure from older code.
        # A concrete paid report receipt and the exact prior analysis are both
        # required; arbitrary workflow errors cannot jump directly to writing.
        async with pool.acquire() as conn:
            report_call=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM research_model_receipts
                WHERE session_id=$1::uuid AND owner_id=$2::uuid AND execution_id=$3::uuid
                AND payload->'routing'->>'stage'='report')''',session_id,principal.id,str(record['execution_id']))
        if (report_call and failure.get('execution_id')==str(record['execution_id'])
                and failure.get('error_type') in {'RemoteProtocolError','APIConnectionError','APITimeoutError'}
                and (state.get('organization_result') or {}).get('revision_handoff')):
            from app.research_context import retained_revision_handoff
            restored=retained_revision_handoff(state,_synthesis_question(state),
                _skill_prompt(state,'analyst') or None,_agent_skill_hints(state,'analyst'))
            if restored:
                state.update(restored);workflow=state['analysis_workflow']
                legacy_report_repair=True
    reader_partition_recovery=False
    repair_rounds=module_report.get('repair_rounds') or []
    from app.query_understanding import identity as report_identity
    reader_claim_frontier=report_identity(state.get('final_report'))
    from app.report_revision import CLAIM_EDIT_CONTRACT
    claim_attempt=(review.get('final_report_audit') or {}).get('revision_attempt') or {}
    reader_claim_contract_recovery=bool(reader_revision and record['status']=='paused'
        and review.get('reason')=='final_report_needs_revision'
        and module_report.get('reader_revision') and claim_attempt.get('status')=='reaudited'
        and claim_attempt.get('contract')!=CLAIM_EDIT_CONTRACT
        and root.get('reader_claim_edit_contract')!=CLAIM_EDIT_CONTRACT
        and not (review.get('final_report_audit') or {}).get('audit_incomplete'))
    clause_format_recovery=bool(reader_revision and record['status']=='paused'
        and review.get('reason')=='final_report_needs_revision'
        and claim_attempt.get('status')=='ValueError' and claim_attempt.get('raw_responses')
        and root.get('reader_claim_edit_contract')==CLAIM_EDIT_CONTRACT
        and not root.get('reader_clause_format_recovery') and module_report.get('reader_revision')
        and not (review.get('final_report_audit') or {}).get('audit_incomplete'))
    reader_claim_contract_recovery=reader_claim_contract_recovery or clause_format_recovery
    from app.recovery_policy import REPORT_REPAIR_CONTINUATION_POLICIES
    shared_claim_repair=((state.get('organization_research') or {}).get('report_repair_progress_policy')
        in REPORT_REPAIR_CONTINUATION_POLICIES)
    reader_claim_progress=bool(not shared_claim_repair and reader_revision
        and review.get('reason')=='final_report_needs_revision'
        and repair_rounds and repair_rounds[-1].get('after',0)<min(
            repair_rounds[-1].get('before',0),root.get('reader_claim_remaining',repair_rounds[-1].get('before',0)))
        and ((review.get('final_report_audit') or {}).get('revision_attempt') or {}).get('status')=='reaudited'
        and reader_claim_frontier!=root.get('reader_claim_frontier'))
    quality=(review.get('final_report_audit') or {}).get('reader_quality') or {}
    pending_audit=review.get('final_report_audit') or {}
    audit_pending_frontier=report_identity({'report':state.get('final_report'),
        'unfinished':pending_audit.get('unfinished_claim_ids')})
    audit_pending_recovery=bool(stage=='audit' and record['status']=='paused'
        and review.get('reason')=='final_audit_budget_exhausted'
        and pending_audit.get('audit_incomplete') and pending_audit.get('budget_incomplete')
        and pending_audit.get('unfinished_claim_ids')
        and root.get('audit_pending_frontier')!=audit_pending_frontier)
    from app.claim_verification import PROPOSAL_REVIEW_CONTRACT
    proposal_gaps=[row for row in (review.get('final_report_audit') or {}).get('claims',[])
        if row.get('verification_required',True) and row.get('status')!='supported']
    proposal_review_recovery=bool(stage=='audit' and review.get('reason')=='final_report_needs_revision'
        and proposal_gaps and all(row.get('assessment_kind')=='proposal'
            and row.get('status') in {'unsupported','unverifiable'} and row.get('premise_status')=='insufficient'
            for row in proposal_gaps)
        and not (review.get('final_report_audit') or {}).get('audit_incomplete')
        and root.get('proposal_review_contract')!=PROPOSAL_REVIEW_CONTRACT)
    from app.report_quality import REVIEW_CONTRACT
    from app.report_quality import PACKET_CONTRACT, READING_IMPACT_CONTRACT
    reader_impact_frontier=report_identity({'binding':quality.get('binding'),'contract':READING_IMPACT_CONTRACT})
    impact_gaps=[row for row in quality.get('checks',[]) if row.get('status')=='gap']
    reader_impact_recovery=bool(stage=='audit' and review.get('reason')=='reader_quality_needs_revision'
        and quality.get('global_review_valid') is True and len(impact_gaps)==1
        and impact_gaps[0].get('id')=='reading' and impact_gaps[0].get('repair_groups')
        and all(group.get('kind')=='repetition' for group in impact_gaps[0]['repair_groups'])
        and ((review.get('final_report_audit') or {}).get('review_scope') or {}).get('mode')=='essential'
        and root.get('reader_impact_frontier')!=reader_impact_frontier
        and not (review.get('final_report_audit') or {}).get('needs_review',True)
        and not (review.get('final_report_audit') or {}).get('audit_incomplete'))
    reader_packet_recovery=bool(stage=='audit' and review.get('reason')=='reader_quality_incomplete'
        and quality.get('reason') in {'token_budget_exhausted','reader_review_requires_section_partition'}
        and root.get('reader_review_packet_contract')!=PACKET_CONTRACT
        and not (review.get('final_report_audit') or {}).get('needs_review',True)
        and not (review.get('final_report_audit') or {}).get('audit_incomplete'))
    quality_contract_recovery=bool(stage=='audit' and review.get('reason') in {
            'reader_quality_needs_revision','reader_quality_incomplete'}
        and quality.get('binding') and quality.get('status') in {'needs_revision','incomplete'}
        and quality.get('review_contract') in {None,'adrs-reader-purpose-v1','adrs-reader-purpose-v2','adrs-reader-purpose-v3'}
        and quality.get('policy')==module_report.get('reader_quality_policy')
        and root.get('reader_quality_contract_resume')!=REVIEW_CONTRACT
        and not (review.get('final_report_audit') or {}).get('needs_review',True)
        and not (review.get('final_report_audit') or {}).get('audit_incomplete'))
    quality_resume=reader_impact_recovery or reader_packet_recovery or quality_contract_recovery or bool(stage=='audit' and review.get('reason')=='reader_quality_incomplete'
        and quality.get('binding') and quality.get('binding')!=root.get('reader_quality_resume_binding'))
    surface=(review.get('final_report_audit') or {}).get('surface_review') or {}
    surface_resume=bool(stage=='audit' and review.get('reason')=='report_surfaces_need_revision'
        and surface.get('binding') and surface['binding']!=root.get('surface_resume_binding'))
    audit_unit_recovery=False
    audit_unit_frontier=None
    if stage=='audit' and review.get('reason') in {'final_report_needs_revision','audit_resume_judgment_binding_changed'}:
        from app.claim_verification import extract_claims
        saved_audit=review.get('final_report_audit') or {}
        units=[{'text':row['text'],'citation_ids':row['citation_ids']}
            for row in extract_claims(state.get('final_report') or '')]
        prior_units=[{'text':row['text'],'citation_ids':row['citation_ids']}
            for row in saved_audit.get('claims',[])]
        audit_unit_frontier=report_identity(units)
        audit_unit_recovery=bool(units and prior_units and units!=prior_units
            and not saved_audit.get('audit_incomplete')
            and audit_unit_frontier!=root.get('audit_unit_frontier'))
        if (not audit_unit_recovery and units!=prior_units and units and prior_units
                and review.get('reason')=='audit_resume_judgment_binding_changed'
                and audit_unit_frontier==root.get('audit_unit_frontier')
                and not saved_audit.get('audit_incomplete')):
            async with pool.acquire() as conn:
                audit_unit_recovery=not await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM research_model_receipts
                    WHERE session_id=$1::uuid AND owner_id=$2::uuid AND execution_id=$3::uuid)''',
                    session_id,principal.id,record['execution_id'])
    reader_note_recovery=bool(reader_revision and review.get('reason') in {'reader_revision_context_budget','reader_quality_needs_revision'}
        and quality.get('status')=='needs_revision' and quality.get('binding')
        and quality['binding']!=root.get('reader_note_binding')
        and any(row.get('status')=='gap' for row in quality.get('checks',[])))
    reader_review_format_recovery=bool(reader_revision and review.get('reason')=='reader_quality_incomplete'
        and quality.get('status')=='incomplete' and (quality.get('reason')=='reader_review_response_incomplete'
            or quality.get('contract_error') in {
            'missing_repair',"'work_coverage'",'reading_repetition_owner_invalid'})
        and quality.get('binding') and quality['binding']!=root.get('reader_note_binding')
        and not (review.get('final_report_audit') or {}).get('needs_review',True))
    reader_note_recovery=reader_note_recovery or reader_review_format_recovery
    correction=(review.get('final_report_audit') or {}).get('revision_attempt') or {}
    from app.query_understanding import identity as correction_identity
    correction_frontier=correction_identity(correction.get('raw_responses'))
    reader_correction_recovery=bool(reader_revision and record['status']=='paused'
        and review.get('reason')=='final_report_needs_revision'
        and correction.get('status')=='correction_contract_invalid'
        and correction.get('raw_responses') and correction_frontier!=root.get('reader_correction_frontier'))
    editor_candidate=(state.get('organization_result') or {}).get('report_candidate') or {}
    from app.source_media_explanations import PAGE_EXPLANATION_CONTRACT,REPORT_CONTEXT_CONTRACT
    from app.report_quality import reader_quality_satisfied
    if (delivery_resume and record['status']=='paused'
            and review.get('reason')=='source_page_audited_context_binding_changed'
            and root.get('source_page_context_finalization')
            and reader_quality_satisfied(module_report,review.get('final_report_audit'))):
        # Older media preparation retained the explanation but dropped its
        # paid selection/provenance fields. Restore only that queued snapshot.
        async with pool.acquire() as conn:
            retained_media=await conn.fetchval('''SELECT payload->'resume_state'->'organization_result'->'source_media'
                FROM research_execution_jobs WHERE session_id=$1::uuid AND owner_id=$2::uuid
                AND execution_id=$3::uuid AND payload->'resume_state'->>'final_report'=$4''',
                session_id,principal.id,record['execution_id'],state.get('final_report'))
        retained_media=_json_object(retained_media)
        current_media=(state.get('organization_result') or {}).get('source_media') or {}
        old_pages={(page['asset_id'],page['page']):page for page in retained_media.get('pages',[])}
        if (retained_media.get('explanation_contract')==REPORT_CONTEXT_CONTRACT
                and retained_media.get('evidence_version')==current_media.get('evidence_version')
                and set(old_pages)=={(page['asset_id'],page['page']) for page in current_media.get('pages',[])}
                and all(old_pages[(page['asset_id'],page['page'])].get('proofs')==page.get('proofs')
                    for page in current_media.get('pages',[]))):
            state['organization_result']['source_media']=retained_media
    source_page_frontier=report_identity({'contract':PAGE_EXPLANATION_CONTRACT,
        'report':state.get('final_report'),'candidate':editor_candidate.get('raw_model_response')
            if str(editor_candidate.get('stage','')).startswith('source_page_explanations') else None})
    source_page_interrupted=False
    delivery_failure=review.get('workflow_failure') or {}
    source_context_recovery=bool(delivery_resume and record['status']=='failed' and state.get('status')=='failed'
        and delivery_failure.get('execution_id')==str(record['execution_id'])
        and delivery_failure.get('error_type')=='NameError'
        and delivery_failure.get('message')=="name 'APIError' is not defined"
        and editor_candidate.get('stage')=='source_page_explanations_partial'
        and editor_candidate.get('execution_id')==str(record['execution_id'])
        and root.get('source_page_context_contract')!=REPORT_CONTEXT_CONTRACT
        and reader_quality_satisfied(module_report,review.get('final_report_audit')))
    if source_context_recovery:
        saved_pages=_json_object(editor_candidate.get('raw_model_response'))
        media_pages=(state.get('organization_result') or {}).get('source_media',{}).get('pages') or []
        source_context_recovery=bool(saved_pages.get('contract')==PAGE_EXPLANATION_CONTRACT and media_pages
            and set(saved_pages.get('parts') or {})=={page['asset_id']+':'+str(page['page']) for page in media_pages})
    if (source_context_recovery or delivery_resume and record['status']=='failed' and state.get('status')=='failed'
            and root.get('source_page_resume_frontier')==source_page_frontier
            and int(root.get('source_page_interruption_attempts') or 0)<2
            and delivery_failure.get('category')=='worker_lease_expired'
            and delivery_failure.get('execution_id')==str(record['execution_id'])):
        # An expired delivery worker which never dispatched a provider request
        # may continue its retained report. Unknown/paid requests are not replayed.
        async with pool.acquire() as conn:
            source_page_interrupted=await conn.fetchval('''SELECT ($6 OR NOT EXISTS(
                SELECT 1 FROM research_model_receipts WHERE session_id=$1::uuid
                AND owner_id=$2::uuid AND execution_id=$3::uuid)) AND NOT EXISTS(
                SELECT 1 FROM research_model_receipts WHERE session_id=$1::uuid
                AND owner_id=$2::uuid AND (payload->>'status'='inflight'
                    OR execution_id=$3::uuid AND payload->>'status'='unknown')) AND EXISTS(
                SELECT 1 FROM research_execution_jobs WHERE execution_id=$3::uuid
                AND ($6 OR status='interrupted' AND error_category='worker_lease_expired')
                AND payload->'resume_state'->>'final_report'=$4
                AND payload->'resume_state'->'review_status'->'report_binding'=$5::jsonb)''',
                session_id,principal.id,record['execution_id'],state.get('final_report'),
                dumps_json(review.get('report_binding')),source_context_recovery)
        if source_page_interrupted:
            expected_binding=report_binding(state)
            prior_binding=review.get('report_binding') or {}
            manifest=state.get('plan_manifest') or {}
            plan_matches=(prior_binding.get('plan_version')==expected_binding.get('plan_version')
                or manifest.get('reason')=='execution_resumed_dag_preserved'
                and manifest.get('parent_plan_version')==prior_binding.get('plan_version')
                and manifest.get('execution_id')==str(record['execution_id'])
                and any(item.get('previous_execution_id')==prior_binding.get('execution_id')
                    and item.get('execution_id')==str(record['execution_id'])
                    for item in manifest.get('adjustments') or []))
            source_page_interrupted=bool(plan_matches and prior_binding.get('retained_evidence_version')
                ==expected_binding.get('retained_evidence_version'))
            if source_page_interrupted:
                # The queued resume advanced execution before the worker could
                # rebind its unchanged retained report. Preserve the old binding.
                review['delivery_interrupted_report_binding']=prior_binding
                review['report_binding']=expected_binding
    source_page_recovery=bool(delivery_resume and record['status']=='paused'
        and review.get('reason') in {'source_page_explanation_original_allowance_insufficient',
            'source_page_explanation_requires_partition','source_page_explanation_response_incomplete',
            'source_page_explanation_contract_invalid','source_page_audited_context_binding_changed'}
        and reader_quality_satisfied(module_report,review.get('final_report_audit'))
        and (state.get('organization_result') or {}).get('source_media',{}).get('pages')
        and root.get('source_page_resume_frontier')!=source_page_frontier)
    source_page_recovery=bool(source_page_recovery or source_page_interrupted
        and reader_quality_satisfied(module_report,review.get('final_report_audit'))
        and (state.get('organization_result') or {}).get('source_media',{}).get('pages'))
    from app.report_revision import READER_DELETE_CONTRACT, READER_AUDIT_EDIT_CONTRACT
    reader_audit_edit_recovery=bool(reader_revision and record['status']=='paused'
        and review.get('reason')=='reader_revision_context_budget'
        and quality.get('reason')=='reader_review_response_incomplete'
        and root.get('reader_audit_edit_contract')!=READER_AUDIT_EDIT_CONTRACT
        and not (review.get('final_report_audit') or {}).get('needs_review',True))
    reader_note_recovery=reader_note_recovery or reader_audit_edit_recovery
    reader_unit_recovery=bool(reader_revision and record['status']=='paused'
        and review.get('reason')=='reader_revision_contract_invalid'
        and editor_candidate.get('stage')=='reader_revision_response'
        and editor_candidate.get('execution_id')==str(record['execution_id'])
        and editor_candidate.get('raw_model_response')
        and root.get('reader_delete_contract')!=READER_DELETE_CONTRACT
        and not (review.get('final_report_audit') or {}).get('needs_review',True))
    from app.query_understanding import identity as input_identity
    reader_section_frontier=input_identity(editor_candidate.get('raw_model_response'))
    reader_section_recovery=bool(reader_revision and record['status']=='paused'
        and review.get('reason')=='reader_revision_contract_invalid'
        and (str(editor_candidate.get('stage','')).startswith('structural_revision_section_response:')
            or editor_candidate.get('stage')=='structural_revision_contract_rejected')
        and editor_candidate.get('raw_model_response')
        and reader_section_frontier!=root.get('reader_section_frontier'))
    reader_local_output_recovery=bool(reader_revision and record['status']=='paused'
        and review.get('reason')=='reader_revision_output_incomplete'
        and editor_candidate.get('stage') in {'before_structural_revision','reader_revision_response_incomplete'}
        and editor_candidate.get('raw_model_response')
        and editor_candidate.get('execution_id')==str(record['execution_id'])
        and quality.get('status')=='needs_revision'
        and reader_section_frontier!=root.get('reader_section_frontier'))
    reader_section_recovery=reader_section_recovery or reader_local_output_recovery or reader_unit_recovery
    editor_saved=_json_object(((state.get('organization_result') or {}).get('report_editor_sections') or {}).get('raw_model_response'))
    selection_saved=(editor_saved.get('sections') or {}).get('editorial_selection') or {}
    if (reader_revision and record['status']=='paused'
            and review.get('reason')=='reader_revision_contract_invalid'
            and editor_candidate.get('stage')=='structural_revision_sections'
            and selection_saved.get('binding') and selection_saved.get('raw_response')
            and not selection_saved.get('repair_attempted')):
        # A new paid allocation response is a recoverable frontier even when
        # the editor policy removed an obsolete whole-report/lead section.
        # Its single bounded allocation repair cannot be replayed unchanged.
        reader_section_frontier=input_identity(selection_saved)
        reader_section_recovery=reader_section_frontier!=root.get('reader_section_frontier')
    editor_sections=sorted((editor_saved.get('sections') or {}).keys())
    reader_editor_progress=bool(reader_revision and record['status']=='paused'
        and review.get('reason') in {'reader_revision_output_incomplete','reader_revision_context_budget','reader_revision_contract_invalid'}
        and set(editor_sections)>set(root.get('reader_continuation_sections') or []))
    adjustment=((state.get('budget_state') or {}).get('budget_adjustments') or [{}])[-1]
    reader_budget_recovery=bool(reader_revision and record['status']=='paused'
        and review.get('reason')=='reader_revision_context_budget'
        and adjustment.get('authority')=='explicit_owner_budget_revision'
        and adjustment.get('execution_id')==str(record['execution_id'])
        and adjustment.get('previous_stop_reason')=='reader_revision_context_budget'
        and int(adjustment.get('revision') or 0)>int(root.get('reader_budget_revision') or 0)
        and not adjustment.get('previous_unlimited')
        and (adjustment.get('unlimited') or int((adjustment.get('limits') or {}).get('max_total_tokens') or 0)>
            int((adjustment.get('previous_limits') or {}).get('max_total_tokens') or 0)))
    reader_transport_recovery=bool(reader_revision and record['status']=='failed'
        and (review.get('workflow_failure') or {}).get('execution_id')==str(record['execution_id'])
        and (review.get('workflow_failure') or {}).get('error_type') in {'APIConnectionError','APITimeoutError','RemoteProtocolError'}
        and root.get('reader_revision_mode') and not root.get('reader_transport_recovery'))
    checkpoint_failure=review.get('workflow_failure') or {}
    reader_checkpoint_frontier=input_identity(editor_candidate)
    reader_checkpoint_recovery=bool(reader_revision and record['status']=='failed'
        and root.get('reader_revision_mode')
        and checkpoint_failure.get('execution_id')==str(record['execution_id'])
        and checkpoint_failure.get('error_type')=='RuntimeError'
        and checkpoint_failure.get('message')=='report_candidate_checkpoint_unavailable'
        and editor_candidate.get('execution_id')==str(record['execution_id'])
        and editor_candidate.get('raw_model_response') and editor_saved.get('binding')
        and str(editor_candidate.get('stage','')).startswith('structural_revision_section_response:')
        and reader_checkpoint_frontier!=root.get('reader_checkpoint_frontier'))
    if reader_transport_recovery or reader_checkpoint_recovery:
        state.update(status='paused',runtime_status='report_paused')
        review.update(reason='final_report_needs_revision',report_payload_kind='report',
            report_binding=report_binding(state))
    reader_worker_recovery = bool(reader_candidate and record['status'] == 'failed'
        and checkpoint_failure.get('execution_id') == str(record['execution_id'])
        and (checkpoint_failure.get('category') == 'worker_lease_expired'
             or checkpoint_failure.get('error_type') in {'APIConnectionError','APITimeoutError','RemoteProtocolError'}))
    if reader_worker_recovery:
        state.update(status='paused', runtime_status='report_paused')
        review.update(reason='final_report_needs_revision', report_payload_kind='report',
                      report_binding=report_binding(state))
    if (reader_revision and record['status']=='paused'
            and review.get('reason') in {'reader_revision_requires_section_partition','audit_resume_report_changed'}):
        async with pool.acquire() as conn:
            dispatched=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM research_model_receipts
                WHERE session_id=$1::uuid AND owner_id=$2::uuid AND execution_id=$3::uuid)''',
                session_id,principal.id,record['execution_id'])
        reader_partition_recovery=not dispatched
    if explicit_refinement:
        audit=review.get('final_report_audit') or {}
        recoverable=(interrupted_refinement or record['status']=='completed' and state.get('status')=='completed'
            and review.get('report_binding')==report_binding(state)
            and not audit.get('needs_review',True) and not audit.get('audit_incomplete')) and (
            refinement.expected_execution_id==str(record['execution_id'])
            and bool(state.get('final_report'))
            and bool(module_report.get('raw_model_response')) and bool(module_report.get('reading_structure'))
            and workflow.get('status')=='completed' and bool(state.get('analysis')))
    elif delivery_resume:
        audit=review.get('final_report_audit') or {}
        recoverable=((record['status']=='completed' and state.get('status')=='completed'
                and (state.get('organization_result') or {}).get('source_media',{}).get('status')=='no_located_pages')
            or source_page_recovery and (state.get('status')=='paused' or source_page_interrupted)) and (
            review.get('report_binding')==report_binding(state) and bool(state.get('final_report'))
            and audit and not audit.get('needs_review',True) and not audit.get('audit_incomplete')
            and not audit.get('budget_incomplete') and workflow.get('status')=='completed')
    elif reader_revision or supported_finalization:
        recoverable=((record['status']=='paused' or reader_transport_recovery or reader_checkpoint_recovery or reader_worker_recovery) and state.get('status')=='paused'
            and state.get('runtime_status')=='report_paused' and review.get('reason') in (
                {'final_report_needs_revision','reader_quality_needs_revision',
                    *({'final_audit_incomplete','reader_quality_incomplete','report_candidate_checkpoint_unavailable'} if reader_progress_resume else set()),
                    *({'reader_quality_incomplete'} if reader_review_format_recovery else set()),
                    *({'reader_revision_requires_section_partition','audit_resume_report_changed'} if reader_partition_recovery else set()),
                    *({'reader_revision_context_budget'} if reader_budget_recovery or reader_note_recovery else set()),
                    *({'reader_revision_output_incomplete','reader_revision_context_budget','reader_revision_contract_invalid'} if reader_editor_progress else set()),
                    *({'reader_revision_contract_invalid','reader_revision_output_incomplete'} if reader_section_recovery else set())}
                if reader_revision else {'final_report_needs_revision'})
            and review.get('report_binding')==report_binding(state) and bool(state.get('final_report'))
            and bool(module_report.get('raw_model_response')) and bool(module_report.get('reading_structure'))
            and (reader_progress_resume or not (review.get('final_report_audit') or {}).get('audit_incomplete'))
            and workflow.get('status')=='completed' and bool(state.get('analysis')))
    elif audit_resume:
        audit=review.get('final_report_audit') or {}
        quality_incomplete=(review.get('reason')=='reader_quality_incomplete'
            and (audit.get('reader_quality') or {}).get('status')=='incomplete'
            and not audit.get('needs_review',True))
        surface_incomplete=(review.get('reason') in {'report_surfaces_need_revision','drawing_requires_reviewed_data'}
            and module_report.get('surface_review_policy')=='adrs-report-surfaces-v1'
            and bool(audit.get('surface_review')) and not audit.get('needs_review',True))
        recoverable=(record['status']=='paused' and state.get('status')=='paused'
            and (state.get('runtime_status')=='report_paused'
                or audit_pending_recovery and state.get('runtime_status')=='budget_exhausted')
            and review.get('output_stage')=='report'
            and review.get('report_payload_kind')=='report'
            and (reader_impact_recovery or audit_pending_recovery or audit_unit_recovery or proposal_review_recovery or reader_packet_recovery or quality_contract_recovery or quality_incomplete or surface_incomplete or review.get('reason')=='final_audit_incomplete' and bool(audit.get('audit_incomplete')))
            and review.get('report_binding')==report_binding(state)
            and not (review.get('disclosure') or {}).get('requires_reaudit')
            and bool(state.get('final_report')) and (bool(module_report.get('reading_structure'))
                or (not module_report and stage=='audit' and review.get('reason')=='final_audit_incomplete'
                    and ((state.get('organization_result') or {}).get('report_context') or {}).get('version')
                        =='adrs-long-synthesis-v1'))
            and workflow.get('status')=='completed' and bool(state.get('analysis')))
    elif report_resume:
        from app.long_report import retryable_contract
        long_context=(state.get('organization_result') or {}).get('report_context')
        if review.get('recovery_reason')=='long_report_no_relevant_material':
            raise HTTPException(409,'long_report_no_relevant_material')
        recoverable=(bool(candidate or section_candidates) and record['status'] in {'failed','paused'}
            and state.get('status')==record['status'] and workflow.get('status')=='completed'
            and bool(state.get('analysis'))) or legacy_report_repair or (record['status'] in {'failed','paused'} and state.get('status')==record['status']
            and state.get('runtime_status') in {'retryable_failed','report_paused'}
            and review.get('output_stage')=='report' and review.get('report_payload_kind')=='partial_response'
            and review.get('report_binding')==report_binding(state)
            and (module_report.get('issues') or review.get('last_error_category')=='llm_stream_interrupted'
                 or retryable_contract(review,long_context))
            and workflow.get('status')=='completed' and bool(state.get('analysis')))
    else:
        recoverable=(record['status']=='paused' and state.get('status')=='paused'
            and state.get('runtime_status')=='analysis_paused' and workflow.get('status')=='paused'
            and isinstance(phase,str)
            and reason in {'analysis_output_incomplete','analysis_provider_unavailable','model_output_limit','insufficient_context_budget','analysis_checkpoint_unavailable'})
        failure=review.get('workflow_failure') or {}
        selection=(workflow.get('completed') or {}).get(phase) or {}
        # Older complete-handoff code validated a full reading plan after the
        # phase checkpoint, although its seed packer had omitted work IDs.
        # Restore only this evidenced contract failure; source/budget/binding
        # checks below still apply, and the analyst invalidates just that phase.
        retained_selection_failure=(record['status']=='failed' and state.get('status')=='failed'
            and (state.get('organization_research') or {}).get('research_handoff_policy')=='adrs-complete-evidence-handoff-v2'
            and failure.get('execution_id')==str(record['execution_id'])
            and failure.get('error_type')=='ValueError' and failure.get('message')=='reading_plan_incomplete'
            and phase in {'question:landscape','question:reading_selection'}
            and bool(((selection.get('context') or {}).get('publication_seed') or {}).get('omitted_output_ids'))
            and isinstance((selection.get('organization_data') or {}).get('reading_plan'),list))
        recoverable=recoverable or retained_selection_failure
        coverage_repair=False
        if (record['status']=='paused' and state.get('status')=='paused'
                and state.get('runtime_status')=='report_paused' and workflow.get('status')=='completed'
                and (state.get('organization_research') or {}).get('research_handoff_policy')=='adrs-complete-evidence-handoff-v2'
                and not root.get('retained_identity_coverage_repair')):
            from app.research_context import identity_batches
            batches=identity_batches([deserialize_evidence(item) for item in state.get('collected_evidence',[])],
                acquired_only=True,configuration=state['organization_research'])
            missing=[{'phase_id':f'extract_publications:{index+1}','evidence_ids':ids}
                for index,ids in enumerate(batches) if ids and f'extract_publications:{index+1}' not in workflow.get('completed',{})]
            if missing:
                coverage_repair=True
                root['retained_identity_coverage_repair']={'missing_batches':missing,
                    'reason':'acquired_article_omitted_from_identity_reading','new_acquisition':False}
        recoverable=recoverable or coverage_repair
        failures=(workflow.get('failed_attempts') or {}).get(phase) or []
        if failures and (failures[-1].get('admission') or {}).get('reason')=='no_acquired_source_fits':
            from app.research_context import retained_revision_handoff
            if retained_revision_handoff(state,_synthesis_question(state),
                    _skill_prompt(state,'analyst') or None,_agent_skill_hints(state,'analyst')) is None:
                raise HTTPException(409,'analysis_source_acquisition_required')
    if (not recoverable or str(root.get('owner_id'))!=str(principal.id)
            or str(root.get('session_id'))!=session_id or str(state.get('task_id'))!=session_id
            or root.get('execution_id')!=str(record['execution_id'])
            or state.get('user_query')!=record['user_query']
            or state.get('skill_context')!=_json_object(record['skill_context'])
            or workflow.get('schema_version')!='adrs-analysis-questions-v2'
            or state.get('pending_approvals')):
        raise HTTPException(409,f'{stage}_checkpoint_not_recoverable')
    retained_contract=bool(report_resume and review.get('last_error_category')=='report_contract_invalid'
        and isinstance(module_report.get('raw_model_response'),str) and module_report['raw_model_response'].strip()
        and not module_report.get('validation_errors') and module_report.get('reading_structure'))
    serialization_recovery=(report_resume and bool(section_candidates)
        and review.get('reason')=='section_writing_inputs_changed'
        and any(not (item.get('report_context') or {}).get('section_binding_version')
            for item in section_candidates.values()))
    if serialization_recovery:
        async with pool.acquire() as conn:
            dispatched=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM research_model_receipts
                WHERE session_id=$1::uuid AND owner_id=$2::uuid AND execution_id=$3::uuid)''',
                session_id,principal.id,record['execution_id'])
        serialization_recovery=not dispatched
    section_continuation=(report_resume and bool(section_candidates) and review.get('reason') in {
        'section_evidence_bundle_exceeds_context','section_repair_original_allowance_insufficient',
        'section_writing_original_allowance_insufficient'})
    report_resume_limit=4 if section_continuation else 2 if retained_contract or serialization_recovery else 1
    if section_continuation and (state.get('budget_state') or {}).get('budget_policy_version')==4:
        from app.recovery_policy import ROOT_RECOVERY_LIMIT
        report_resume_limit=max(0,ROOT_RECOVERY_LIMIT-int(root.get('automatic_recovery_attempts') or 0))
    # Explicit owner continuation of newly saved work is not an automatic
    # retry. Each protected section frontier may be resumed only once. Existing
    # receipts, attempt history, source bindings and deadline remain intact.
    progress_frontier=None
    if section_continuation or retained_contract:
        from app.query_understanding import identity
        current_sections=sorted(section_candidates)
        previous=root.get('report_continuation_sections') or []
        if set(current_sections)>set(previous):
            progress_frontier=identity(current_sections)
        if retained_contract and not progress_frontier:
            history=module_report.get('repair_history') or []
            previous_issues=root.get('report_continuation_contract_issues')
            if previous_issues is None and history:
                previous_issues=len(history[0].get('issues') or [])
            if previous_issues is not None and len(module_report.get('issues') or [])<previous_issues:
                progress_frontier=identity({'contract':module_report['raw_model_response']})
    if report_resume and not answer and int(root.get('report_resume_attempts') or 0)>=report_resume_limit and not progress_frontier:
        raise HTTPException(409,'report_resume_attempt_limit')
    if reader_revision and not reader_progress_resume and int(root.get('reader_revision_attempts') or 0)>=1 and not (explicit_refinement or reader_partition_recovery or reader_transport_recovery or reader_checkpoint_recovery or reader_budget_recovery or reader_section_recovery or reader_editor_progress or reader_correction_recovery or reader_claim_contract_recovery or reader_claim_progress or reader_note_recovery):
        raise HTTPException(409,'reader_revision_attempt_limit')
    if supported_finalization and int(root.get('supported_finalization_attempts') or 0)>=1:
        raise HTTPException(409,'supported_finalization_attempt_limit')
    if delivery_resume and not source_page_recovery and int(root.get('delivery_resume_attempts') or 0)>=1:
        raise HTTPException(409,'delivery_resume_attempt_limit')
    if audit_resume and not (reader_revision or supported_finalization or delivery_resume or audit_mode_recovery or audit_pending_recovery or proposal_review_recovery or quality_resume or surface_resume or audit_unit_recovery) and int(root.get('audit_resume_attempts') or 0)>=1:
        raise HTTPException(409,'audit_resume_attempt_limit')
    if not report_stage and int((workflow.get('attempts') or {}).get(phase,0))>=10:
        raise HTTPException(409,'analysis_phase_attempt_limit')
    current=await current_synthesis_state(state)
    if current.get('collected_evidence')!=state.get('collected_evidence'):
        raise HTTPException(409,'analysis_sources_changed')
    if not analysis_input_matches(state,_synthesis_question(state),
            _skill_prompt(state,'analyst') or None,_agent_skill_hints(state,'analyst'),
            [deserialize_evidence(item) for item in state.get('collected_evidence',[])]):
        # Older synthesis filtered into public-then-private order locally,
        # while the graph retained acquisition order. Recover only that exact
        # historical view when its complete input binding still matches.
        retained=state.get('collected_evidence',[])
        legacy_order=[item for item in retained if item.get('source_type')!='knowledge_base']+[
            item for item in retained if item.get('source_type')=='knowledge_base']
        legacy_expected=analysis_binding(_synthesis_question(state),state.get('organization_research'),
            _skill_prompt(state,'analyst') or None,_agent_skill_hints(state,'analyst'),
            [deserialize_evidence(item) for item in legacy_order],packing_version=workflow_packing_version(workflow),
            research_strategy_version=workflow.get('research_strategy_version'))
        if workflow.get('binding')!=legacy_expected:
            raise HTTPException(409,'analysis_inputs_changed')
        state['collected_evidence']=legacy_order
        workflow['input_order_recovery']={
            'version':'adrs-retained-synthesis-order-v1',
            'reason':'exact_legacy_public_then_private_binding',
            'evidence_ids':[item.get('evidence_id') for item in legacy_order],
        }
    # Reject missing/future clock identities; never establish a fresh start time.
    try:
        started=datetime.fromisoformat(state.get('created_at') or root['created_at'])
        if started.tzinfo:started=started.astimezone(UTC).replace(tzinfo=None)
        database_start=record['created_at']
        if database_start.tzinfo:database_start=database_start.astimezone(UTC).replace(tzinfo=None)
        started=min(started,database_start)
        if started>utc_now_naive():raise ValueError('future_start')
    except (ValueError,TypeError,KeyError):
        raise HTTPException(409,'analysis_original_deadline_unavailable')
    state['created_at']=started.isoformat()
    if not report_stage and reason=='analysis_checkpoint_unavailable':
        from app.db.execution_control import receipt_budget
        async with pool.acquire() as conn:
            state['budget_state']=await receipt_budget(conn,session_id,principal.id,state.get('budget_state') or {})
        current_budget=state['budget_state']
        if (current_budget.get('inflight_model_requests') or current_budget.get('reserved_inflight_tokens')
                or current_budget.get('reserved_inflight_tool_calls')):
            raise HTTPException(409,'analysis_receipts_pending')
    budget=_build_budget_state(state)
    allowance=_stage_model_budget({**state,'budget_state':budget},'report' if report_stage else 'analyst')
    import time
    cost_exhausted=budget.get('max_cost_usd') is not None and float(budget.get('used_cost_usd') or 0)>=float(budget['max_cost_usd'])
    # This route never dispatches new acquisition. Tool exhaustion cannot
    # erase the separate remaining model allowance; cost/time still apply.
    if (budget.get('hard_stop_reason') not in {None,'tool_call_limit'} or cost_exhausted
            or allowance.available('audit' if audit_resume else 'research')<1024
            or (allowance.deadline is not None and time.monotonic()>=allowance.deadline)):
        raise HTTPException(409,f'{stage}_original_allowance_exhausted')
    # Refuse a known route change before consuming this root's one continuation
    # or replacing its execution. Dispatch rechecks it for later races as well.
    if state.get('model_routing'):
        await bind_owner_model(principal.id)
        from app.model_routing import validate_current
        from app.llm_budget import TokenBudgetExceeded
        try:validate_current(state['model_routing'])
        except TokenBudgetExceeded as error:
            raise HTTPException(409,{'category':error.reason,
                'model_configuration_change':getattr(error,'routing_change',None)}) from None
    budget['model_stop_reason']=None
    state.update(status='running',runtime_status='running',budget_state=budget)
    state['review_status']={**(state.get('review_status') or {}),'blocked':False,'reason':None,
        'last_error_category':None,'runtime_status':'running','budget_state':budget}
    old_failure=state['review_status'].pop('workflow_failure',None)
    state['review_status'].pop('automatic_recovery_blocked',None)
    if old_failure:
        state['review_status']['prior_workflow_failures']=[
            *(state['review_status'].get('prior_workflow_failures') or []),old_failure][-8:]
    execution_id=str(uuid.uuid4())
    from app.planning_control import rebind_checkpoint_plan,PlanningError
    try:rebind_checkpoint_plan(state,execution_id,record['execution_id'])
    except PlanningError as error:raise HTTPException(409,error.category) from None
    state['review_status'].update(plan_manifest=state.get('plan_manifest'),plan_history=state.get('plan_history'))
    state['session']={**root,'status':'running','execution_id':execution_id}
    state['session']['audit_resume_mode']=audit_resume
    state['session'].pop('quality_revision_source', None)
    state['session'].pop('quality_revision_reply', None)
    if quality_revision:
        state['session']['quality_revision_source'] = report_identity(state['final_report'])
        state['review_status']['report_binding'] = report_binding(state)
        if answer:
            entry = {'discussion_id': answer.discussion_id, 'execution_id': str(answer.execution_id),
                     'action': 'narrow', 'reply': answer.reply.strip(),
                     'claim_ids': [item['claim_id'] for item in discussion['items']]}
            state['session']['quality_revision_reply'] = entry['reply']
            state['session']['evidence_dialogue'] = [*(root.get('evidence_dialogue') or []), entry][-20:]
            state['review_status'].pop('evidence_discussion', None)
            state['review_status'].pop('pause_diagnosis', None)
    state['session']['audit_unit_resume_mode']=audit_unit_recovery
    if audit_resume:
        state['session'].pop('report_candidate_resume',None)
        state['session'].pop('report_contract_resume',None)
    state['session']['reader_revision_mode']=reader_revision and not reader_progress_resume
    state['session']['reader_progress_resume_mode']=reader_progress_resume
    if reader_candidate:
        state['organization_result']['report_candidate_draft']={**reader_candidate,'binding':report_binding(state),
            'execution_id':execution_id,'resumed_from_execution_id':reader_candidate.get('execution_id')}
    if explicit_refinement:
        findings=state['organization_result']
        findings.setdefault('editorial_history',[]).append({
            'execution_id':str(record['execution_id']),'report':state['final_report'],
            'module_report':deepcopy(module_report),'audit':deepcopy(review.get('final_report_audit'))})
        if interrupted_refinement:
            # The complete source-bound candidate was committed before its
            # worker died. Reuse its content, never approve the unfinished audit.
            module_report=deepcopy(refinement_candidate['module_report'])
            findings['module_report']=module_report
            state['final_report']=refinement_candidate['content']
            state['citations']=deepcopy(refinement_candidate['citations'])
        findings['editorial_request']={'feedback':refinement.feedback,
            'mode':refinement.mode,
            'source_execution_id':str(record['execution_id']),
            'source_report_identity':report_identity(state['final_report']),
            'authority':'explicit_owner_refinement','policy':'adrs-section-editor-v3'}
        for key in ('report_editor_sections','report_candidate'):
            findings.pop(key,None)
    state['session']['supported_finalization_mode']=supported_finalization
    if supported_finalization:state['session']['supported_finalization_attempts']=int(root.get('supported_finalization_attempts') or 0)+1
    if delivery_resume:state['session']['delivery_resume_attempts']=int(root.get('delivery_resume_attempts') or 0)+1
    if source_page_recovery:state['session']['source_page_resume_frontier']=source_page_frontier
    if source_page_interrupted:
        state['session']['source_page_interruption_attempts']=int(root.get('source_page_interruption_attempts') or 0)+1
    if source_context_recovery:
        state['session'].update(source_page_context_contract=REPORT_CONTEXT_CONTRACT,
            source_page_context_finalization=True)
    if reader_revision:state['session']['reader_revision_attempts']=int(root.get('reader_revision_attempts') or 0)+1
    if reader_transport_recovery:state['session']['reader_transport_recovery']=True
    if reader_checkpoint_recovery:state['session']['reader_checkpoint_frontier']=reader_checkpoint_frontier
    if reader_budget_recovery:state['session']['reader_budget_revision']=adjustment['revision']
    if reader_section_recovery:state['session']['reader_section_frontier']=reader_section_frontier
    if reader_unit_recovery:state['session']['reader_delete_contract']=READER_DELETE_CONTRACT
    if reader_audit_edit_recovery:state['session']['reader_audit_edit_contract']=READER_AUDIT_EDIT_CONTRACT
    if reader_editor_progress:state['session']['reader_continuation_sections']=editor_sections
    if reader_correction_recovery:state['session']['reader_correction_frontier']=correction_frontier
    if quality_resume and quality.get('binding'):state['session']['reader_quality_resume_binding']=quality['binding']
    if reader_packet_recovery:state['session']['reader_review_packet_contract']=PACKET_CONTRACT
    if reader_impact_recovery:state['session']['reader_impact_frontier']=reader_impact_frontier
    if quality_contract_recovery:state['session']['reader_quality_contract_resume']=REVIEW_CONTRACT
    state['session']['proposal_review_mode']=proposal_review_recovery
    state['session']['audit_pending_compaction']=audit_pending_recovery
    if audit_pending_recovery:state['session']['audit_pending_frontier']=audit_pending_frontier
    if proposal_review_recovery:state['session']['proposal_review_contract']=PROPOSAL_REVIEW_CONTRACT
    if surface_resume:state['session']['surface_resume_binding']=surface['binding']
    if audit_unit_recovery:state['session']['audit_unit_frontier']=audit_unit_frontier
    if reader_claim_progress:
        state['session']['reader_claim_frontier']=reader_claim_frontier
        state['session']['reader_claim_remaining']=repair_rounds[-1]['after']
    if reader_claim_contract_recovery:
        state['session']['reader_claim_edit_contract']=CLAIM_EDIT_CONTRACT
        state['session']['reader_claim_remaining']=sum(row.get('verification_required',True) and row.get('status')!='supported'
            for row in (review.get('final_report_audit') or {}).get('claims',[]))
    if clause_format_recovery:state['session']['reader_clause_format_recovery']=True
    if explicit_refinement or reader_note_recovery:state['session'].pop('reader_claim_remaining',None)
    if reader_note_recovery:state['session']['reader_note_binding']=quality['binding']
    if report_resume:
        state['session']['report_resume_attempts']=int(root.get('report_resume_attempts') or 0)+1
        if progress_frontier:
            state['session']['report_continuation_sections']=sorted(section_candidates)
            state['session']['report_continuation_frontier']=progress_frontier
            if retained_contract:
                state['session']['report_continuation_contract_issues']=len(module_report.get('issues') or [])
        state['session']['report_contract_resume']=retained_contract
        state['session']['report_candidate_resume']=bool(candidate or section_candidates)
        if section_candidates:
            state['organization_result']['report_section_drafts']={key:{**value,'binding':report_binding(state),
                'execution_id':execution_id,'resumed_from_execution_id':value.get('execution_id')}
                for key,value in section_candidates.items()}
        if candidate:
            # Rebind only after all existing owner, source, allowance and route
            # checks. The transaction below fences the old checkpoint/execution.
            candidate={**candidate,'binding':report_binding(state),'execution_id':execution_id,
                'resumed_from_execution_id':candidate.get('execution_id')}
            state['organization_result']['report_candidate_draft']=candidate
        state['review_status']['report_resume_attempts']=state['session']['report_resume_attempts']
    if audit_resume and not (reader_revision or supported_finalization or delivery_resume):
        state['session']['audit_resume_attempts']=int(root.get('audit_resume_attempts') or 0)+1
        state['review_status']['audit_resume_attempts']=state['session']['audit_resume_attempts']
    async with pool.acquire() as conn,conn.transaction():
        locked=await conn.fetchrow('''SELECT s.status,s.execution_id,r.checkpoint_seq,s.final_report,
            s.review_status #>> '{evidence_discussion,id}' AS discussion_id
            FROM research_sessions s JOIN session_runtime_state r ON r.session_id=s.id
            WHERE s.id=$1::uuid AND s.owner_id=$2::uuid FOR UPDATE OF s,r''',session_id,principal.id)
        if (not locked or locked['status']!=record['status'] or locked['execution_id']!=record['execution_id']
                or locked['checkpoint_seq']!=record['checkpoint_seq']):
            raise HTTPException(409,f'{stage}_checkpoint_changed')
        if quality_revision and (locked['final_report'] != state['final_report']
                or locked['discussion_id'] != (answer.discussion_id if answer else None)):
            raise HTTPException(409, 'evidence_question_changed')
        if reader_progress_resume or answer:
            # Settlement can update the ledger without advancing the draft checkpoint.
            from app.db.execution_control import receipt_budget
            latest = await receipt_budget(conn, session_id, principal.id, budget)
            if latest.get('inflight_model_requests') or latest.get('reserved_inflight_tool_calls'):
                raise HTTPException(409, 'reader_receipts_pending')
            state['budget_state'] = latest
            current_allowance = _stage_model_budget(state, 'report')
            if (current_allowance.available('audit') < 1024 or (current_allowance.deadline is not None and time.monotonic() >= current_allowance.deadline)
                    or latest.get('max_cost_usd') is not None and latest['used_cost_usd'] >= latest['max_cost_usd']):
                raise HTTPException(409, 'reader_original_allowance_exhausted')
            state['review_status']['budget_state'] = latest
            state['session'].update(total_tokens=latest['used_total_tokens'], total_cost_usd=latest['used_cost_usd'])
        if source_page_interrupted and not source_context_recovery:
            if await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM research_model_receipts
                    WHERE session_id=$1::uuid AND owner_id=$2::uuid AND execution_id=$3::uuid)''',
                    session_id,principal.id,record['execution_id']):
                raise HTTPException(409,'delivery_receipts_changed')
        await conn.execute('''UPDATE research_sessions SET status='running',execution_id=$3::uuid,
            review_status=$4::jsonb,completed_at=NULL,updated_at=NOW()
            WHERE id=$1::uuid AND owner_id=$2::uuid''',session_id,principal.id,execution_id,dumps_json(state['review_status']))
        await conn.execute('''UPDATE session_runtime_state SET state_snapshot_json=$2::jsonb,
            runtime_status='running',public_status='running',last_heartbeat_at=NOW()
            WHERE session_id=$1::uuid''',session_id,dumps_json(state))
        from app.research_jobs import enqueue
        await enqueue(conn,session_id=session_id,query=state['user_query'],
            max_revision=int(root.get('max_revisions',3)),user_confirmed=bool(state.get('user_confirmed')),
            use_internal_docs=bool(state.get('use_internal_docs')),rag_group=state.get('rag_group'),
            output_length=state.get('output_length','medium'),skill_context=state.get('skill_context'),
            owner_id=principal.id,channels=root.get('channels',[]),resume_state=state,execution_id=execution_id,
            resume_at='report_resume' if report_stage else 'analysis_resume')
    await get_sse_manager().begin_run(session_id)
    return {'session_id':session_id,'execution_id':execution_id,'status':'running','resumed':True}

@controlled_execution
@owner_model_execution
async def run_research_workflow(
    session_id: str,
    query: str,
    max_revision: int = 3,
    user_confirmed: bool = False,
    use_internal_docs: bool = False,
    rag_group: str | None = None,
    output_length: str = "medium",
    skill_context: dict[str, Any] | None = None,
    owner_id: str | None = None,
    channels: list[ChannelName] | None = None,
    resume_state: dict[str, Any] | None = None,
    execution_id: str | None = None,
    organization_research: dict[str, Any] | None = None,
    query_understanding: dict[str, Any] | None = None,
    resume_at: str = 'approval_resume',
    initial_budget: dict[str, Any] | None = None,
    frozen_model_routing: dict[str, Any] | None = None,
    original_created_at: str | None = None,
):
    """
    Execute the LangGraph research workflow in background.

    This function:
    1. Compiles the StateGraph
    2. Creates the initial state
    3. Streams events via SSE
    4. Saves final results to the database
    """
    sse = get_sse_manager()
    runtime_persistence = RuntimePersistence()
    harness = None  # A file mirror failure cannot prevent root-state persistence.

    try:
        budget = deepcopy((resume_state or {}).get('budget_state') or initial_budget or get_research_budget(output_length))
        state = deepcopy(resume_state) if resume_state is not None else create_initial_state(query, session_id)
        await bind_owner_model(owner_id)
        if resume_state is None:
            from app.model_routing import freeze_model_routing
            from app.data_governance import model_class
            state['model_routing']=deepcopy(frozen_model_routing) if frozen_model_routing else freeze_model_routing(private=use_internal_docs,
                data_class=model_class(((query_understanding or {}).get('data_governance') or {}).get('initial_class','internal' if use_internal_docs else 'public')),
                deep=((query_understanding or {}).get('slots') or {}).get('depth')=='deep',
                complexity=((query_understanding or {}).get('complexity') or {}).get('level','moderate'))
            state["organization_research"] = organization_research
            state['query_understanding'] = deepcopy(query_understanding)
            state['planning_policy'] = deepcopy((((query_understanding or {}).get('complexity') or {}).get('limits') or {}).get('planning_policy'))
            state["review_status"] = {"organization_research": organization_research, 'query_understanding':query_understanding}
            state.setdefault("session", {})["owner_id"] = owner_id
            if owner_id:
                try:
                    from app.db.presets import retrieve_episodic_memory
                    ep_pool = await get_db_pool()
                    async with ep_pool.acquire() as ep_conn:
                        recalled_episodes = await retrieve_episodic_memory(ep_conn, str(owner_id), query, limit=5)
                    if recalled_episodes:
                        state["session"]["cross_task_episodes"] = recalled_episodes
                except Exception as ep_err:
                    logger.warning(f"Failed to recall cross-task Reflexion episodes: {ep_err}")
            state["session"]["channels"] = channels or []
            state["session"]["max_revisions"] = max_revision
            state["session"]["output_length"] = output_length
            extra_constraints = ((query_understanding or {}).get('slots') or {}).get('additional_constraints', '')
            decision = build_guardrail_decision(query + '\n' + extra_constraints, user_confirmed=user_confirmed)
            state["guardrail_decision"] = decision.model_dump()
            state["user_confirmed"] = user_confirmed
            state["use_internal_docs"] = use_internal_docs
            state["rag_group"] = rag_group if use_internal_docs else None
            state["output_length"] = output_length
            state["retrieval_policy"] = {
                "mode": "web_with_internal_docs" if use_internal_docs else "public_web",
                "use_internal_docs": use_internal_docs,
                "rag_group": state["rag_group"],
                "rag_hit_count": 0,
            }
            state["session"]["prompt_profile"] = decision.prompt_profile.value
            state["session"]["enabled_tools"] = _task_tool_allowlist(skill_context or {}, decision.enabled_tools)
            state["session"]["prompt_template"] = compose_guardrail_prompt(query, decision)
            state["runtime_status"] = RuntimeStatus.RUNNING.value
            state["skill_context"] = skill_context or {}
            started_segment_iso = utc_now_naive().isoformat()
            state["budget_state"] = {
                "budget_profile": output_length,
                "estimated": True,
                **budget,
                "used_total_tokens": 0,
                "used_cost_usd": 0.0,
                "used_tool_calls": 0,
                "elapsed_wall_clock_seconds": 0,
                "active_elapsed_seconds": 0.0,
                "segment_started_at": started_segment_iso,
                "hard_stop_reason": None,
                "warning": False,
            }
            state["session"]["harness_state_version"] = 1
            state["session"]["checkpoint_seq"] = 0
            state["session"]["skill_context"] = skill_context or {}
        else:
            resumed_budget = state.setdefault("budget_state", dict(budget))
            if resumed_budget.get("active_elapsed_seconds") is None:
                resumed_budget["active_elapsed_seconds"] = float(resumed_budget.get("elapsed_wall_clock_seconds") or 0.0)
            resumed_budget["segment_started_at"] = utc_now_naive().isoformat()
        state["session"]["execution_id"] = execution_id
        if original_created_at:
            from app.research_limits import effective_research_start
            started = effective_research_start(original_created_at, state, budget, now=utc_now_naive())
            state['created_at']=state['session']['created_at']=started.isoformat()
        # The execution decorator has claimed a running root. Initial state
        # defaults are pending and must not undo that admission in the first save.
        state['status']=TaskStatus.RUNNING.value
        state['session']['status']=TaskStatus.RUNNING.value
        persisted = await runtime_persistence.persist_runtime_snapshot(
            session_id=session_id,
            state=state,
            current_batch=[],
            checkpoint_ref=None,
        )
        if persisted is False:
            return
        if resume_state is not None:
            await sse.begin_run(session_id)
        await sse.publish(session_id, "workflow_start", {
            "session_id": session_id, "query": state["user_query"],
            "organization_research": state.get("organization_research"),
            'query_understanding': {key: (state.get('query_understanding') or {}).get(key)
                for key in ('schema_version','interpretation_id','query_type','slots','temporal','complexity','notes')},
            "timestamp": utc_now_naive().isoformat(),
        })
        await current_control().mirror_runtime(harness)

        # Compile graph
        graph = compile_research_graph()

        # Run with streaming
        config = {
            'recursion_limit': 4096 if budget.get('unlimited') else min(4096, max(64,
                (PlanningPolicy.model_validate(state.get('planning_policy') or {}).max_plan_nodes + int(budget.get('max_tool_calls') or 0))*6
                + int(state.get('session', {}).get('max_revisions', 3))*16)),
            "configurable": {
                "thread_id": f"{session_id}:{uuid.uuid4()}",
            }
        }

        graph_input = state
        if resume_state is not None:
            if resume_at not in {'approval_resume','analysis_resume','report_resume','user_resume'}:
                raise ValueError('unsupported_resume_stage')
            graph.update_state(config, state, as_node=resume_at)
            graph_input = None
        def _sse_update_preview(val: Any) -> str:
            """Bounded O(1) preview avoiding recursive projection over multi-MB state collections."""
            if not val:
                return ""
            if isinstance(val, str):
                return str(projection(val[:600]))[:500]
            if isinstance(val, (int, float, bool)):
                return str(val)
            if isinstance(val, list):
                if len(val) > 12:
                    return f"[{len(val)} items]"
                return str(projection(val))[:500]
            if isinstance(val, dict):
                if len(val) > 20:
                    sample_keys = list(val.keys())[:8]
                    return f"{{keys={sample_keys}, total={len(val)}}}"
                return str(projection(val))[:500]
            return str(val)[:500]

        accumulated_state = dict(state)
        accumulated_state["session"] = dict(state.get("session") or {})
        last_chunk = accumulated_state
        checkpoint_seq = int(state["session"].get("checkpoint_seq", 0))
        async for mode, chunk in graph.astream(graph_input, config, stream_mode=["updates", "values"]):
            check_execution()
            await current_control().flush_traces()
            if isinstance(chunk, dict):
                if mode == "updates":
                    for update in _iter_state_updates(chunk):
                        for key, value in update.items():
                            if key == "agent_trace":
                                for event in value:
                                    event_type = event.get("event_type", "trace") if isinstance(event, dict) else "trace"
                                    await sse.publish(session_id, event_type, event)
                            elif key == "crawl_telemetry":
                                if isinstance(value, dict) and value:
                                    await sse.publish(session_id, "web_crawl_wave", value, persist=False)
                            elif key in {"discovered_urls_count", "fetched_pages_count"}:
                                continue
                            elif key in {'tool_result_envelopes','tool_handoffs','accepted_tool_operations','evidence_store','tool_histories'}:
                                await sse.publish(session_id, 'state_update', {'key':key,'count':len(value or {})})
                            else:
                                await sse.publish(session_id, "state_update", {"key": key, "value": _sse_update_preview(value)})
                    continue
                # LangGraph stream_mode='values' yields a fresh state dict per superstep;
                # shallow-copy top-level + session dict instead of multi-MB recursive deepcopy (PRF-08).
                accumulated_state = dict(chunk)
                accumulated_state["session"] = dict(chunk.get("session") or {})
                last_chunk = accumulated_state
                checkpoint_state = accumulated_state
                checkpoint_batch = checkpoint_state.get("current_executing_nodes", [])
                checkpoint_ref = None
                snapshot = None
                try:
                    snapshot = graph.get_state(config)
                    checkpoint_ref = getattr(snapshot, "config", None)
                except (OSError, RuntimeError, TypeError, ValueError):
                    checkpoint_ref = None
                checkpoint_seq += 1
                checkpoint_state.setdefault("session", {})
                checkpoint_state["session"]["checkpoint_seq"] = checkpoint_seq
                persisted = await runtime_persistence.persist_runtime_snapshot(
                    session_id=session_id,
                    state=checkpoint_state,
                    current_batch=checkpoint_batch,
                    checkpoint_ref=str(checkpoint_ref) if checkpoint_ref is not None else None,
                )
                if persisted is False:
                    return
                await current_control().mirror_runtime(harness)

                from app.db.research_pause import pause_at_boundary
                diagnosis=(checkpoint_state.get('review_status') or {}).get('pause_diagnosis')
                if diagnosis:
                    await sse.publish(session_id,'state_update',{'pause_diagnosis':diagnosis})
                paused=None
                if snapshot is not None:
                    pool=await get_db_pool()
                    async with pool.acquire() as conn,conn.transaction():
                        paused=await pause_at_boundary(conn,current_control().binding,
                            getattr(snapshot,'next',()))
                if paused:
                    await current_control().mirror_runtime(harness)
                    await sse.publish(session_id,'done',paused)
                    return

        # Full values snapshots preserve initial context and reducer semantics.
        final_state: dict[str, Any] = accumulated_state if accumulated_state else last_chunk
        check_execution()

        # Save results to database
        if final_state:
            pool = await get_db_pool()
            async with pool.acquire() as conn:
                completed_at = utc_now_naive()
                citations = final_state.get("citations", [])
                tool_histories = final_state.get("tool_histories", [])
                tool_call_total = sum(
                    len(history.get("tool_calls", []))
                    for history in tool_histories
                    if isinstance(history, dict)
                )
                tool_call_errors = sum(
                    sum(1 for call in history.get("tool_calls", []) if call.get("status") == "error")
                    for history in tool_histories
                    if isinstance(history, dict)
                )
                pending_approval_count = len(final_state.get("pending_approvals", []))
                runtime_status = final_state.get("runtime_status", final_state.get("status", TaskStatus.COMPLETED.value))
                review_status = dict(final_state.get("review_status") or {})
                review_status["organization_research"] = final_state.get("organization_research")
                review_status["organization_result"] = final_state.get("organization_result")
                review_status['query_understanding'] = final_state.get('query_understanding')
                if (final_state.get('query_understanding') or {}).get('data_governance'):
                    from app.data_governance import effective_context, maximum
                    review_status['effective_class'] = maximum(
                        review_status.get('effective_class'), effective_context(final_state)['data_class'])
                for key in ('plan_manifest', 'plan_history', 'iteration_control', 'planning_policy', 'crawl_telemetry'):
                    review_status[key] = final_state.get(key)
                tool_audit_rows = normalize_tool_audit_rows(
                    session_id=session_id,
                    tool_histories=tool_histories,
                    node_outcomes=final_state.get("node_outcomes", []),
                )
                session_budget_state = dict(final_state.get("budget_state") or {})
                from app.research_limits import active_elapsed_seconds as compute_active_elapsed_seconds
                final_active = compute_active_elapsed_seconds({"status": "running"}, session_budget_state, now=completed_at)
                if final_active is not None:
                    session_budget_state["active_elapsed_seconds"] = round(final_active, 2)
                    session_budget_state["segment_started_at"] = None
                review_status.update({
                    "runtime_status": runtime_status,
                    "pending_approval_count": pending_approval_count,
                    "budget_state": session_budget_state,
                    "tool_audit_summary": {
                        "total_calls": tool_call_total,
                        "error_calls": tool_call_errors,
                        "persisted_calls": len(tool_audit_rows),
                    },
                })
                last_error_category = None
                for outcome in reversed(final_state.get("node_outcomes", [])):
                    if isinstance(outcome, dict) and outcome.get("error_category"):
                        last_error_category = outcome.get("error_category")
                        break
                if last_error_category and not review_status.get('last_error_category'):
                    review_status["last_error_category"] = last_error_category
                async with conn.transaction():
                    binding=await conn.fetchrow('SELECT owner_id,execution_id,status FROM research_sessions WHERE id=$1::uuid FOR UPDATE',session_id)
                    if (not binding or binding['status']=='canceled'
                            or (execution_id and str(binding['execution_id'])!=str(execution_id))
                            or (owner_id and str(binding['owner_id'])!=str(owner_id))):return
                    session_budget_state=await receipt_budget(conn,session_id,owner_id,session_budget_state)
                    final_state['budget_state']=session_budget_state
                    review_status['budget_state']=session_budget_state
                    final_state.setdefault('session',{}).update(total_tokens=int(session_budget_state.get('used_total_tokens') or 0),
                        total_cost_usd=float(session_budget_state.get('used_cost_usd') or 0))
                    if binding['owner_id']:
                        from app.evidence_ingestion import reconcile_evidence_ledger
                        from app.db.report_delivery import retain_report_version
                        retained=await conn.fetchval("SELECT state_snapshot_json->'evidence_ledger' FROM session_runtime_state WHERE session_id=$1::uuid",session_id)
                        retained=_json_object(retained)
                        archive_state={**final_state,'evidence_ledger':reconcile_evidence_ledger(final_state,retained or None,
                            owner_id=str(binding['owner_id']),session_id=str(session_id))}
                        report_version=await retain_report_version(conn,archive_state,review_status,
                            owner_id=str(binding['owner_id']),session_id=str(session_id))
                        if report_version:review_status['report_version_id']=report_version
                    await conn.execute(
                        """
                        UPDATE research_sessions
                        SET status = $1::varchar,
                            guardrail_decision = $2::jsonb,
                            guardrail_trace = $3::jsonb,
                            evidence_status = $4::jsonb,
                            review_status = $5::jsonb || CASE WHEN review_status ? 'user_meta'
                                THEN jsonb_build_object('user_meta',review_status->'user_meta') ELSE '{}'::jsonb END
                                || CASE WHEN review_status ? 'user_control'
                                THEN jsonb_build_object('user_control',review_status->'user_control') ELSE '{}'::jsonb END,
                            prompt_profile = $6,
                            prompt_template = $7,
                            enabled_tools = $8::jsonb,
                            final_report = $9,
                            citations = $10::jsonb,
                            agent_trace = $11::jsonb,
                            total_tokens = $12,
                            total_cost_usd = $13,
                            updated_at = $14::timestamp,
                            completed_at = CASE WHEN $1::varchar = 'completed' THEN $14::timestamp ELSE NULL END
                        WHERE id = $15::uuid
                        """,
                        final_state.get("status", TaskStatus.COMPLETED.value),
                        dumps_json(final_state.get("guardrail_decision")),
                        dumps_json(final_state.get("guardrail_trace", [])),
                        dumps_json(final_state.get("evidence_status")),
                        dumps_json(review_status),
                        final_state.get("session", {}).get("prompt_profile"),
                        final_state.get("session", {}).get("prompt_template"),
                        dumps_json(final_state.get("session", {}).get("enabled_tools", [])),
                        final_state.get("final_report", ""),
                        dumps_json(citations),
                        dumps_json(final_state.get("agent_trace", [])),
                        int(final_state.get("session", {}).get("total_tokens", session_budget_state.get("used_total_tokens", 0)) or 0),
                        float(final_state.get("session", {}).get("total_cost_usd", session_budget_state.get("used_cost_usd", 0.0)) or 0.0),
                        completed_at,
                        session_id,
                    )
                    await conn.execute(
                        """
                        INSERT INTO session_budget_state (
                            session_id,
                            max_total_tokens,
                            max_cost_usd,
                            max_tool_calls,
                            max_wall_clock_seconds,
                            max_retries_per_tool,
                            used_total_tokens,
                            used_cost_usd,
                            used_tool_calls,
                            elapsed_wall_clock_seconds,
                            hard_stop_reason,
                            updated_at
                        )
                        VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                        ON CONFLICT (session_id) DO UPDATE SET
                            max_total_tokens = EXCLUDED.max_total_tokens,
                            max_cost_usd = EXCLUDED.max_cost_usd,
                            max_tool_calls = EXCLUDED.max_tool_calls,
                            max_wall_clock_seconds = EXCLUDED.max_wall_clock_seconds,
                            max_retries_per_tool = EXCLUDED.max_retries_per_tool,
                            used_total_tokens = EXCLUDED.used_total_tokens,
                            used_cost_usd = EXCLUDED.used_cost_usd,
                            used_tool_calls = EXCLUDED.used_tool_calls,
                            elapsed_wall_clock_seconds = EXCLUDED.elapsed_wall_clock_seconds,
                            hard_stop_reason = EXCLUDED.hard_stop_reason,
                            updated_at = EXCLUDED.updated_at
                        """,
                        session_id,
                        session_budget_state.get("max_total_tokens"),
                        session_budget_state.get("max_cost_usd"),
                        session_budget_state.get("max_tool_calls"),
                        session_budget_state.get("max_wall_clock_seconds"),
                        int(session_budget_state.get("max_retries_per_tool", 0) or 0),
                        int(session_budget_state.get("used_total_tokens", 0) or 0),
                        float(session_budget_state.get("used_cost_usd", 0.0) or 0.0),
                        int(session_budget_state.get("used_tool_calls", 0) or 0),
                        int(session_budget_state.get("elapsed_wall_clock_seconds", 0) or 0),
                        session_budget_state.get("hard_stop_reason"),
                        completed_at,
                    )
                    await conn.execute(
                        "DELETE FROM citations WHERE session_id = $1::uuid",
                        session_id,
                    )
                    if citations:
                        await conn.executemany(
                            """
                            INSERT INTO citations (
                                session_id,
                                citation_id,
                                source_url,
                                source_title,
                                source_type,
                                extracted_evidence,
                                relevance_score,
                                access_timestamp
                            )
                            VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8)
                            """,
                            [
                                (
                                    session_id,
                                    citation.get("citation_id"),
                                    citation.get("source_url"),
                                    citation.get("source_title"),
                                    citation.get("source_type", "web"),
                                    citation.get("extracted_evidence"),
                                    citation.get("relevance_score", 0.0),
                                    completed_at,
                                )
                                for citation in citations
                            ],
                        )
                    if tool_audit_rows:
                        await conn.executemany(
                            """
                            INSERT INTO tool_call_audit (
                                call_id,
                                session_id,
                                node_id,
                                agent_type,
                                tool_name,
                                args_json,
                                args_hash,
                                status,
                                error_category,
                                error_message,
                                retry_count,
                                result_summary,
                                result_hash,
                                tokens_used,
                                cost_usd,
                                decision_id,
                                approved_by,
                                server_fingerprint,
                                safety_json,
                                usage_source,
                                estimated,
                                started_at,
                                completed_at
                            )
                            VALUES (
                                $1, $2::uuid, $3, $4, $5, $6::jsonb, $7, $8, $9, $10,
                                $11, $12, $13, $14, $15, $16, $17, $18, $19::jsonb, $20, $21, $22, $23
                            )
                            ON CONFLICT (call_id) DO UPDATE SET
                                node_id = EXCLUDED.node_id,
                                agent_type = EXCLUDED.agent_type,
                                tool_name = EXCLUDED.tool_name,
                                args_json = EXCLUDED.args_json,
                                args_hash = EXCLUDED.args_hash,
                                status = EXCLUDED.status,
                                error_category = EXCLUDED.error_category,
                                error_message = EXCLUDED.error_message,
                                retry_count = EXCLUDED.retry_count,
                                result_summary = EXCLUDED.result_summary,
                                result_hash = EXCLUDED.result_hash,
                                tokens_used = EXCLUDED.tokens_used,
                                cost_usd = EXCLUDED.cost_usd,
                                decision_id = EXCLUDED.decision_id,
                                approved_by = EXCLUDED.approved_by,
                                server_fingerprint = EXCLUDED.server_fingerprint,
                                safety_json = EXCLUDED.safety_json,
                                usage_source = EXCLUDED.usage_source,
                                estimated = EXCLUDED.estimated,
                                started_at = EXCLUDED.started_at,
                                completed_at = EXCLUDED.completed_at
                            """,
                            tool_audit_rows,
                        )
                final_state["review_status"] = review_status
                persisted = await runtime_persistence.persist_runtime_snapshot(
                    session_id=session_id,
                    state=final_state,
                    current_batch=final_state.get("current_executing_nodes", []),
                    checkpoint_ref="final",
                )
                if persisted is False:
                    return
                await current_control().mirror_runtime(harness)

        # SSE holds its own owner/execution share lock through enqueue. Do not
        # hold a separate update lock while waiting on that publication gate.
        await sse.publish(session_id, "done", {
            "session_id": session_id,"status":final_state.get('status','completed'),
            "timestamp":utc_now_naive().isoformat()})

        logger.info(f"Research workflow completed: {session_id}")

    except Exception as exc:
        control=current_control()
        if control and control.reason in {'execution_canceled','execution_superseded'}:
            logger.info('Research execution stopped: %s',control.reason)
            return
        logger.exception("Research workflow error for %s", session_id)

        try:
            result=await control.persist_failure(exc,control.reason or 'workflow_error')
            if result is None:return
            await control.mirror_runtime(harness)
            event='workflow_error' if result['transitioned'] else 'done'
            await sse.publish(session_id,event,{
                'session_id':session_id,'status':result['status'],
                **({'error':result['failure']['message']} if result['transitioned'] else {}),
                'timestamp':utc_now_naive().isoformat()})
        except (OSError, RuntimeError, asyncpg.PostgresError) as db_error:
            logger.error('Workflow outcome persistence or notice unavailable for %s: %s',session_id,db_error)
