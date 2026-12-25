"""Scoped, merge-only backups with disclosure redaction, metadata allowlisting, and byte quotas (SEC-17 / A2AB-03/05/14)."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.documents import _ingest_source
from app.config import get_settings
from app.db.connection import get_db_pool
from app.disclosure import projection as disclosure_projection
from app.security.auth import Principal, require_principal
from app.security.dlp import redact_payload, redact_text

router = APIRouter(prefix="/api/v1/backup", tags=["backup"], dependencies=[Depends(require_principal)])
principal_dependency = Depends(require_principal)
BACKUP_VERSION = 1
MAX_BACKUP_IMPORT_BYTES = 100 * 1024 * 1024  # 100 MiB aggregate per import request

SERVER_MANAGED_METADATA_KEYS: frozenset[str] = frozenset({
    "content_hash",
    "source_version",
    "owner_scope",
    "chunking_version",
    "document_parse",
    "parse_profile",
    "parse_version_id",
    "parsing_reviews",
    "chunk_plan",
    "chunking_profile",
    "feature_plan",
    "feature_profile",
    "dense_profile",
    "index_policy",
    "retention_policy",
    "revision_intake_key",
    "source_sync",
    "source_cdc",
    "research_record",
    "data_governance",
})


class BackupImportRequest(BaseModel):
    version: int = Field(ge=1, le=1)
    sources: list[dict[str, Any]] = Field(default_factory=list, max_length=500)


@router.get("/export")
async def export_backup(principal: Principal = principal_dependency):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT name, group_name, source_type, file_name, file_ext, original_text,
                      chunk_size, chunk_overlap, metadata
                 FROM document_sources WHERE owner_id = $1::uuid ORDER BY created_at ASC""",
            principal.id,
        )
    safe_sources: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        raw_meta = item.get("metadata")
        meta = json.loads(raw_meta) if isinstance(raw_meta, str) else (dict(raw_meta) if raw_meta else {})
        item["metadata"] = redact_payload(disclosure_projection(meta), redact_pii=True)
        if isinstance(item.get("original_text"), str):
            item["original_text"] = redact_text(item["original_text"], redact_pii=True)
        safe_sources.append(item)
    return {"version": BACKUP_VERSION, "sources": safe_sources}


@router.post("/import")
async def import_backup(payload: BackupImportRequest, principal: Principal = principal_dependency):
    if payload.version != BACKUP_VERSION:
        raise HTTPException(status_code=400, detail="unsupported_backup_version")
    per_source_limit = get_settings().security.upload_max_bytes
    total_bytes = 0
    imported: list[str] = []
    skipped: list[str] = []
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        for source in payload.sources:
            allowed = {
                "name",
                "group_name",
                "source_type",
                "file_name",
                "file_ext",
                "original_text",
                "chunk_size",
                "chunk_overlap",
                "metadata",
            }
            if not isinstance(source, dict) or set(source) - allowed:
                raise HTTPException(status_code=400, detail="invalid_backup_source")
            content = str(source.get("original_text") or "").strip()
            name = str(source.get("name") or "").strip()[:200]
            group_name = str(source.get("group_name") or "").strip()[:100]
            if not content or not name or not group_name:
                raise HTTPException(status_code=400, detail="invalid_backup_source")

            encoded_bytes = content.encode("utf-8")
            if len(encoded_bytes) > per_source_limit:
                raise HTTPException(status_code=413, detail="backup_source_too_large")
            total_bytes += len(encoded_bytes)
            if total_bytes > MAX_BACKUP_IMPORT_BYTES:
                raise HTTPException(status_code=413, detail="backup_import_total_size_exceeded")

            try:
                chunk_size = int(source.get("chunk_size") or 400)
                chunk_overlap = int(source.get("chunk_overlap") if source.get("chunk_overlap") is not None else 80)
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail="invalid_backup_chunk_params") from None
            if not (100 <= chunk_size <= 4000) or not (0 <= chunk_overlap < chunk_size):
                raise HTTPException(status_code=422, detail="invalid_backup_chunk_params")

            raw_meta = source.get("metadata") or {}
            if not isinstance(raw_meta, dict):
                raise HTTPException(status_code=422, detail="invalid_backup_metadata")
            forbidden_keys = SERVER_MANAGED_METADATA_KEYS & set(raw_meta.keys())
            if forbidden_keys:
                raise HTTPException(status_code=422, detail=f"server_managed_intake_metadata:{sorted(forbidden_keys)[0]}")

            digest = hashlib.sha256(encoded_bytes).hexdigest()
            exists = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM document_sources WHERE owner_id = $1::uuid AND metadata->>'content_hash' = $2)",
                principal.id,
                digest,
            )
            if exists:
                skipped.append(name)
                continue
            result = await _ingest_source(
                name=name,
                group_name=group_name,
                source_type="import",
                content=content,
                metadata=dict(raw_meta),
                file_name=source.get("file_name"),
                file_ext=source.get("file_ext"),
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                owner_id=principal.id,
                content_hash=digest,
                connection=conn,
            )
            imported.append(result["source_id"])
    return {"version": BACKUP_VERSION, "imported_source_ids": imported, "skipped": skipped}
