"""Owner-bound immutable preference revisions on the existing PostgreSQL DB."""
from __future__ import annotations

import json
from collections import Counter
from typing import Literal, get_args
from uuid import UUID, uuid4

from pydantic import Field

from app.research_matching import WeightConfigurationRequest, preview_weights
from app.research_scope import Label, ScopeRecord

PRESET_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS organization_weight_presets (
    preset_id UUID NOT NULL,
    owner_id UUID NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    name TEXT NOT NULL,
    configuration JSONB NOT NULL,
    effective_configuration JSONB NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (preset_id, version)
);
CREATE INDEX IF NOT EXISTS idx_organization_presets_owner
    ON organization_weight_presets(owner_id, preset_id, version DESC);
CREATE TABLE IF NOT EXISTS user_research_preferences (
    owner_id UUID PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    preferences JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS research_episodic_memory (
    episode_id TEXT NOT NULL,
    owner_id UUID NOT NULL,
    source_task_id TEXT NOT NULL,
    query_text TEXT NOT NULL,
    observation TEXT NOT NULL,
    lesson TEXT NOT NULL,
    next_action TEXT NOT NULL,
    applicable_conditions JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, episode_id)
);
CREATE INDEX IF NOT EXISTS idx_episodic_memory_owner_created
    ON research_episodic_memory(owner_id, created_at DESC);
