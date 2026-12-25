"""
Internal document retrieval tool, enabled explicitly for supplementary evidence.

Published lexical postings/BM25, FTS fallback and optional compatible exact dense
retrieval, with rank fusion and reranking.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import asyncpg

from typing_extensions import Self

from app.config import get_settings
from app.db.connection import get_text_search_config
from app.db.text_search import regconfig_sql_literal
from app.graph.state import Citation, PlanStep, RAGResult
from app.security.capabilities import CapabilityUnavailable, capability_registry
from app.source_lifecycle import access_clause,current_access

logger = logging.getLogger(__name__)


class RAGAgent:
    """
    Performs lexical retrieval and optional dense retrieval with model identity.

    Pipeline:
    1. Always permit owned lexical retrieval without model initialization
    2. Optionally encode and search compatible dense vectors via pgvector
    3. Published postings BM25 plus separate PostgreSQL full-text/literal fallback
    4. RRF fusion
    5. BGE Reranker for final ranking

    Lifecycle:
    - Use close() or async context manager to properly release resources
    - The agent lazily initializes the DB pool and models on first use
    """

    def __init__(self):
        settings = get_settings()
        self.rag_cfg = settings.rag
        self._db_pool = None
        self._owns_db_pool = False
        self._embedder = None
        self._reranker = None
        self.last_channel_status=[]
        self.last_source_gaps=[]

    async def _get_db_pool(self):
        """Reuse the shared application DB pool when initialized; fall back safely."""
        if self._db_pool is not None:
            return self._db_pool
        from app.db import connection as db_conn
        shared = getattr(db_conn, "_db_pool", None)
        if shared is not None:
            self._db_pool = shared
            self._owns_db_pool = False
            return self._db_pool
        try:
            self._db_pool = await db_conn.init_db(initialize_schema=False)
            self._owns_db_pool = False
            return self._db_pool
        except Exception:
            import asyncpg
            db_settings = get_settings().database
            self._db_pool = await asyncpg.create_pool(
                db_settings.url,
                min_size=1,
                max_size=6,
            )
            self._owns_db_pool = True
            return self._db_pool

    async def _get_embedder(self):
        """Return process-wide singleton Embedder to avoid repeated model loads."""
        if self._embedder is None:
            from app.rag.embedder import get_shared_embedder
            self._embedder = get_shared_embedder()
        return self._embedder

    async def _get_reranker(self):
        """Return process-wide singleton Reranker to avoid repeated model loads."""
        if self._reranker is None:
            from app.rag.reranker import get_shared_reranker
            self._reranker = get_shared_reranker()
        return self._reranker

    async def close(self) -> None:
        """
        Close only a private DB pool owned by this agent; never close the shared pool.
        """
        if self._db_pool is not None:
            if self._owns_db_pool:
                await self._db_pool.close()
                logger.info("RAG Agent: private database pool closed")
            self._db_pool = None
            self._owns_db_pool = False

    async def __aenter__(self) -> Self:
        """Async context manager entry."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Async context manager exit - ensures cleanup."""
        await self.close()

    async def execute_async(self,plan_steps,user_query,group=None,owner_id=None,
                            context_mode='source_preference',session_id=None,filters=None,timeout_seconds=None,mode='hybrid',fusion=None,query_type=None,channels=None,channel_settings=None,
                            source_ids=None,corpus_membership=None):
        self.last_source_gaps=[]
        selected=tuple(channels or ())
        if any(item not in {'stem','sparse','paired','late','image','beam'} for item in selected) or len(set(selected))!=len(selected):raise ValueError('unsupported_internal_retrieval_channels')
        deadline=time.monotonic()+timeout_seconds if timeout_seconds is not None else None
        try:
            async with asyncio.timeout(timeout_seconds):
                if source_ids:
                    if (filters or {}).get('any_of'):raise ValueError('source_reads_cannot_bypass_chunk_filters')
                    return await self._read_sources(source_ids,corpus_membership,owner_id=owner_id,session_id=session_id,group=group)
                if corpus_membership:raise ValueError('declared_rag_corpus_requires_source_selector')
                return await self._execute_async(plan_steps,user_query,group=group,owner_id=owner_id,
                    context_mode=context_mode,session_id=session_id,filters=filters,mode=mode,fusion=fusion,query_type=query_type,channels=selected,channel_settings=channel_settings or {},deadline=deadline)
        except TimeoutError as error:
            self.last_channel_status.append({'status':'timeout','reason':'retrieval_original_deadline_exhausted'})
            raise RuntimeError('retrieval_original_deadline_exhausted') from error

    async def _read_sources(self,source_ids,manifest,*,owner_id,session_id,group):
        from app.rag_corpus import read_frozen_sources
        started=time.monotonic();pool=await self._get_db_pool()
        async with pool.acquire() as conn:
            rows,gaps=await read_frozen_sources(conn,source_ids,manifest,
                owner_id=owner_id,task_id=session_id,group=group)
        self.last_source_gaps=gaps
        self.last_channel_status=[{'channel':'explicit_source_read','status':'completed_with_gaps' if gaps else 'completed',
            'source_ids':list(source_ids),'source_gaps':gaps,'result_count':len(rows),
            'resource_usage':[{'kind':'owned_source_read','execution':'existing_postgresql',
                'source_count':len(rows),'content_characters':sum(len(row['content']) for row in rows),
                'duration_ms':round((time.monotonic()-started)*1000),'embedding_model_calls':0,
                'reranking_model_calls':0,'network_calls':0,'provider_charge_usd':None,'cost_basis':'local_io_not_priced'}]}]
        return [RAGResult(chunk_id='source:'+row['source_id'],content=row['content'],metadata=row['metadata'],
            score=1,rerank_score=1,citation=Citation(source_url=row['metadata']['url'],source_title=row['metadata']['title'],
                source_type='knowledge_base',extracted_evidence=row['content'][:300],
                locator={'source_id':row['source_id'],'parse_version_id':row['metadata']['parse_version_id'],
                    'start':0,'end':len(row['content']),'kind':'retained_source_text'})) for row in rows]

    async def _execute_async(
        self,
        plan_steps: list[PlanStep],
        user_query: str,
        group: str | None = None,
        owner_id: str | None = None,
        context_mode: str = 'source_preference',
        session_id: str | None = None,
        filters:dict|None=None,
        mode:str='hybrid',
        fusion:dict|None=None,
        query_type:str|None=None,
        channels:tuple[str,...]=(),
        channel_settings:dict|None=None,
        deadline:float|None=None,
    ) -> list[RAGResult]:
        """
        Execute RAG retrieval for the given plan steps.
        """
        if not owner_id:
            logger.warning("RAG retrieval rejected because owner scope is missing")
            return []
        if context_mode not in {'source_preference','matched','parent'}:raise ValueError('invalid_retrieval_context_mode')
        from app.retrieval_filters import filter_plan,compile_filter,filter_selectivity,current_filtered_ids,current_document_clause
        filtering=filter_plan(filters)
        business,filter_parameters=compile_filter(filters)
        from app.retrieval_candidates import literal_query
        from app.candidate_fusion import FusionPolicy,fuse_candidates
        fusion_policy=FusionPolicy.model_validate(fusion or {}).model_dump(mode='json')
        for step in plan_steps:literal_query(step.target_query,mode)

        logger.info(f"RAG Agent: processing {len(plan_steps)} steps")

        self.last_channel_status=[]
        try:
            pool = await capability_registry.run("rag_database", self._get_db_pool)
        except CapabilityUnavailable as exc:
            logger.warning("RAG unavailable: %s", exc)
            self.last_channel_status=[{'status':'failed','reason':'retrieval_database_unavailable'}]
            raise RuntimeError('retrieval_database_unavailable') from exc
        results: list[RAGResult] = []

        for step in plan_steps:
            try:
                from app.retrieval_features import dense_configuration,validate_vectors,lexical_view,vector_parameter
                from app.db.retrieval_indexes import scoped_bm25
                from app.retrieval_candidates import literal_query,channel_contracts,literal_candidates,structure_candidates
                query_embedding=None;query_profile=None
                channel_status={'query':step.target_query,'lexical':'requested','dense':'disabled','reranker':'disabled'}
                candidate_limit=fusion_policy['per_route_top_k']
                contracts=channel_contracts(step.target_query,mode=mode,dense_enabled=self.rag_cfg.enable_dense_retrieval,
                    limit=candidate_limit,filter_id=filtering['filter_id'],selected=channels)
                channel_status['channels']=contracts
                async def collect(name,operation):
                    contract=contracts[name]
                    if contract['status']!='requested':return []
                    started=time.monotonic()
                    try:
                        rows=await operation()
                    except (asyncpg.PostgresError,OSError,RuntimeError,ValueError,TypeError,ImportError) as error:
                        contract.update(status='failed',reason=type(error).__name__,result_count=0)
                        return []
                    else:
                        contract.update(status='completed' if rows else 'empty',result_count=len(rows))
                        return rows
                    finally:contract['duration_ms']=int((time.monotonic()-started)*1000)
                if contracts['dense']['status']=='requested':
                    encoded_at=time.monotonic()
                    embedding_status='failed'
                    try:
                        dense_configuration(self.rag_cfg)
                        embedder=await self._get_embedder()
                        query_embedding=await capability_registry.run('embedding',lambda:embedder.embed(step.target_query))
                        validate_vectors([query_embedding],1,self.rag_cfg.embed_dimension)
                        query_profile=embedder.last_profile
                        channel_status['dense']='encoded_compatible_profiles_only'
                        embedding_status='completed'
                    except (CapabilityUnavailable,OSError,RuntimeError,ValueError,TypeError,ModuleNotFoundError):
                        query_embedding=None;channel_status['dense']='unavailable_lexical_path_retained'
                        contracts['dense'].update(status='failed',reason='encoding_unavailable')
                        logger.warning('Dense retrieval unavailable; retaining independent lexical path')
                    finally:
                        channel_status.setdefault('resource_usage',[]).append({'kind':'query_embedding',
                            'execution':'local_model','status':embedding_status,
                            'attempt_scope':'configuration_and_dispatch_including_cooldown_not_proof_inference_started',
                            'duration_ms':round((time.monotonic()-encoded_at)*1000),
                            'input_characters':len(step.target_query),'input_documents':1,
                            'encoding_profile_id':(query_profile or {}).get('encoding_profile_id'),
                            'provider_charge_usd':None,'cost_basis':'local_compute_not_priced_no_provider_invoice'})
                sparse_query=None
                if contracts['learned_sparse']['status']=='requested':
                    from app.learned_sparse import build_sparse_features
                    from app.retrieval_features import validate_sparse_output
                    from app.db.retrieval_auxiliary import has_sparse_index
                    started=time.monotonic();status='failed'
                    try:
                        current={'model':self.rag_cfg.sparse_model,'revision':self.rag_cfg.sparse_revision,
                            'max_input_tokens':self.rag_cfg.sparse_max_input_tokens,'top_k':self.rag_cfg.sparse_top_k}
                        if (channel_settings or {}).get('sparse')!=current:raise ValueError('sparse_configuration_changed')
                        if not self.rag_cfg.sparse_model or not self.rag_cfg.sparse_revision:raise ValueError('sparse_configuration_missing')
                        async with pool.acquire() as conn:
                            indexed=await has_sparse_index(conn,owner_id,group,session_id,filters,self.rag_cfg.sparse_model,self.rag_cfg.sparse_revision)
                        if not indexed:
                            contracts['learned_sparse'].update(status='skipped',reason='no_matching_authorized_sparse_index',result_count=0)
                            status='skipped'
                        else:
                            available=max(0.0,deadline-time.monotonic()) if deadline is not None else 112.5
                            remaining=min(45.0,available*.4)
                            if remaining<1:raise ValueError('sparse_deadline_unavailable')
                            sparse_query=await asyncio.to_thread(build_sparse_features,[step.target_query],timeout=remaining)
                            validate_sparse_output(sparse_query,1);status='completed'
                    except (asyncpg.PostgresError,RuntimeError,ValueError,TypeError,OSError,ModuleNotFoundError) as error:
                        category=getattr(error,'category',None)
                        reason='model_configuration_changed' if str(error)=='sparse_configuration_changed' else category or 'local_model_or_configuration_unavailable'
                        contracts['learned_sparse'].update(status='failed',reason=reason,result_count=0)
                    finally:
                        channel_status.setdefault('resource_usage',[]).append({'kind':'learned_sparse_query','execution':'local_model',
                            'status':status,'duration_ms':round((time.monotonic()-started)*1000),
                            'provider_charge_usd':None,'cost_basis':'local_compute_not_priced'})
                paired_query=None
                pair_routes=[name for name in ('paired_dense','late_interaction') if contracts[name]['status']=='requested']
                if pair_routes:
                    from app.multivector import paired_configuration,encode_paired_texts
                    from app.db.retrieval_auxiliary import has_paired_index
                    started=time.monotonic();status='failed'
                    try:
                        pair=paired_configuration()
                        if (channel_settings or {}).get('paired')!=pair:raise ValueError('paired_configuration_changed')
                        async with pool.acquire() as conn:
                            indexed=await has_paired_index(conn,owner_id,group,session_id,filters,pair['pair_id'])
                        if not indexed:
                            for name in pair_routes:contracts[name].update(status='skipped',reason='no_matching_authorized_paired_index',result_count=0)
                            status='skipped'
                        else:
                            available=max(0.0,deadline-time.monotonic()) if deadline is not None else 112.5
                            remaining=min(45.0,available*.4)
                            if remaining<1:raise ValueError('multivector_deadline_unavailable')
                            paired_query=await asyncio.to_thread(encode_paired_texts,[step.target_query],role='query',timeout=remaining)
                            status='completed'
                    except (asyncpg.PostgresError,RuntimeError,ValueError,TypeError,OSError,ImportError) as error:
                        category=getattr(error,'category',None)
                        reason='model_configuration_changed' if str(error)=='paired_configuration_changed' else category or 'local_model_or_configuration_unavailable'
                        for name in pair_routes:contracts[name].update(status='failed',reason=reason,result_count=0)
                    finally:
                        channel_status.setdefault('resource_usage',[]).append({'kind':'paired_query','execution':'local_model',
                            'status':status,'duration_ms':round((time.monotonic()-started)*1000),
                            'provider_charge_usd':None,'cost_basis':'local_compute_not_priced'})
                image_query=None
                if contracts['multimodal']['status']=='requested':
                    from app.multimodal import configuration,encode_text_query
                    from app.db.retrieval_image import has_image_index
                    started=time.monotonic();status='failed'
                    try:
                        config=configuration()
                        if (channel_settings or {}).get('image')!=config:raise ValueError('image_configuration_changed')
                        async with pool.acquire() as conn:
                            indexed=await has_image_index(conn,owner_id,group,session_id,filters,config)
                        if not indexed:
                            contracts['multimodal'].update(status='skipped',reason='no_anchored_image_index',result_count=0);status='skipped'
                        else:
                            available=max(0.0,deadline-time.monotonic()) if deadline is not None else 112.5
                            remaining=min(45.0,available*.4)
                            if remaining<1:raise ValueError('image_deadline_unavailable')
                            image_query=await asyncio.to_thread(encode_text_query,step.target_query,timeout=remaining);status='completed'
                    except (asyncpg.PostgresError,RuntimeError,ValueError,TypeError,OSError,ImportError) as error:
                        category=getattr(error,'category',None)
                        reason='model_configuration_changed' if str(error)=='image_configuration_changed' else category or 'local_model_or_configuration_unavailable'
                        contracts['multimodal'].update(status='failed',reason=reason,result_count=0)
                    finally:
                        channel_status.setdefault('resource_usage',[]).append({'kind':'image_text_query','execution':'local_model',
                            'status':status,'duration_ms':round((time.monotonic()-started)*1000),
                            'provider_charge_usd':None,'cost_basis':'local_compute_not_priced'})
                lexical_query=lexical_view(step.target_query)
                query_terms=list(lexical_query['terms'])[:128]
                channel_status['query_terms_used']=len(query_terms)
                channel_status['query_terms_limited']=lexical_query['truncated'] or len(lexical_query['terms'])>128
                scope_sql=access_clause()

                # Fetch from DB using bounded parallel channel tasks while preserving exact SQL tenant filters.
                fts_config = await get_text_search_config()
                fts_config_sql = regconfig_sql_literal(fts_config)
                channel_status['filter_plan']=filtering
                literal=literal_query(step.target_query,mode)
                ch_sem = asyncio.Semaphore(4)

                async def _run_selectivity():
                    async with ch_sem:
                        async with pool.acquire() as c:
                            return await filter_selectivity(c,owner_id,group,session_id,filters)

                async def _run_literal_and_structure():
                    async with ch_sem:
                        async with pool.acquire() as c:
                            l_rows = await collect('literal',lambda:literal_candidates(c,literal,owner_id,group,session_id,candidate_limit,filters))
                            s_rows = await collect('structure',lambda:structure_candidates(c,l_rows,owner_id,group,session_id,candidate_limit,filters))
                            return l_rows, s_rows

                async def _run_vector():
                    if query_embedding is None or not query_profile:
                        return []
                    async with ch_sem:
                        async with pool.acquire() as c:
                            try:
                                v_rows = await c.fetch(f"""WITH scoped AS MATERIALIZED (
                        SELECT d.id,d.embedding,
                            COALESCE((SELECT revision FROM document_source_lifecycle WHERE source_id=d.source_id AND owner_id=d.owner_id),0) AS source_access_revision,
                            h.generation_id AS index_generation_id
                        FROM documents d LEFT JOIN document_sources s ON s.id=d.source_id
                        LEFT JOIN source_index_heads h ON h.source_id=d.source_id AND h.owner_id=d.owner_id
                        WHERE (
                            $2::text IS NULL
                            OR s.group_name=$2::text
                            OR (d.source_id IS NULL AND (d.metadata->>'group'=$2::text OR d.metadata->>'source_group'=$2::text OR d.metadata->>'knowledge_group'=$2::text))
                        )
                        AND d.owner_id=$3::uuid
                        AND (d.source_id IS NULL OR (s.owner_id=$3::uuid AND s.status='active'))
                        AND ((d.source_id IS NULL AND $2::text IS NOT NULL) OR (d.source_id IS NOT NULL AND {scope_sql}))
                        AND {business}
                        AND {current_document_clause()}
                        AND d.embedding IS NOT NULL
                        AND d.metadata->'dense_profile'->>'encoding_profile_id'=$4::text
                        ), nearest AS MATERIALIZED (
                            SELECT id,index_generation_id,source_access_revision,1-(embedding <=> $1::text::vector) AS similarity FROM scoped
                            ORDER BY embedding <=> $1::text::vector,id LIMIT $5
                        ) SELECT d.id,d.content,d.metadata,d.source_id AS document_source_id,nearest.index_generation_id,nearest.source_access_revision,nearest.similarity
                            FROM nearest JOIN documents d ON d.id=nearest.id AND d.owner_id=$3::uuid
                            ORDER BY nearest.similarity DESC,d.id
                    """, vector_parameter(query_embedding), group, owner_id,query_profile.get('encoding_profile_id'),candidate_limit,session_id,*filter_parameters)
                                channel_status['dense']='completed_authorized_materialized_exact_scope'
                                contracts['dense'].update(status='completed' if v_rows else 'empty',result_count=len(v_rows))
                                return v_rows
                            except (asyncpg.PostgresError,ValueError,TypeError) as error:
                                channel_status['dense']='database_vector_unavailable_lexical_path_retained'
                                contracts['dense'].update(status='failed',reason=type(error).__name__,result_count=0)
                                logger.warning('Dense vector query failed; retaining lexical path: %s',type(error).__name__)
                                return []

                async def _run_fts():
                    async with ch_sem:
                        async with pool.acquire() as c:
                            return await collect('fts',lambda:c.fetch(
                                f"""
                        SELECT d.id, d.content, d.metadata,d.source_id AS document_source_id,h.generation_id AS index_generation_id,
                               COALESCE((SELECT revision FROM document_source_lifecycle WHERE source_id=d.source_id AND owner_id=d.owner_id),0) AS source_access_revision,
                               ts_rank(
                                   to_tsvector({fts_config_sql}, d.content),
                                   plainto_tsquery({fts_config_sql}, $1)
                               ) AS fts_score
                        FROM documents d LEFT JOIN document_sources s ON s.id=d.source_id
                        LEFT JOIN source_index_heads h ON h.source_id=d.source_id AND h.owner_id=d.owner_id
                        WHERE (to_tsvector({fts_config_sql}, d.content) @@ plainto_tsquery({fts_config_sql}, $1)
                            OR d.metadata->'feature_view'->'lexical'->'terms' ?| $4::text[])
                        AND (
                            $2::text IS NULL
                            OR s.group_name=$2::text
                            OR (d.source_id IS NULL AND (d.metadata->>'group'=$2::text OR d.metadata->>'source_group'=$2::text OR d.metadata->>'knowledge_group'=$2::text))
                        )
                        AND d.owner_id=$3::uuid
                        AND (d.source_id IS NULL OR (s.owner_id=$3::uuid AND s.status='active'))
                        AND ((d.source_id IS NULL AND $2::text IS NOT NULL) OR (d.source_id IS NOT NULL AND {scope_sql}))
                        AND {business}
                        AND {current_document_clause()}
                        ORDER BY fts_score DESC,d.id LIMIT $5
                        """,
                                step.target_query,
                                group,
                                owner_id,
                                query_terms,
                                candidate_limit,
                                session_id,
                                *filter_parameters,
                            ))

                async def _run_bm25():
                    async with ch_sem:
                        async with pool.acquire() as c:
                            return await collect('bm25',lambda:scoped_bm25(c,owner_id,group,query_terms,candidate_limit,session_id,filters))

                async def _run_stem():
                    if contracts['stem']['status']!='requested':
                        return []
                    from app.db.retrieval_auxiliary import stem_candidates
                    from app.db.retrieval_stemming import english_stem_features
                    async with ch_sem:
                        async with pool.acquire() as c:
                            async def collect_stems():
                                encoded=await english_stem_features(c,[step.target_query])
                                return await stem_candidates(c,owner_id,group,session_id,candidate_limit,filters,encoded)
                            return await collect('stem',collect_stems)

                async def _run_sparse():
                    if sparse_query is None:
                        return []
                    from app.db.retrieval_auxiliary import sparse_candidates
                    async with ch_sem:
                        async with pool.acquire() as c:
                            return await collect('learned_sparse',lambda:sparse_candidates(c,owner_id,group,session_id,candidate_limit,filters,sparse_query))

                async def _run_paired():
                    if paired_query is None:
                        return [], []
                    from app.db.retrieval_auxiliary import paired_candidates,late_candidates
                    p_rows, l_rows = [], []
                    started=time.monotonic()
                    async with ch_sem:
                        async with pool.acquire() as c:
                            try:
                                paired_seeds,pair_coverage=await paired_candidates(c,owner_id,group,session_id,candidate_limit,filters,paired_query,deadline)
                                if contracts['paired_dense']['status']=='requested':
                                    p_rows=paired_seeds;contracts['paired_dense'].update(status='completed' if p_rows else 'empty',
                                        result_count=len(p_rows),coverage=pair_coverage,duration_ms=int((time.monotonic()-started)*1000))
                                if contracts['late_interaction']['status']=='requested':
                                    late_started=time.monotonic()
                                    try:
                                        l_rows,coverage=await late_candidates(c,owner_id,group,session_id,filters,paired_query,paired_seeds,candidate_limit,deadline)
                                        contracts['late_interaction'].update(status='completed' if l_rows else 'empty',result_count=len(l_rows),
                                            coverage=coverage,seed_coverage=pair_coverage,duration_ms=int((time.monotonic()-late_started)*1000))
                                    except (asyncpg.PostgresError,OSError,RuntimeError,ValueError,TypeError,ImportError) as error:
                                        contracts['late_interaction'].update(status='failed',reason=type(error).__name__,result_count=0,
                                            duration_ms=int((time.monotonic()-late_started)*1000))
                            except (asyncpg.PostgresError,OSError,RuntimeError,ValueError,TypeError,ImportError) as error:
                                for name in pair_routes:
                                    if contracts[name]['status']=='requested':contracts[name].update(status='failed',reason=type(error).__name__,result_count=0,
                                        duration_ms=int((time.monotonic()-started)*1000))
                    return p_rows, l_rows

                async def _run_image():
                    if image_query is None:
                        return []
                    from app.db.retrieval_image import image_chunk_candidates,reference_image
                    i_rows=[]
                    started=time.monotonic()
                    async with ch_sem:
                        async with pool.acquire() as c:
                            try:
                                found,coverage=await image_chunk_candidates(c,owner_id,group,session_id,candidate_limit,filters,image_query,deadline)
                                for row in found:
                                    current=await reference_image(c,owner_id,group,session_id,row['image_operation_id'])
                                    if current and current['revision']==row['source_access_revision'] and current['generation_id']==row['index_generation_id']:
                                        i_rows.append(row)
                                contracts['multimodal'].update(status='completed' if i_rows else 'empty',result_count=len(i_rows),
                                    coverage=coverage,duration_ms=int((time.monotonic()-started)*1000))
                            except (asyncpg.PostgresError,OSError,RuntimeError,ValueError,TypeError,ImportError) as error:
                                contracts['multimodal'].update(status='failed',reason=type(error).__name__,result_count=0,
                                    duration_ms=int((time.monotonic()-started)*1000));i_rows=[]
                    return i_rows

                (
                    selectivity_info,
                    (literal_rows, structure_rows),
                    vector_rows,
                    fts_rows,
                    bm25_rows,
                    stem_rows,
                    sparse_rows,
                    (paired_rows, late_rows),
                    image_rows,
                ) = await asyncio.gather(
                    _run_selectivity(),
                    _run_literal_and_structure(),
                    _run_vector(),
                    _run_fts(),
                    _run_bm25(),
                    _run_stem(),
                    _run_sparse(),
                    _run_paired(),
                    _run_image(),
                )
                channel_status['filter_selectivity']=selectivity_info

                if not bm25_rows and (fts_rows or literal_rows):
                    from app.rag.retriever import bm25s_rank
                    pool_rows={str(r['id']):dict(r) for r in [*fts_rows,*literal_rows]}
                    ranked=bm25s_rank(step.target_query,[(k,str(v.get('content') or '')) for k,v in pool_rows.items()],top_k=candidate_limit)
                    if ranked:
                        pool_docs=len(pool_rows)
                        avg_len=(sum(len(str(v.get('content') or '')) for v in pool_rows.values())/pool_docs) if pool_docs else 0.0
                        bm25_rows=[{**pool_rows[doc_id],'bm25_score':score,'bm25_backend':'bm25s',
                            'lexical_scope_documents':pool_docs,'lexical_average_length':round(avg_len,2),
                            'lexical_partial_documents':0} for doc_id,score in ranked]
                        contracts['bm25'].update(status='completed',result_count=len(bm25_rows),backend='bm25s_authorized_scope')

                beam_rows=[]
                if contracts['beam']['status']=='requested':
                    from app.retrieval_beam import retrieve as beam_retrieve,policy as beam_policy,path_current as beam_path_current
                    started=time.monotonic()
                    async with pool.acquire() as conn:
                        try:
                            if (channel_settings or {}).get('beam')!=beam_policy():raise ValueError('beam_policy_changed')
                            seed_routes={'literal':literal_rows,'bm25':bm25_rows,'fts':fts_rows,'dense':vector_rows,
                                'stem':stem_rows,'learned_sparse':sparse_rows,'paired_dense':paired_rows,'late_interaction':late_rows}
                            found,coverage=await beam_retrieve(conn,seed_routes,step.target_query,owner_id,group,session_id,filters,candidate_limit,deadline)
                            for row in found:
                                if await beam_path_current(conn,row['beam_path'],owner_id,group,session_id,filters):beam_rows.append(row)
                            contracts['beam'].update(status='completed' if beam_rows else 'empty',result_count=len(beam_rows),
                                coverage=coverage,duration_ms=int((time.monotonic()-started)*1000))
                        except (asyncpg.PostgresError,OSError,RuntimeError,ValueError,TypeError,ImportError) as error:
                            contracts['beam'].update(status='failed',reason='policy_changed' if str(error)=='beam_policy_changed' else type(error).__name__,
                                result_count=0,duration_ms=int((time.monotonic()-started)*1000));beam_rows=[]
                channel_status['bm25']=contracts['bm25']['status']

                # Build result lists
                vector_results = {
                    str(r["id"]): {"row": r, "score": float(r["similarity"])}
                    for r in vector_rows
                }
                bm25_results = {
                    str(r["id"]): {"row": r, "score": float(r["bm25_score"])}
                    for r in bm25_rows
                }
                fts_results={str(row['id']):{'row':row,'score':float(row['fts_score'])} for row in fts_rows}
                literal_results={str(row['id']):{'row':row,'score':float(row['literal_score'])} for row in literal_rows}
                structure_results={str(row['id']):{'row':row,'score':float(row['structure_score'])} for row in structure_rows}
                stem_results={str(row['id']):{'row':row,'score':float(row['auxiliary_score'])} for row in stem_rows}
                sparse_results={str(row['id']):{'row':row,'score':float(row['auxiliary_score'])} for row in sparse_rows}
                paired_results={str(row['id']):{'row':row,'score':float(row['auxiliary_score'])} for row in paired_rows}
                late_results={str(row['id']):{'row':row,'score':float(row['auxiliary_score'])} for row in late_rows}
                image_results={str(row['id']):{'row':row,'score':float(row['auxiliary_score'])} for row in image_rows}
                beam_results={str(row['id']):{'row':row,'score':float(row['auxiliary_score'])} for row in beam_rows}
                failed=any(item['status']=='failed' for item in contracts.values())
                usable=any(item['status'] in {'completed','empty'} for item in contracts.values())
                channel_status['status']='partial' if failed and usable else 'failed' if failed else 'success'

                # Fuse route memberships without treating score agreement as corroboration.
                route_results={'literal':literal_results,'bm25':bm25_results,'fts':fts_results,'dense':vector_results,'structure':structure_results,
                    'stem':stem_results,'learned_sparse':sparse_results,'paired_dense':paired_results,'late_interaction':late_results,'multimodal':image_results,'beam':beam_results}
                all_rows = {str(r['id']): r for r in vector_rows + fts_rows + bm25_rows + literal_rows + structure_rows + stem_rows + sparse_rows + paired_rows + late_rows + image_rows + beam_rows}
                fusion_channels={name:[{'id':key,'score':item['score'],'score_direction':'higher',
                    'score_meaning':contracts[name]['score_meaning'],'content':item['row']['content'],
                    'source_key':str(item['row']['document_source_id'] or key)} for key,item in channel.items()]
                    for name,channel in route_results.items() if contracts[name]['status']!='skipped'}
                # Metadata-only mode preserves the literal channel's ingestion/ID order.
                actual_fusion={**fusion_policy,**({'method':'borda','diversity':'none','route_minimum':0} if mode=='structured' else {})}
                fused,summary=fuse_candidates(fusion_channels,actual_fusion,query=step.target_query,query_type=query_type,route_status=contracts)
                channel_status['fusion']=summary
                channel_status['fusion']['structured_mode_order_override']=mode=='structured'
                top_ids=[row['id'] for row in fused]
                fusion_rows={row['id']:row for row in fused}
                fusion_scores={row['id']:row['fusion_score'] for row in fused}

                # Revoke stale candidates before their text enters the optional
                # reranker, deduplicating per-source access checks on one connection.
                async with pool.acquire() as conn:
                    current_ids=await current_filtered_ids(conn,top_ids,owner_id,group,session_id,filters)
                    pre_access_cache: dict[tuple[str, int | None], bool] = {}
                    retained=[]
                    for item in top_ids:
                        if item not in current_ids:continue
                        row=all_rows[item]
                        source_id=row['document_source_id']
                        if source_id:
                            akey=(str(source_id),row['source_access_revision'])
                            if akey not in pre_access_cache:
                                pre_access_cache[akey]=bool(await current_access(conn,str(source_id),owner_id,session_id,group,row['source_access_revision']))
                            if not pre_access_cache[akey]:continue
                        if item in image_results:
                            from app.db.retrieval_image import reference_image
                            image_row=image_results[item]['row']
                            current=await reference_image(conn,owner_id,group,session_id,image_row['image_operation_id'])
                            if not current or current['revision']!=image_row['source_access_revision'] or current['generation_id']!=image_row['index_generation_id']:continue
                        if item in beam_results:
                            from app.retrieval_beam import path_current as beam_path_current
                            if not await beam_path_current(conn,beam_results[item]['row']['beam_path'],owner_id,group,session_id,filters):continue
                        retained.append(item)
                    top_ids=retained

                # Prepare for reranker
                rerank_docs = [
                    all_rows[did]["content"]
                    for did in top_ids
                    if did in all_rows
                ]

                channel_status['lexical']='completed' if any(contracts[name]['status'] in {'completed','empty'} for name in ('fts','bm25')) else 'unavailable_or_skipped'
                self.last_channel_status.append(channel_status)
                channel_status['candidate_count']=len(top_ids)
                channel_status['requested_top_k']=self.rag_cfg.rerank_top_n
                channel_status['candidate_limit']=candidate_limit
                channel_status['shortfall']=max(0,self.rag_cfg.rerank_top_n-len(top_ids))
                channel_status['shortfall_action']='retain_scope_exact_prefilter_no_unauthorized_widening'
                if not rerank_docs:
                    continue

                # Rerank
                reranker=None
                if self.rag_cfg.enable_reranker and mode!='structured':
                    try:
                        reranker=await capability_registry.run('reranker',self._get_reranker)
                        channel_status['reranker']='requested'
                    except (CapabilityUnavailable,OSError,RuntimeError,ValueError,ModuleNotFoundError):
                        channel_status['reranker']='unavailable_fusion_order_retained'
                if reranker is not None:
                    reranked_at=time.monotonic()
                    try:
                        reranked = await capability_registry.run(
                            "reranker",
                        lambda query=step.target_query, documents=rerank_docs: reranker.rerank(
                            query=query,
                            documents=documents,
                                top_n=self.rag_cfg.rerank_top_n,
                            ),
                        )
                        if len(reranked)!=len(top_ids) or any(not math.isfinite(value) for value in reranked):raise ValueError('unaligned_or_nonfinite_reranker_scores')
                        channel_status['reranker']='completed_aligned_scores'
                    except (CapabilityUnavailable,OSError,RuntimeError,TypeError,ValueError,ModuleNotFoundError):
                        channel_status['reranker']='unavailable_fusion_order_retained'
                        reranked = [fusion_scores[doc_id] for doc_id in top_ids]
                    finally:
                        channel_status.setdefault('resource_usage',[]).append({'kind':'reranking',
                            'execution':'local_model','status':channel_status['reranker'],
                            'attempt_scope':'dispatch_including_cooldown_not_proof_inference_started',
                            'duration_ms':round((time.monotonic()-reranked_at)*1000),
                            'input_characters':sum(len(text) for text in rerank_docs)+len(step.target_query)*len(rerank_docs),
                            'input_documents':len(rerank_docs),'model':getattr(reranker,'model_name',None),
                            'provider_charge_usd':None,'cost_basis':'local_compute_not_priced_no_provider_invoice'})
                else:
                    reranked = [fusion_scores[doc_id] for doc_id in top_ids]

                # Build final results preserving both cross-encoder relevance and MMR diversity
                ranked_pairs=list(zip(reranked,top_ids))
                if channel_status['reranker']=='completed_aligned_scores':
                    from app.candidate_fusion import post_rerank_mmr
                    ranked_pairs=post_rerank_mmr(ranked_pairs,all_rows,top_n=self.rag_cfg.rerank_top_n)
                else:
                    ranked_pairs=ranked_pairs[:self.rag_cfg.rerank_top_n]
                post_snapshot_cache: dict[tuple[str, int | None], dict | None] = {}
                async with pool.acquire() as post_conn:
                    for _, _did in ranked_pairs:
                        _sid = all_rows[_did]['document_source_id']
                        if _sid:
                            _key = (str(_sid), all_rows[_did]['source_access_revision'])
                            if _key not in post_snapshot_cache:
                                post_snapshot_cache[_key] = await current_access(
                                    post_conn, str(_sid), owner_id, session_id, group,
                                    all_rows[_did]['source_access_revision'], with_snapshot=True)
                for rerank_score, doc_id in ranked_pairs:
                    row = all_rows[doc_id]
                    meta = row["metadata"] or {}
                    if isinstance(meta,str):meta=json.loads(meta)
                    if not isinstance(meta,dict):raise ValueError('invalid_internal_source_metadata')
                    meta=dict(meta);content=row['content']
                    meta['retrieval_channel_status']=dict(channel_status)
                    meta['retrieval_selector']=literal
                    meta['candidate_fusion']={'version':summary['version'],'score':fusion_scores[doc_id],
                        'memberships':fusion_rows[doc_id]['fusion_routes'],'position':top_ids.index(doc_id)+1,
                        'score_semantics':'candidate_relevance_not_evidence_support',
                        'duplicate_groups':[item for item in summary['near_duplicate_groups'] if doc_id in item['candidate_ids']]}
                    meta['retrieval_routes']=[{'channel':name,'rank':list(channel).index(doc_id)+1,
                        'raw_score':channel[doc_id]['score'],'score_meaning':contracts[name]['score_meaning'],
                        'filter_id':filtering['filter_id'],'candidate_limit':candidate_limit}
                        for name,channel in route_results.items() if doc_id in channel]
                    if doc_id in image_results:
                        match=image_results[doc_id]['row']
                        meta['image_match']={'operation_id':match['image_operation_id'],'generation_id':str(match['index_generation_id']),
                            'selection':match['image_selection'],'source_text_range':match['source_text_range'],
                            'model_profile_id':match['image_profile_id'],'status':'image_similarity_signal_not_visual_interpretation'}
                    if doc_id in beam_results:meta['beam_path']=beam_results[doc_id]['row']['beam_path']
                    if doc_id in structure_results:
                        reference=meta.get('chunk_reference') or {}
                        seed_ids=[]
                        for seed in literal_rows[:5]:
                            seed_meta=seed['metadata'] or {}
                            if isinstance(seed_meta,str):seed_meta=json.loads(seed_meta)
                            if (str(seed['document_source_id'])==str(row['document_source_id'])
                                    and seed_meta.get('parse_version_id')==meta.get('parse_version_id')
                                    and (seed_meta.get('chunk_reference') or {}).get('parent_block_id')==reference.get('parent_block_id')):
                                seed_ids.append(str(seed['id']))
                        meta['structure_path']={'kind':'same_source_parent_adjacency_not_verified_entity_relation',
                            'parent_block_id':reference.get('parent_block_id'),'source_id':str(row['document_source_id']),
                            'parse_version_id':meta.get('parse_version_id'),'seed_limit':5,
                            'seed_chunk_ids':seed_ids}
                    meta['index_generation_id']=str(row['index_generation_id']) if row['index_generation_id'] else None
                    meta['lexical_fts_score']=fts_results.get(doc_id,{}).get('score')
                    meta['retrieval_score_scope']='matched_chunk_before_optional_parent_expansion'
                    if doc_id in bm25_results:
                        bm_row=bm25_results[doc_id]['row']
                        meta['lexical_statistics']={'scope':'current_authorized_published_generations',
                            'backend':bm_row.get('bm25_backend','postgres_scoped_bm25'),
                            'documents':bm_row.get('lexical_scope_documents',len(bm25_results)),
                            'average_length':bm_row.get('lexical_average_length',0.0),
                            'partial_documents':bm_row.get('lexical_partial_documents',0),
                            'bm25':{'k1':1.2,'b':.75}}
                    actual_source_id=str(row['document_source_id']) if row['document_source_id'] else None
                    meta['source_id']=actual_source_id
                    meta['source_access_revision']=row['source_access_revision']
                    if actual_source_id:
                        snapshot=post_snapshot_cache.get((actual_source_id,row['source_access_revision']))
                        if not snapshot:continue
                    returned_context_mode=meta.get('context_preference','matched') if context_mode=='source_preference' else context_mode
                    reference=meta.get('chunk_reference') or {}
                    meta['returned_span']={'start':reference.get('start'),'end':reference.get('end'),'status':'matched_chunk'}
                    if returned_context_mode=='parent' and actual_source_id:
                        async with pool.acquire() as conn:
                            source=await conn.fetchrow('''SELECT original_text,metadata->>'parse_version_id' AS parse_version,
                                metadata->'chunk_plan'->>'profile_id' AS chunk_profile,
                                (SELECT item FROM jsonb_array_elements(COALESCE(metadata->'chunk_plan'->'parents','[]'::jsonb)) AS item
                                    WHERE item->>'parent_block_id'=$4::text LIMIT 1) AS parent FROM document_sources
                                WHERE id=$1::uuid AND owner_id=$2::uuid AND status='active'
                                AND ($3::text IS NULL OR group_name=$3::text)''',actual_source_id,owner_id,group,reference.get('parent_block_id'))
                        if source:
                            parent=source['parent'];parent=json.loads(parent) if isinstance(parent,str) else parent
                            original=source['original_text'] or ''
                            try:
                                from app.evidence_chunks import parent_window
                                if not reference or meta.get('parse_version_id')!=source['parse_version'] or source['chunk_profile']!=meta.get('chunk_profile_id'):
                                    raise ValueError('parent_version_not_established')
                                if original[reference['start']:reference['end']]!=content:raise ValueError('matched_text_differs_from_original_version')
                                window=parent_window(original,reference,parent)
                                content=window.pop('text');meta['returned_span']=window
                            except (ValueError,KeyError):meta['parent_context_gap']='stable_parent_or_version_unavailable_original_chunk_retained'
                        else:continue  # Source access changed; do not return its cached text.
                    elif returned_context_mode=='parent':meta['parent_context_gap']='legacy_chunk_has_no_parent_source_reference'

                    if meta.get('summary_excerpt_reference') and actual_source_id:
                        async with pool.acquire() as conn:
                            lead=await conn.fetchval('''SELECT substring(original_text from 1 for 400) FROM document_sources
                                WHERE id=$1::uuid AND owner_id=$2::uuid AND status='active'
                                AND ($3::text IS NULL OR group_name=$3::text) AND metadata->>'parse_version_id'=$4::text''',
                                actual_source_id,owner_id,group,meta.get('parse_version_id'))
                        if lead is None:continue
                        meta['source_lead_excerpt']={'text':lead,'start':0,'end':len(lead),
                            'status':'literal_source_lead_not_generated_summary','source_id':actual_source_id,'parse_version_id':meta.get('parse_version_id')}

                    summary_reference=meta.get('source_summary_reference')
                    if isinstance(summary_reference,dict) and actual_source_id:
                        async with pool.acquire() as conn:
                            source=await conn.fetchrow('''SELECT original_text,metadata->>'parse_version_id' AS parse_version,
                                metadata->'chunk_plan'->>'profile_id' AS chunk_profile FROM document_sources
                                WHERE id=$1::uuid AND owner_id=$2::uuid AND status='active'
                                AND ($3::text IS NULL OR group_name=$3::text)''',actual_source_id,owner_id,group)
                        if not source:continue
                        try:
                            from app.evidence_chunks import materialize_summary
                            if source['parse_version']!=meta.get('parse_version_id') or source['chunk_profile']!=meta.get('chunk_profile_id'):
                                raise ValueError('source_summary_version_unavailable')
                            meta['source_summary']={**materialize_summary(source['original_text'] or '',summary_reference,source['parse_version']),
                                'source_id':actual_source_id,'parse_version_id':source['parse_version']}
                        except ValueError:meta['source_summary_gap']='summary_version_or_original_range_unavailable'

                    chunk_id=(meta.get('chunk_reference') or {}).get('logical_chunk_id')
                    if actual_source_id and chunk_id and meta.get('chunk_profile_id'):
                        async with pool.acquire() as conn:
                            annotations=await conn.fetch('''SELECT id,result FROM document_processing_operations
                                WHERE owner_id=$1::uuid AND source_id=$2::uuid AND kind='entity_extraction'
                                AND status='completed' AND accepted AND parse_version=$3 AND lifecycle_revision=$4
                                AND input_description->'primary'->>'chunk_id'=$5
                                AND input_description->'primary'->>'chunk_profile_id'=$6
                                ORDER BY accepted_at DESC,id LIMIT 1''',owner_id,actual_source_id,meta.get('parse_version_id'),
                                row['source_access_revision'],chunk_id,meta.get('chunk_profile_id'))
                            linked_entities=await conn.fetch('''SELECT l.id,l.revision,l.entity_name,l.entity_kind,l.span_start,l.span_end,l.target_uri
                                FROM source_entity_links l JOIN document_processing_operations o
                                ON o.id=l.operation_id AND o.owner_id=l.owner_id AND o.source_id=l.source_id
                                WHERE l.owner_id=$1::uuid AND l.source_id=$2::uuid AND l.parse_version=$3 AND l.lifecycle_revision=$4
                                  AND l.chunk_id=$5 AND l.state='active' AND o.status='completed' AND o.accepted
                                  AND o.input_description->'primary'->>'chunk_profile_id'=$6 ORDER BY l.created_at,l.id LIMIT 8''',
                                owner_id,actual_source_id,meta.get('parse_version_id'),row['source_access_revision'],chunk_id,meta.get('chunk_profile_id'))
                        if linked_entities:meta['linked_entities']=[{'link_id':str(item['id']),'revision':item['revision'],'name':item['entity_name'],'kind':item['entity_kind'],
                            'start':item['span_start'],'end':item['span_end'],'uri':item['target_uri'],
                            'origin':'user_declared_identity_not_independently_verified'} for item in linked_entities]
                        candidates=[]
                        for annotation in annotations:
                            value=json.loads(annotation['result']) if isinstance(annotation['result'],str) else annotation['result'] or {}
                            if not isinstance(value,dict):continue
                            entities=[];seen=set()
                            for entity in value.get('entities',[]):
                                if not isinstance(entity,dict):continue
                                key=(entity.get('name'),entity.get('kind'))
                                if key in seen:continue
                                seen.add(key);entities.append(entity)
                                if len(entities)>=4:break
                            relations=[item for item in value.get('relations',[]) if isinstance(item,dict)
                                and isinstance(item.get('evidence'),str) and len(item['evidence'])<=250][:1]
                            candidates.append({'operation_id':str(annotation['id']),'origin':'model_candidate_unverified',
                                'entities':entities,'relations':relations,'context_limit':'four_entities_one_short_relation'})
                        if candidates:meta['model_entity_candidates']=candidates

                    if actual_source_id:
                        snapshot=post_snapshot_cache.get((actual_source_id,row['source_access_revision']))
                        if not snapshot:continue
                        meta['source_access_snapshot']=snapshot
                        if snapshot.get('research_record'):meta['research_record']=snapshot['research_record']
                    citation = Citation(
                        source_url=meta.get("url", ""),
                        source_title=meta.get("title", "Document"),
                        source_type="knowledge_base",
                        extracted_evidence=content[:300],
                        relevance_score=rerank_score,
                        chunk_id=str(row["id"]),
                    )

                    results.append(RAGResult(
                        chunk_id=str(row["id"]),
                        content=content,
                        metadata=meta,
                        vector_score=vector_results.get(doc_id, {}).get("score", 0.0),
                        bm25_score=bm25_results.get(doc_id, {}).get("score", 0.0),
                        rrf_score=fusion_scores.get(doc_id, 0.0),
                        rerank_score=rerank_score,
                        citation=citation,
                    ))

            except (asyncpg.PostgresError,OSError, RuntimeError, TypeError, ValueError, KeyError) as e:
                logger.error(f"RAG step error for '{step.target_query}': {e}")
                channel_status.update(status='failed',reason=type(e).__name__)
                if not any(item is channel_status for item in self.last_channel_status):self.last_channel_status.append(channel_status)
                continue

        # Earlier steps can wait while later steps encode/rerank. Recheck the
        # complete returned set as well as each individual expansion boundary.
        current_results=[]
        async with pool.acquire() as conn:
            permitted=await current_filtered_ids(conn,[item.chunk_id for item in results],owner_id,group,session_id,filters)
            final_access_cache: dict[tuple[str, int | None], bool] = {}
            for result in results:
                if result.chunk_id not in permitted:continue
                source_id=result.metadata.get('source_id')
                if source_id:
                    fkey=(source_id,result.metadata.get('source_access_revision'))
                    if fkey not in final_access_cache:
                        final_access_cache[fkey]=bool(await current_access(conn,source_id,owner_id,session_id,group,result.metadata.get('source_access_revision')))
                    if not final_access_cache[fkey]:continue
                if result.metadata.get('image_match'):
                    from app.db.retrieval_image import reference_image
                    match=result.metadata['image_match'];current=await reference_image(conn,owner_id,group,session_id,match['operation_id'])
                    if not current or str(current['generation_id'])!=match['generation_id'] or current['revision']!=result.metadata.get('source_access_revision'):continue
                if result.metadata.get('beam_path'):
                    from app.retrieval_beam import path_current as beam_path_current
                    if not await beam_path_current(conn,result.metadata['beam_path'],owner_id,group,session_id,filters):continue
                if source_id:
                    from app.source_lifecycle import current_entity_annotations
                    result.metadata=await current_entity_annotations(conn,owner_id,source_id,result.metadata)
                current_results.append(result)
        results=current_results
        if not results and any(item.get('status')=='failed' for item in self.last_channel_status):
            raise RuntimeError('internal_retrieval_channels_failed')
        for status in self.last_channel_status:
            returned=[item for item in results if (item.metadata.get('retrieval_channel_status') or {}).get('query')==status.get('query')]
            status['returned_total']=len(returned)
            if 'requested_top_k' in status:status['returned_shortfall']=max(0,status['requested_top_k']-len(returned))
            paths=[item.metadata['beam_path'] for item in returned if isinstance(item.metadata.get('beam_path'),dict)]
            if paths:status['beam_paths']=[{'depth':path['depth'],'nodes':[{'source_id':node['source_id'],'chunk_id':node['chunk_id']} for node in path['nodes']],
                'edge_kinds':[edge['kind'] for edge in path['edges']]} for path in paths[:8]]
            for item in returned:item.metadata['retrieval_channel_status']=dict(status)
        logger.info(f"RAG Agent: {len(results)} results retrieved")
        return results

    def execute(
        self,
        plan_steps: list[PlanStep],
        user_query: str,
        group: str | None = None,
        owner_id: str | None = None,
        context_mode: str = 'source_preference',
        session_id: str | None = None,
        filters:dict|None=None,
        timeout_seconds:float|None=None,
        mode:str='hybrid',
        fusion:dict|None=None,
        query_type:str|None=None,
        channels:list[str]|tuple[str,...]|None=None,
        channel_settings:dict|None=None,
        source_ids:list[str]|None=None,
        corpus_membership:dict|None=None,
    ) -> list[RAGResult]:
        """Synchronous wrapper."""
        import asyncio
        async def invoke():
            try:return await self.execute_async(plan_steps,user_query,group=group,owner_id=owner_id,
                context_mode=context_mode,session_id=session_id,filters=filters,timeout_seconds=timeout_seconds,mode=mode,fusion=fusion,query_type=query_type,channels=channels,channel_settings=channel_settings,
                source_ids=source_ids,corpus_membership=corpus_membership)
            finally:await self.close()
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(invoke())
        raise RuntimeError('await_execute_async_in_running_event_loop')

    def execute_retrieval(
        self,
        query: str,
        context: str = "",
        group: str | None = None,
        owner_id: str | None = None,
        session_id: str | None = None,
        filters:dict|None=None,
        timeout_seconds:float|None=None,
        mode:str='hybrid',
        fusion:dict|None=None,
        query_type:str|None=None,
        channels:list[str]|tuple[str,...]|None=None,
        channel_settings:dict|None=None,
        source_ids:list[str]|None=None,
        corpus_membership:dict|None=None,
    ) -> list[RAGResult]:
        """
        Execute RAG retrieval for a single query (主题 3 工具接口).

        直接执行单个检索查询，供 DAG executor 调用。
        """
        from app.graph.state import PlanStep
        step = PlanStep(target_query=query, node_type="rag")
        return self.execute([step], context or query, group=group, owner_id=owner_id,session_id=session_id,filters=filters,timeout_seconds=timeout_seconds,mode=mode,fusion=fusion,query_type=query_type,channels=channels,channel_settings=channel_settings,
            source_ids=source_ids,corpus_membership=corpus_membership)

    def execute_for_node(
        self,
        node_query: str,
        context: str = "",
        group: str | None = None,
        owner_id: str | None = None,
    ) -> list[RAGResult]:
        """兼容接口：根据节点 query 执行检索。"""
        return self.execute_retrieval(node_query, context, group=group, owner_id=owner_id)