"""


class PresetReference(ScopeRecord):
    preset_id: UUID
    version: int | None = Field(default=None, ge=1)


class PresetInput(ScopeRecord):
    name: Label
    configuration: WeightConfigurationRequest


class PresetUpdate(PresetInput):
    expected_version: int = Field(ge=1)


def preset_record(row) -> dict | None:
    if row is None:
        return None
    return {'preset_id': str(row['preset_id']), 'version': row['version'], 'name': row['name'],
            'configuration': json.loads(row['configuration']) if isinstance(row['configuration'], str) else row['configuration'],
            'effective_configuration': json.loads(row['effective_configuration']) if isinstance(row['effective_configuration'], str) else row['effective_configuration'],
            'created_at': row['created_at'].isoformat()}


async def load_preset(connection, owner_id: str, identifier: str, version: int | None = None):
    return preset_record(await connection.fetchrow(
        """SELECT * FROM organization_weight_presets
           WHERE preset_id=$1::uuid AND owner_id=$2::uuid AND ($3::integer IS NULL OR version=$3)
           ORDER BY version DESC LIMIT 1""", identifier, owner_id, version))


async def insert_preset(connection, owner_id: str, request: PresetInput, *, identifier: str | None = None, version: int = 1):
    effective = preview_weights(request.configuration)
    row = await connection.fetchrow(
        """INSERT INTO organization_weight_presets
           (preset_id,owner_id,version,name,configuration,effective_configuration)
           VALUES ($1::uuid,$2::uuid,$3,$4,$5::jsonb,$6::jsonb) RETURNING *""",
        identifier or str(uuid4()), owner_id, version, request.name,
        request.configuration.model_dump_json(), effective.model_dump_json())
    return preset_record(row)


ReportFormat = Literal['markdown', 'html', 'pdf', 'pptx', 'tex', 'tex_pdf']


class UserResearchPreference(ScopeRecord):
    preferred_channels: list[str] = Field(default_factory=list, max_length=8)
    preferred_depth: str | None = Field(default=None, pattern=r'^(short|medium|long)$')
    preferred_template: str | None = Field(default=None, max_length=120)
    preferred_drawing_mode: str | None = Field(default=None, pattern=r'^(builtin|auto_skill|manual_skill)$')
    preferred_language: str | None = Field(default=None, pattern=r'^(zh|en)$')
    preferred_report_format: ReportFormat | None = None
    learn_from_exports: bool = False
    require_full_text_priority: bool = True


class PreferenceUpdate(UserResearchPreference):
    expected_version: int | None = Field(default=None, ge=0)


class ExportFeedback(ScopeRecord):
    action: Literal['download']
    session_id: UUID
    format: ReportFormat


class SuggestionDecision(ScopeRecord):
    action: Literal['accept', 'dismiss']
    format: ReportFormat
    expected_version: int = Field(ge=1)


def _preference_record(row, owner_id):
    if not row:
        return {'owner_id': str(owner_id), 'version': 0, 'preferences': {}, 'suggestion': None}, []
    stored = row['preferences']
    prefs = json.loads(stored) if isinstance(stored, str) else dict(stored)
    # This private field is server-managed and never part of the editable API.
    raw = prefs.pop('_recent_exports', [])
    history = []
    if prefs.get('learn_from_exports') is True and isinstance(raw,list):
        seen = set()
        for pair in raw[-12:]:
            if not isinstance(pair,list) or len(pair)!=2 or pair[1] not in get_args(ReportFormat):
                continue
            try:
                key = str(UUID(str(pair[0])))
            except ValueError:
                continue
            if key not in seen:
                history.append([key,pair[1]])
                seen.add(key)
    suggestion = None
    if len(history) >= 3:
        fmt, count = Counter(v for _, v in history).most_common(1)[0]
        if count >= 3 and count * 2 > len(history) and fmt != prefs.get('preferred_report_format'):
            suggestion = {'format': fmt, 'count': count}
    return {'owner_id': str(owner_id), 'version': int(row['version']), 'preferences': prefs,
            'updated_at': row['updated_at'].isoformat(), 'suggestion': suggestion}, history


async def _load_preferences(connection, owner_id):
    row = await connection.fetchrow(
        "SELECT version, preferences, updated_at FROM user_research_preferences WHERE owner_id=$1::uuid",
        str(owner_id))
    return _preference_record(row, owner_id)


async def load_user_preference(connection, owner_id: str) -> dict:
    current, _ = await _load_preferences(connection, owner_id)
    return current


async def _store_preferences(connection, owner_id, preferences, history):
    stored = {**preferences, **({'_recent_exports': history} if history else {})}
    row = await connection.fetchrow(
        """INSERT INTO user_research_preferences (owner_id, version, preferences)
           VALUES ($1::uuid, 1, $2::jsonb)
           ON CONFLICT (owner_id) DO UPDATE
           SET version = user_research_preferences.version + 1,
               preferences = EXCLUDED.preferences,
               updated_at = NOW()
           RETURNING owner_id, version, preferences, updated_at""",
        str(owner_id), json.dumps(stored),
    )
    return _preference_record(row, owner_id)[0]


async def change_preference(connection, owner_id: str,
                            event: PreferenceUpdate | ExportFeedback | SuggestionDecision) -> dict:
    """Serialize the first preference and all feedback on the same identity row."""
    async with connection.transaction():
        principal = await connection.fetchval(
            'SELECT id FROM auth_principals WHERE id=$1::uuid FOR NO KEY UPDATE', owner_id)
        if principal is None:
            raise LookupError('principal_unavailable')
        current, history = await _load_preferences(connection, owner_id)
        prefs = current['preferences']
        if isinstance(event, ExportFeedback):
            if not prefs.get('learn_from_exports'):
                return current
            eligible = await connection.fetchval(
                """SELECT id FROM research_sessions WHERE id=$1 AND owner_id=$2 AND status='completed'
                   AND NULLIF(BTRIM(final_report),'') IS NOT NULL FOR SHARE""", event.session_id, owner_id)
            if not eligible:
                raise LookupError('completed_report_unavailable')
            # A family of exports from one report contributes at most one choice.
            key = str(event.session_id)
            if any(task == key for task, _ in history):
                return current
            history = [*history[-11:], [key, event.format]]
        else:
            if event.expected_version is not None and event.expected_version != current['version']:
                raise ValueError('preference_version_changed')
            if isinstance(event, SuggestionDecision):
                if (current['suggestion'] or {}).get('format') != event.format:
                    raise ValueError('preference_suggestion_changed')
                if event.action == 'accept':
                    prefs['preferred_report_format'] = event.format
                history = []
            else:
                values = event.model_dump(mode='json', exclude={'expected_version'}, exclude_defaults=True)
                if not event.learn_from_exports or values.get('preferred_report_format') != prefs.get('preferred_report_format'):
                    history = []
                prefs = values
        return await _store_preferences(connection, owner_id, prefs, history)


async def record_episodic_memory(connection, owner_id: str, task_id: str, query_text: str, episodes: list[dict], *, conditions: dict | None = None) -> int:
    """Persist owner-scoped Reflexion episodes for cross-task advisory recall."""
    saved = 0
    cond_json = json.dumps(conditions or {}, ensure_ascii=False)
    for ep in (episodes or [])[:16]:
        ep_id = str(ep.get('episode_id') or '').strip()
        if not ep_id:
            continue
        provenance = dict(ep.get("provenance") or {})
        provenance.update(source_session_id=str(task_id), owner_id=str(owner_id), verified_by_owner=False)
        # Model output may never self-promote. Only a separate owner review can change these columns.
        inserted = await connection.execute(
            """INSERT INTO research_episodic_memory
               (episode_id, owner_id, source_task_id, query_text, observation, lesson, next_action, applicable_conditions,
                trust_tier, provenance, validation_status)
               VALUES ($1, $2::uuid, $3, $4, $5, $6, $7, $8::jsonb, 'quarantined', $9::jsonb, 'pending')
               ON CONFLICT (owner_id, episode_id) DO NOTHING""",
            ep_id, str(owner_id), str(task_id), str(query_text or '')[:2000],
            str(ep.get('observation') or '')[:600], str(ep.get('lesson') or '')[:800],
            str(ep.get('next_action') or '')[:600], cond_json, json.dumps(provenance, ensure_ascii=False),
        )
        saved += int(inserted == "INSERT 0 1")
    return saved


async def retrieve_episodic_memory(connection, owner_id: str, query: str, *, limit: int = 5) -> list[dict]:
    """Retrieve relevant prior Reflexion lessons strictly within the same owner."""
    rows = await connection.fetch(
        """SELECT episode_id, source_task_id, query_text, observation, lesson, next_action, applicable_conditions, created_at,
                  trust_tier, provenance, validation_status
           FROM research_episodic_memory
           WHERE owner_id=$1::uuid
             AND trust_tier='approved' AND validation_status='approved'
             AND provenance->'verified_by_owner'='true'::jsonb
             AND provenance->>'owner_id'=owner_id::text
             AND provenance->>'source_session_id'=source_task_id::text
           ORDER BY created_at DESC LIMIT 64""",
        str(owner_id),
    )
    if not rows:
        return []
    docs = [(str(r['episode_id']), f"{r['query_text']} {r['observation']} {r['lesson']} {r['next_action']}") for r in rows]
    by_id = {str(r['episode_id']): r for r in rows}
    from app.rag.retriever import bm25s_rank

    ranked = bm25s_rank(query, docs, top_k=max(1, min(limit, 12)))
    selected_ids = [doc_id for doc_id, _ in ranked] if ranked else [str(r['episode_id']) for r in rows[:limit]]
    results = []
    for eid in selected_ids[:limit]:
        r = by_id[eid]
        cond = json.loads(r['applicable_conditions']) if isinstance(r['applicable_conditions'], str) else (r['applicable_conditions'] or {})
        results.append({
            'episode_id': str(r['episode_id']),
            'source_task_id': str(r['source_task_id']),
            'observation': r['observation'],
            'lesson': r['lesson'],
            'next_action': r['next_action'],
            'applicable_conditions': cond,
            'trust_tier': r['trust_tier'], 'validation_status': r['validation_status'],
            'provenance': json.loads(r['provenance']) if isinstance(r['provenance'], str) else r['provenance'],
            'semantics': 'provisional_experience_not_source_facts_or_permission',
        })
    return results
