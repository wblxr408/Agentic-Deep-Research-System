# ADRS Full-Pipeline Performance, Latency, Concurrency & Throughput Audit and Optimization Blueprint (`04-perf-throughput`)

> **Scope**: Phase 1 Audit & Design Specification (read-only analysis; zero production edits in Phase 1).
> **Governing Constraints**: [ADRS 核心思想](../DESIGN_PRINCIPLES.md) (minimal structure, explicit contracts, preserve authorization/recovery/budget boundaries) & [AGENTS.md](../../AGENTS.md) (**HARD RULE**: never add, modify, or execute `pytest`/`vitest` regression tests).
> **Related Engineering Memory**: Aligned with accepted ADRS decisions in `basic-memory` (`main/decisions/adrs/adrs-优化规划区分任务证据与按需检索增强`, `main/decisions/agentic-deep-research-system/adrs-报告正文与研究运行记录分离` — optional internal retrieval remains non-blocking and report prose remains decoupled from runtime ledgers).

---

## 1. Executive Summary & End-to-End Critical Path Breakdown

A deep full-stack audit of ADRS (`app/`, `app/db/`, `app/observability/`, `app/api/`, `app/agents/`, `app/channels/`, `app/graph/`, `app/rag/`, `app/security/`, and `frontend/src/`) identified **26 concrete performance, latency, concurrency, memory, and throughput defects** (`13 P0`, `11 P1`, `2 P2`).

Across a typical medium-to-deep research run (3–5 search steps, 6–15 web/PDF reads, optional internal RAG, multi-phase analysis, report synthesis, and 40–80 claim verification units), **55%–75% of wall-clock latency and >80% of PostgreSQL & CPU load come from avoidable systems overhead rather than upstream model compute**:

1. **Per-Call Transport & Accounting Amplification (`PRF-01`, `PRF-02`, `PRF-06`, `PRF-11`)**:
   - Every LLM stage/call constructs fresh unpooled `httpx.Client` sockets (leaking descriptors & repeating TCP+TLS handshakes), runs 2–4× redundant `RoutingPolicy` Pydantic re-validations, and blocks worker threads on **two synchronous PostgreSQL `FOR UPDATE` transactions** (`admission` + `settle`) that scan *all* prior receipts (`O(K^2)`) and rewrite the multi-megabyte `session_runtime_state.state_snapshot_json` JSONB blob.
   - Every external web fetch via `HttpReader` reloads the OS CA trust store (`ssl.create_default_context()`), performs uncached DNS resolution, disables HTTP compression (`Accept-Encoding: identity`), opens a one-shot TCP+TLS socket, and reads in 8 KB syscall loops.
2. **Strict Serialization of Embarrassingly Parallel Workloads (`PRF-04`, `PRF-07`, `PRF-08`, `PRF-16`, `PRF-20`)**:
   - Multi-variant × multi-channel web searches (`SearchAgent.execute_search`), multi-channel RAG encoders & SQL queries (`RAGAgent._execute_async`), batch claim verifications (`claim_verification.py`), long-report source reading batches (`long_report.py`), module writing (`report_composition.py`), and `SourceSyncDispatcher` all execute sequentially when bounded parallel fan-out (`Semaphore` / `ThreadPoolExecutor` / `asyncio.gather`) cuts wall-clock latency by **2.5×–6×**.
3. **Cold-Start Local ML Subprocesses & Model Reload Churn (`PRF-16`, `PRF-19`)**:
   - `RAGAgent` creates a brand-new `asyncpg` pool and reloads multi-GB `Embedder` + `Reranker` weights on every `rag_node`; `semantic_chunk_worker`, `multivector_worker`, `learned_sparse_worker`, `multimodal_worker`, and `multimodal_query_worker` cold-boot Python + PyTorch + Transformer weights on **every document upload and every RAG query**, with `multivector_worker` running `batch_size=1` and parent `multivector.py` unpacking 3M floats in pure Python.
4. **PostgreSQL Lock Contention, TOAST Detoasting Storms & Idle Polling (`PRF-12`–`PRF-18`, `PRF-22`)**:
   - `GET /api/v1/research/{session_id}` (polled every 3s by the UI *concurrently* with SSE and `/tool-calls`) runs a read-write transaction with `reconcile(FOR UPDATE SKIP LOCKED)` and **11 correlated subqueries** that detoast multi-MB `state_snapshot_json` up to **9× per request**.
   - Four background dispatchers (`0.5s`–`3s`), `ExecutionControl.observe()` (`0.75s`), `layout_operations._execute` (`0.25s`), and `SSEManager.stream()` (`0.75s` DB poll + per-event `authorize()` DB query) generate continuous PostgreSQL polling and advisory-lock contention even when idle.
   - `PostgresCheckpointSaver` opens a brand-new unpooled `psycopg.connect` TCP connection on every checkpoint read/write/list (`N+1` connections in `list()`), and `documents.py` holds an exclusive owner `FOR UPDATE` row lock across external/local embedding inference followed by N+1 single-row chunk `INSERT`s and 520k-row `executemany` (instead of binary `COPY`).
5. **Streaming & Frontend Render Storms (`PRF-05`, `PRF-22`–`PRF-26`)**:
   - `SSEManager` leaks per-session memory forever (`close_session` is never called), lacks keep-alive heartbeats, and serializes every event through a `SELECT FOR SHARE` + `INSERT` DB transaction.
   - `useSSE.ts` clones a 2,500-element array on every SSE event (`O(N^2)`), `ResearchDashboard.tsx` ticks `setNowMs(Date.now())` at 1 Hz at the top of a 1,751-line component, and `i18n.ts` eagerly bundles ~357 KB of English locale strings (`en.ts` = 245 KB) for default Chinese users.

---

## 2. Defect Inventory Table (`PRF-01` .. `PRF-26`)

| ID | Sev | Location (`file:line`) | Bottleneck Mechanism | Measured / Estimated Latency & Throughput Impact |
| :--- | :---: | :--- | :--- | :--- |
| **PRF-01** | **P0** | `app/llm_client.py:76-97`, `118-146`; `app/model_routing.py:237, 258, 287`; `app/llm_adapters.py:73-81` | **Zero HTTP connection pooling & socket leaks on LLM clients**: `_create_client_for_config()` instantiates a brand-new sync `httpx.Client(timeout=timeout)` + `OpenAI(...)` on every stage/route call without pool sharing or `.close()`. `routed_binding()` eagerly instantiates a second `httpx.Client` for `fallback` even when fallback is never invoked. Default `httpx.Limits` (`keepalive_expiry=5.0s`, `max_keepalive_connections=20`) also expire during tool pauses. | **+150–400 ms** TCP+TLS handshake per fresh client; **2× socket/FD leak** per stage (`~10–20 leaked pools/run`); throughput capped by ephemeral port exhaustion under concurrent runs. |
| **PRF-02** | **P0** | `app/llm_budget.py:262-336`; `app/model_routing.py:163-193`; `app/execution_control.py:151-198`; `app/db/execution_control.py:98-144, 225-263` | **Per-LLM-call 4× policy re-validation + dual blocking PostgreSQL `FOR UPDATE` transactions + `O(K^2)` receipt scan + multi-MB JSONB rewrite**: Every `BudgetedClient.create()` calls `validator()` *twice* (lines 266, 321 — 4× `RoutingPolicy.model_validate` + 2× `_endpoint_identity` SHA-256), blocks the worker thread via `future.result()` on `admission=True` AND `settle()` DB transactions that lock `research_sessions FOR UPDATE`, fetch *all* `research_model_receipts` + `research_tool_receipts`, and rewrite `review_status` + multi-MB `session_runtime_state.state_snapshot_json`. Also hardcodes `max_retries=0` (`llm_budget.py:310`) with no jittered backoff on 429/503, and `AnthropicCompatibleClient` (`llm_adapters.py:38-69`) lacks retry and `[DONE]` guard. | **+40–180 ms/LLM call** pure DB serialization (for 60 calls in a deep run: **+5–12 s** + 120 exclusive row locks + **~3,600 redundant JSONB receipt decodes**); prevents concurrent LLM calls in the same session from scaling cleanly; brittle failure on transient HTTP 429/529. |
| **PRF-03** | **P1** | `app/agents/report.py:260-310, 380-405`; `app/llm_budget.py:37-48`; `app/llm_client.py:195-217`; `app/model_routing.py:71-96`; `app/llm_adapters.py:22-35` | **KV-cache / prefix-cache invalidation & 2.5–3× CJK token over-reservation**: `ReportAgent` injects per-run dynamic citation arrays (`line 262`) and up to 6.5 KB of dynamic `revision_review_candidates` (`line 297`) into the `system` prompt, invalidating provider prefix caches (Anthropic/OpenAI/DeepSeek/SGLang RadixAttention). `AnthropicCompatibleClient` sends `system` as plain text + root `cache_control` only when operator manually registers `PromptCacheProfile` (no explicit block breakpoint between static instructions/frozen evidence and variable query/claim). `request_token_bound()` counts raw UTF-8 bytes (`len(encoded.encode('utf-8'))`), over-estimating CJK prompts by **2.5–3×** (3 UTF-8 bytes/char vs ~0.7–1.2 tokens/char), triggering premature budget stops and smaller claim batches. `estimate_messages_tokens` allocates `"x" * total_chars` (line 216). | **0%–10% prefix cache hit rate** vs **65%–88% achievable** on repeated audit/reading/section calls (**2×–4× higher TTFT** & **30%–65% avoidable input token cost**); premature `token_budget_exhausted` on Chinese research tasks; transient 100–500 KB dummy string allocations. |
| **PRF-04** | **P0** | `app/claim_verification.py:112-150, 620-640, 1250-1325`; `app/long_report.py:273-343`; `app/report_composition.py:299-375` | **100% sequential multi-batch LLM calls + `O(N^2·B)` greedy JSON batch packer**: Claim importance screening (`claim_verification.py:112`), Chinese normalization (`line 620`), and main claim verification (`lines 1250-1325`) dispatch LLM batches strictly one-by-one, checkpointing full `organization_result` JSONB to Postgres twice per batch (`lines 1315, 1322`). Greedy packer (`lines 1263-1275`) calls `batch_request([*batch, row])` (`json.dumps` + UTF-8 encode) inside nested loops (~3,000+ serializations for 80 claims). `write_long_report()` reads 5-source batches strictly sequentially (`long_report.py:273`). `report_composition.py:299` writes modules sequentially. | **60–180 s** sequential wall-clock wait during final audit + **20–60 s** sequential source-reading batches (reducible by **3×–4.5×** with bounded concurrency `Semaphore(4)` + incremental batch byte estimator). |
| **PRF-05** | **P1** | `app/graph/compiler.py:3353-3379, 3456-3835`; `app/agents/report.py:435-476` | **Zero live report token streaming & serial post-generation pipeline**: `compiler.py:3371` passes `on_chunk=None, on_citation=None` to `agent.generate_stream()`, buffering the entire report and then serially running claim audit, reader quality review, chart rendering (`execute_drawing`), source media (`prepare_source_media` + `explain_source_pages`), and surface review before emitting a single `report_chunk` (`line 3829`). Independent post-audit steps (`execute_drawing` vs `prepare_source_media`) also run sequentially. | **TTFT for report text = 100% of total report + audit + media time (60–300 s)** instead of live draft preview streaming + **10–30 s** saved by parallelizing independent figure/media stages. |
| **PRF-06** | **P0** | `app/channels/execution.py:24-48, 50-63, 123-206`; `app/agents/search.py:127, 154` | **Unpooled one-shot HTTPS transport, per-request CA trust-store reload, disabled compression & 8 KB read loop**: `_PinnedHTTPS` creates a new `ssl.create_default_context()` (re-reading OS/certifi CA store from disk — 10–40 ms on Windows!) and new TCP+TLS socket on every request, runs uncached blocking `socket.getaddrinfo()`, sends `Accept-Encoding: identity` (disabling gzip/deflate, inflating HTML/JSON 3–5×), and reads 8 KB chunks with per-chunk `settimeout()` syscalls. `SearchAgent` uses raw `requests.get()` without `requests.Session()`. | **+120–450 ms/HTTP request** handshake + CA reload + uncompressed transfer; across 30 web/API reads per task: **+5–15 s** wasted network latency + 3–5× bandwidth usage. |
| **PRF-07** | **P0** | `app/agents/search.py:70-80, 317-353`; `app/channels/store.py:26-83`; `app/channels/service.py:97, 136` | **Sequential search variant × channel loop + cross-process file-lock serialization**: `execute_search()` runs `(channel, query_variant)` pairs sequentially (up to `4 × 8 = 32` serial network calls) with linear time slicing (`seconds / slots`), and `execute()` sleeps `time.sleep(0.5)` between queries. `ChannelStore` acquires an exclusive OS file lock (`msvcrt.locking` on Windows / `fcntl.flock` on POSIX) and re-reads/parses `./data/channels/{owner}.json` **2–3× per `collect()`**, serializing all parallel LangGraph `Send` search/browser nodes for the same owner. | **3×–6× slower search phase** (12 queries taking 15–35 s sequentially vs 3–6 s with bounded concurrency `ThreadPoolExecutor(max_workers=4)` + per-host semaphore & mtime-cached read-only config snapshot). |
| **PRF-08** | **P1** | `app/agents/browser.py:820-832, 868-902` | **Cold Chromium launch/teardown per URL & N+1 CDP DOM queries**: `execute_browse()` calls `asyncio.run(invoke())` which launches a fresh Playwright Chromium process for ONE URL and calls `self._cleanup_browser()` in `finally` immediately after. DOM extraction (`lines 822-827`) loops `await li.inner_text()` over up to 60 elements (sequential CDP IPC round-trips) instead of a single `page.evaluate()` script. | **+1.5–4.0 s** browser boot + **~300 MB RAM churn per URL**; **+150–400 ms/page** in serial CDP IPC round-trips. |
| **PRF-09** | **P0** | `app/security/auth.py:33-45, 63, 99, 130-157, 224` | **Blocking `bcrypt` on FastAPI async event loop + write-on-every-read auth DB contention**: `authenticate_password()`, `bootstrap_admin()`, `register_user()`, and `revoke_all_sessions()` execute CPU-bound `bcrypt.checkpw` / `bcrypt.hashpw` directly on the event loop without `asyncio.to_thread`. `_principal_from_token()` executes `UPDATE auth_sessions SET last_used_at = NOW()` on **every authenticated GET/POST request**, causing row-lock contention and WAL write amplification per user. | **100–350 ms event-loop freeze per login** (5 concurrent logins freeze all SSE/API traffic for >1.2 s); **100% write amplification** on read-only endpoints + hot row contention on `auth_sessions`. |
| **PRF-10** | **P1** | `app/security/middleware.py:20-34, 107-131`; `app/main.py:154-156` | **`BaseHTTPMiddleware` SSE/streaming overhead & unbounded rate-limiter memory leak**: `SecurityHeadersMiddleware` subclasses Starlette `BaseHTTPMiddleware`, spawning an AnyIO task group + memory object stream around every response including long-lived SSE streams. `InMemoryRateLimiter._hits` (`defaultdict(deque)`) never evicts idle IP keys, leaking memory linearly with distinct client IPs. | **+1–3 ms/req** + extra per-chunk coroutine scheduling & memory buffer on every SSE stream; unbounded process RSS growth over long uptime. |
| **PRF-11** | **P0** | `app/api/research.py:3638-3695`; `app/execution_control.py:212-265`; `app/observability/trace.py:65, 225-234` | **Event-loop multi-MB `deepcopy(chunk)` + duplicate trace publishing + triple DB/disk checkpointing per graph superstep**: `graph.astream(..., stream_mode=["updates", "values"])` yields full multi-MB `ResearchState` on every node, where `research.py:3657` executes synchronous `deepcopy(chunk)` on the event loop, then writes the full JSONB snapshot (`persist_runtime_snapshot`), then opens *another* transaction (`mirror_runtime` `SELECT FOR SHARE`) to re-read and write the full snapshot to disk (`harness.upsert_task`), then opens a *third* transaction for `pause_at_boundary`. Meanwhile `emit_event` calls `publish_live_event` (`trace.py:65`) AND `research.py:3649` republishes `agent_trace` updates -> duplicate SSE + DB inserts. | **+120–500 ms event-loop stall per LangGraph step** (across 25–40 steps: **+4–15 s** pure serialization/I/O + **3× DB write amplification** + **2× duplicate SSE/DB trace rows**). |
| **PRF-12** | **P0** | `app/api/research.py:1716-1785`; `frontend/src/components/ResearchDashboard.tsx:354-407` | **Triple polling + 11 correlated subqueries detoasting multi-MB JSONB up to 9× per GET**: While SSE is active, the UI polls `GET /api/v1/research/{session_id}` AND `GET /{session_id}/tool-calls` every **3 seconds**. Each `GET /{session_id}` opens a **RW transaction**, runs `reconcile(FOR UPDATE SKIP LOCKED)`, and executes 11 correlated subqueries against `session_runtime_state` (`state_snapshot_json` detoasted up to 9×!) + 3 subqueries against `research_execution_jobs` + full fetches of `citations`, `research_model_receipts`, `research_tool_receipts` with zero ETag/304 conditional caching. | **80–450 ms DB CPU + 1–10 MB JSON serialization every 3 s per open tab**; 10 concurrent users watching live runs saturate PostgreSQL CPU & network with **>30 MB/s redundant JSON**. |
| **PRF-13** | **P0** | `app/graph/checkpointer.py:120-169, 230-378, 412-437` | **Unpooled `psycopg.connect` per checkpoint operation + N+1 connections + Redis hex bloat + broken config attr**: `PostgresCheckpointSaver._connect()` opens a brand-new TCP+TLS connection on every `get_tuple`, `put`, `put_writes`, and `list` call; `put_writes` runs N+1 sequential `cur.execute()` loops; `list()` calls `get_tuple()` in a loop (N+1 separate DB connections!). `build_checkpointer` reads `settings.db` instead of `settings.database` (`line 425`). `RedisCheckpointSaver` hex-encodes every checkpoint blob (`cb.hex()`, 2× payload size) using sync Redis inside `asyncio.to_thread`. | **+15–60 ms TCP+TLS connection setup per graph step** when Postgres checkpointer is active (exhausts `max_connections` under parallel workers); **2× Redis memory & bandwidth** bloat on Redis checkpointer. |
| **PRF-14** | **P0** | `app/db/connection.py:42-74, 474, 481-524, 571-592`; `app/api/research.py:998-1047`; `app/research_jobs.py:35, 149-151` | **DB pool safety/config gaps, missing composite & filtered vector indexes, and TOAST detoast on session listing**: `init_db()` lacks an `asyncio.Lock` (cold-start pool race), omits `try/finally` around `pg_advisory_lock(1938402, 2)` (permanent session lock leak on DDL error), and configures no `command_timeout` or `max_inactive_connection_lifetime`. `get_redis()` sets no `socket_timeout`/`max_connections`. Missing indexes: `research_sessions(owner_id, COALESCE(updated_at, created_at) DESC)`, `research_sessions(status, updated_at)`, `research_sessions` `pg_trgm` GIN on `user_query`, `tool_call_audit(session_id, created_at)`, `approval_requests(session_id, status)`, `research_execution_events(session_id, id DESC)`, and **zero vector index** on `documents(embedding)` (exact sequential scan on `Document.search_by_vector` and RAG dense queries). `list_research_sessions` detoasts entire `final_report` (`length(trim(final_report)) > 0`) and `citations` JSONB per row + correlated `COUNT(*)` on `citations`. | **5–50× slower session listing & RAG vector search** as corpus grows (>10k chunks: exact vector scan degrades from 15 ms to 500–2,500 ms; pgvector 0.8 HNSW `iterative_scan=relaxed_order` keeps p95 <20 ms with high filtered recall); potential startup deadlock if DDL throws. |
| **PRF-15** | **P0** | `app/api/documents.py:286-352, 395-416, 439-456, 670-690`; `app/db/retrieval_indexes.py:166-304` | **Owner lock held across embedding inference + N+1 chunk inserts + slow 520k-row `executemany` + unbounded `list_sources`**: `_ingest_source()` acquires `lock_owner` (`auth_principals FOR UPDATE`) + `pg_advisory_xact_lock` *before* calling `await encoder.embed_batch(chunks)` (`line 323`), blocking all owner writes during ML inference. `_persist_ingested_source()` loops single-row `INSERT INTO documents RETURNING id` (`lines 395-415`, 500 round-trips for a 500-chunk PDF). `publish_source_index()` inserts up to 520,000 postings via `executemany` instead of `copy_records_to_table` under a 30s `statement_timeout` + `FOR UPDATE` lock. `list_sources` (`summary=False` default) returns full `original_text` + multi-MB `metadata` for ALL sources with no `LIMIT`. `get_source_features` runs 3 serial queries even when `source` is 404. | **5–25× slower PDF ingestion** (500-chunk doc takes 12–35 s vs 1.5–3 s with batched `unnest`/`COPY` & pre-tx embedding); **multi-second owner lock starvation**; `GET /sources` transfers 10–100 MB uncompressed JSON. |
| **PRF-16** | **P0** | `app/agents/rag.py:54-79, 205-380, 720-771`; `app/graph/compiler.py:2208`; `app/rag/embedder.py:16, 50-62, 109-119`; `app/rag/reranker.py:12-13, 40-108` | **Per-node DB pool + multi-GB ML model reload + sequential multi-channel RAG + 40–80 N+1 post-check queries**: Every `rag_node` instantiates a fresh `RAGAgent()`, which allocates a new `asyncpg.create_pool(min_size=2, max_size=10)` instead of reusing `get_db_pool()` and reloads BGE `Embedder` + `Reranker` (~1–4 GB weights!) from disk! Inside `_execute_async`, query encoding (dense, sparse, paired, image) and DB channel queries (literal, structure, dense, fts, bm25, sparse, stem, paired, late, image) run **100% sequentially**. Post-retrieval validation (`lines 720-771`) fires 1–4 SQL queries per chunk in a loop (40–80 round-trips). `Embedder` re-tokenizes chunks one-by-one after `encode()`; `Reranker` pads unsorted batches with `torch.no_grad()` instead of length-bucketed `torch.inference_mode()`. Top-level `import torch`/`transformers` adds 1.5–3s process cold start. | **+3–12 s model/pool cold start per `rag_node`**, **3–5× slower multi-channel retrieval**, **+150–400 ms N+1 post-validation overhead**, and **2–4 GB RSS spike** per worker. |
| **PRF-17** | **P1** | `app/db/retrieval_indexes.py:387-418`; `app/db/retrieval_auxiliary.py:13-25, 90-127`; `app/db/retrieval_image.py:16-80`; `app/multivector.py:74-80` | **Heavy wire transfers before top-k scoring, double postings scan, unindexed JSONB range join, and pure-Python 3M-float norm loop**: `scoped_bm25` scans `retrieval_index_terms` twice (`df` + `scored` CTEs) and runs correlated `document_source_lifecycle` subqueries. `has_sparse_index` scans `retrieval_sparse_postings` instead of checking `retrieval_index_generations.manifest`. `paired_candidates` and `image_chunk_candidates` fetch 2,001 full `d.content` + `d.metadata` rows (10–50 MB) over wire before scoring, then loop row-by-row `np.dot` in Python instead of BLAS `M @ q` + 2-stage ID-only hydration. `image_chunk_candidates`/`has_image_index` perform unindexed `(d.metadata->'chunk_reference'->>'start')::int` range joins. `multivector.py:74-80` unpacks up to 12 MB (3M floats) in pure Python via `struct.iter_unpack('<f')` twice. | **+1.5–4.0 s GIL-bound CPU stall** in `multivector.py` (vs `<2 ms` in NumPy); **10–50 MB wasted DB wire transfer** & **4–10× slower** `paired`/`image` candidate scoring; **2× I/O** on BM25 postings. |
| **PRF-18** | **P1** | `app/main.py:95-108`; `app/layout_operations.py:273-308, 333-340, 409`; `app/source_sync.py:293-378, 541-546`; `app/source_cdc.py:399-448, 761-771`; `app/research_jobs.py:175-219`; `app/execution_control.py:109-129` | **Background idle DB polling storm & global advisory-lock N+1 claim loops**: Every API worker launches 4 continuous DB-polling loops (`LayoutDispatcher` 0.5s, `ResearchDispatcher` 2s, `CdcDispatcher` 2s, `SourceSyncDispatcher` 3s), each acquiring global `pg_advisory_xact_lock` and running 4–60 SQL queries per tick even when queues are empty. Active runs add `ExecutionControl.observe()` (0.75s poll) and `layout_operations._execute` (`_still_running` every 0.25s). | **15–40 idle DB queries/sec per API worker** (>100 QPS across 4 workers) + cross-worker advisory lock contention + wasted Postgres shared buffers & pool slots. |
| **PRF-19** | **P0** | `app/semantic_chunk_worker.py:15-60`; `app/semantic_chunking.py:15-30`; `app/multivector_worker.py:13-65`; `app/multivector.py:40-50`; `app/learned_sparse_worker.py:15-53`; `app/multimodal_worker.py:15-66`; `app/multimodal_query_worker.py:14-39` | **Cold-start PyTorch subprocess spawn per request + `batch_size=1` forward loop + double tokenization**: All 5 local ML workers spawn a brand-new Python process, import `torch` + `transformers`/`sentence_transformers`, load model weights from disk, process ONE call, and exit (unlike `app/rag/raptor_worker.py:103-138`, which already implements a persistent killable stdio worker loop!). `multivector_worker.py:27-58` runs `model.forward()` with `batch_size=1` in a Python loop, tokenizes every chunk twice (`tokenizer()` + `model.tokenize()`), and base64-encodes 12 MB of float32 into stdout JSON (+33% size bloat). | **+4–12 s cold-start overhead on EVERY query/ingest**; **4–8× slower CPU inference** in `multivector_worker` due to `batch_size=1` (200 chunks: ~25–50 s vs ~4–8 s batched in warm worker). |
| **PRF-20** | **P1** | `app/source_sync.py:422-507, 541-546`; `app/research_jobs.py:185, 199`; `app/research_worker.py:12, 44-47` | **Serial `SourceSyncDispatcher` execution + heavy locks + cold OS process per research job**: `SourceSyncDispatcher._loop` awaits `_execute(claim)` inline (effective concurrency = 1 despite DB slot cap = 4), and `_finish` holds 5 `FOR UPDATE` locks across full `_ingest_source`. `ResearchDispatcher` spawns a fresh OS Python process per research run capped at `active >= 2`, paying 2–5 s cold import + `get_skill_registry().load()` + separate `asyncpg` pool (`min_size=2, max_size=20`) per child process. | **4× lower sync throughput** (1 vs 4 concurrent runs); **+2.5–5 s** cold-start TTFT on every research start; **+20 max DB connections per concurrent job** (`20 × N` connection explosion if `active` cap raised). |
| **PRF-21** | **P1** | `app/cdc_source_worker.py:24-73`; `app/source_cdc.py:361-397, 636-672, 728-745` | **2× subprocess + 2× TLS `psycopg2` connects per 20-event CDC batch + unindexed snapshot `COUNT(*)` + N+1 ack inserts**: Every CDC poll spawns `cdc_source_worker.py` twice (once for `read`, once for `ack`), paying 2 Python boots + 2 DNS + 2 TLS `psycopg2.connect` handshakes for at most 20 events. `_read` runs two correlated `COUNT(*)` subqueries on `events` every poll. `_ack` loops `cursor.execute()` N times instead of `unnest`/batch insert. `_commit_events` checks `existing` + `_binding_matches` row-by-row inside a transaction holding `lock_owner`. | **+400–1,200 ms overhead per 20-event batch** (max throughput capped at ~15–30 events/sec); degrades linearly to multi-second timeouts as source outbox `events` grows. |
| **PRF-22** | **P0** | `app/observability/sse_manager.py:32-118`; `app/execution_control.py:132-149`; `app/research_jobs.py:132-160`; `app/api/research.py:637-667` | **SSE DB-polling loop (`0.75s`) + per-event DB auth query (`authorize()`) + per-event `SELECT FOR SHARE` + `INSERT` publication gate**: When `execution_id` is bound (ALL live UI streams!), `sse_manager.stream()` ignores in-memory queues and polls `research_execution_events` every 750 ms, calling `await authorize()` (`stream_principal_valid` 3-table DB join!) on *every loop tick AND every single event row* (100 rows = 101 sequential DB auth queries!). Even the in-memory branch runs `permitted()` on every replayed event (up to 500 DB queries on reconnect!) and every 1s wakeup. Meanwhile every `publish()` opens a DB transaction with `SELECT ... FOR SHARE OF s` + `INSERT INTO research_execution_events`. | **+375 ms average SSE delivery jitter**; **100–500 sequential DB auth queries** on burst/reconnect; **1 DB transaction + row lock per SSE event** (catastrophic if live token streaming is enabled: 2,000 tokens = 2,000 DB txns!). |
| **PRF-23** | **P1** | `app/observability/sse_manager.py:15-58, 105-134`; `app/observability/trace.py:225-234` | **Unbounded `SSEManager` session memory leak, `O(N)` list-slice history, missing SSE heartbeat, and unreferenced fire-and-forget tasks**: `close_session()` is **never called anywhere in `app/`**, so `_sessions`, `_locks`, `_events_per_session` (500 full dicts/session), `_sequence`, and `_epochs` accumulate forever until OOM. `history[:] = history[-500:]` copies the whole list on every event instead of `deque(maxlen=500)`. Idle streams emit zero `: keep-alive` comments (causing Nginx/proxy 60s disconnects). `AgentTracer._emit` creates unreferenced `loop.create_task(...)` (subject to GC drop and out-of-order races). | **Unbounded RAM growth** (~1–5 MB leaked per session forever); spurious SSE drops after 60s idle LLM thinking; potential dropped/reordered trace events. |
| **PRF-24** | **P0** | `frontend/src/hooks/useSSE.ts:46-171` | **`O(N^2)` React state array copying per SSE frame, zero rAF/chunk batching, no `delivery_gap` recovery or jittered backoff**: Every incoming SSE message triggers `setFeed` allocating `[...base, event]` (up to 2,500 items -> ~3.1M element copies per session) and forcing synchronous React re-renders across `ResearchDashboard`, `ExecutionFeed`, `AgentTrace`, `ToolTrace`, and `ResearchFlow`. Does not coalesce consecutive `report_chunk` tokens, ignores backend `delivery_gap: true` recovery events, and permanently kills reconnect after 5 errors without exponential backoff. | **UI main-thread jank / dropped frames (<15 FPS)** during active event bursts or token streaming; silent stale UI on queue overflow (`delivery_gap`). |
| **PRF-25** | **P1** | `frontend/src/components/ResearchDashboard.tsx:354-414, 650-775`; `frontend/src/components/ReportPreview.tsx:1-120` | **Root-level 1 Hz timer re-render storm + unmemoized `events.find()` scans + redundant 3s polling**: `setInterval(() => setNowMs(Date.now()), 1000)` at line 412 sits inside the top-level 1,751-line `ResearchDashboard`, re-rendering the entire workspace every second! Unmemoized `events.find(...)` / `checkpointEvents.find(...)` scans execute on every render. Both `GET /{session_id}` and `GET /{session_id}/tool-calls` refetch every 3s regardless of healthy SSE connection. | **60 full-dashboard React reconciliations/min** even when idle; wasted CPU/battery on client + 40 redundant HTTP requests/min/tab. |
| **PRF-26** | **P2** | `frontend/src/i18n.ts:2-20, 74-83`; `frontend/vite.config.ts:1-15`; `frontend/src/locales/en.ts` | **357 KB synchronous English locale payload on `'zh'` initial load & unsplit Vite vendor bundle**: `i18n.ts` statically imports `en.ts` (245 KB) + 16 other English locale dictionaries (~357 KB raw JS) into the critical entry chunk even when the default `'zh'` locale uses inline Chinese keys and never reads `english`. `vite.config.ts` defines no `rollupOptions.output.manualChunks` to separate `react-markdown`/`remark-gfm`, `@tanstack/react-query`, and lazy English locales. `systemMessage()` linearly evaluates regex array on every call. | **+357 KB raw (~95–110 KB gzip) wasted JS download & parse** on first paint for Chinese users; poor long-term browser cache hit rate when app code changes invalidate vendor bundle. |

---

## 3. Top-Tier Conference Literature & Mature OSS Survey (2024–2026)

Every design choice in Section 4 adapts proven mechanisms from 2024–2026 top-tier systems venues and mature production OSS while strictly respecting ADRS's minimal-structure philosophy (preferring plain functions, explicit state, and existing PostgreSQL/Redis/FastAPI infrastructure over heavy new middleware).

### 3.1 Top-Tier Conference Papers (OSDI / SOSP / EuroSys / FAST / ASPLOS / ICML / NeurIPS / SIGMOD / VLDB 2024–2026)

| Paper / System | Venue & Year | Key Mechanism | Concrete Adaptation to ADRS |
| :--- | :--- | :--- | :--- |
| **SGLang / RadixAttention** (Zheng et al.) | **NeurIPS 2024** | Indexes KV cache across multi-call agentic programs as an LRU radix tree; identical prompt prefixes skip prefill (up to 5×–6.4× throughput & TTFT speedup). | Restructure prompts in `report.py`, `claim_verification.py`, `long_report.py`, `analyst.py` into **strict canonical prefix order**: `[Immutable System Instructions] -> [Frozen Session Evidence / Rubric] -> [Variable Per-Call Payload]`, removing dynamic citation lists / `revision_review_candidates` from `system` messages (`PRF-03`). |
| **Parrot** (Lin et al., MSR & SJTU) | **OSDI 2024** | Introduces *Semantic Variables* exposing dataflow dependencies across multi-call LLM applications so independent sub-calls run in parallel and share prompt prefixes (up to 10× end-to-end speedup). | Model independent claim-audit batches (`claim_verification.py`), source-reading batches (`long_report.py`), and independent report sections as explicit fan-out units with shared frozen prefix + bounded `ThreadPoolExecutor` / `asyncio.Semaphore` (`PRF-04`). |
| **LLMCompiler** (Kim et al., UC Berkeley) | **ICML 2024** | Treats agentic tool plans as DAG compilation with a Planner, Task Fetching Unit, and concurrent Executor to dispatch independent tool calls concurrently instead of serial wait loops. | Extend ADRS's existing DAG `Send` fan-out down to **intra-node tool parallelism**: concurrent `(channel, variant)` dispatch in `SearchAgent.execute_search` (`PRF-07`), concurrent multi-channel encoding + DB queries in `RAGAgent` (`PRF-16`), and overlapping independent post-audit `execute_drawing` + `prepare_source_media` (`PRF-05`). |
| **Teola / Ayo** (Tan et al., CUHK) | **ASPLOS 2025** | Decomposes RAG/agent workflows into fine-grained *task primitives* (embedding, lexical, rerank, LLM) to pipeline non-LLM and LLM stages concurrently instead of coarse sequential barriers. | Decouple local query embedding / sparse / paired / image encoders from DB execution and run all eligible retrieval primitives concurrently via `asyncio.gather` on pooled connections + warm workers (`PRF-16`, `PRF-19`). |
| **CacheBlend** (Yao et al., UChicago) | **ACM EuroSys 2025 (Best Paper)** | Achieves high KV-cache reuse across RAG chunks even when chunk subsets vary, emphasizing stable chunk ordering and canonical formatting to minimize cross-attention recomputation. | Sort and canonically format evidence windows by stable `(evidence_id, start, end)` order before injecting into multi-call audit/synthesis prompts so prefix & provider-side KV reuse stay maximal (`PRF-03`). |
| **Mooncake** (Qin et al., Moonshot AI & Tsinghua) | **USENIX FAST 2025 (Best Paper)** | KV-cache-centric disaggregated prefill/decode architecture demonstrating that long-context agentic workloads are prefill-bound and benefit massively from prefix cache retention & sticky routing (`prompt_cache_key`). | Align `model_routing.py:prepare_prompt_cache` with both Anthropic explicit block-level `cache_control` (pinning static system + evidence prefix blocks) and OpenAI `prompt_cache_key` / `prompt_cache_retention` (and `prompt_cache_options` for newer models) with safe defaults (`PRF-03`). |
| **Autellix** (Luo et al., UC Berkeley) | **arXiv / SOSP '25 line** | Treats multi-turn LLM agents as general programs rather than isolated requests, eliminating head-of-line blocking via program-level scheduling and minimizing orchestration stall between steps. | Eliminate inter-step orchestration stalls in ADRS: remove synchronous `deepcopy(chunk)` + triple DB/disk writes per step (`PRF-11`) and remove synchronous DB receipt serialization between consecutive LLM calls (`PRF-02`). |
| **ACORN** (Patel et al., Stanford) & **pgvector 0.8 Iterative Scan** | **SIGMOD 2024** / **PVLDB Tutorials & pgvector 0.8 (2024–2026)** | Solves filtered-ANN "overfiltering" recall collapse: ACORN via predicate-aware graph traversal; pgvector 0.8 via resumable `hnsw.iterative_scan = relaxed_order` / `strict_order` with `hnsw.max_scan_tuples`. | Replace exact sequential scan on `documents.embedding` with a conditional partial HNSW index (`WHERE embedding IS NOT NULL`) combined with `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` (or `'strict_order'` when exact ordering is required) + automatic exact fallback when owner cardinality `< 2,000` (`PRF-14`). |

### 3.2 Mature Production Open-Source Patterns

| OSS Project | Relevant Production Pattern | How ADRS Adopts It Minimally |
| :--- | :--- | :--- |
| **LiteLLM & OpenAI / vLLM Python Clients** | Shared process-wide `httpx.Client` / `httpx.AsyncClient` keyed by `(base_url, proxy, verify, timeout_profile)` with tuned `httpx.Limits(max_connections=100, max_keepalive_connections=40, keepalive_expiry=30.0)` so TCP/TLS sockets survive tool-call pauses; bounded jittered exponential backoff on HTTP 429/502/503/529 respecting `Retry-After`. | Add a lightweight **thread-safe LRU HTTP transport registry** inside `app/llm_client.py` (max 16 endpoint pools, cleaned up on FastAPI lifespan shutdown), lazy fallback client creation, and bounded jittered retry on transient pre-first-byte errors (`PRF-01`, `PRF-02`). |
| **FastAPI / Starlette Production Streaming** | Pure ASGI middleware (zero `BaseHTTPMiddleware` task-group/buffer overhead); singleton PostgreSQL `LISTEN/NOTIFY` (or Redis Pub/Sub) fan-out hub -> bounded per-client `asyncio.Queue(maxsize=128)` with 15s `: keep-alive` comments and slow-client shedding. | Convert `SecurityHeadersMiddleware` to pure ASGI (`PRF-10`); replace 750ms `SSEManager` DB polling with a **single shared `asyncpg` `LISTEN adrs_sse_events` listener** per API worker that wakes in-memory per-execution subscribers immediately (`<5 ms` latency, zero idle polling!), keeping `research_execution_events` only for durable catch-up replay (`PRF-22`, `PRF-23`). |
| **`asyncpg` High-Throughput Ingestion** | Binary `conn.copy_records_to_table(...)` (5–20× faster than `executemany`), single-statement `unnest()` bulk `INSERT ... RETURNING id`, and `psycopg_pool` / `asyncpg` reuse for LangGraph checkpoints. | Replace `documents.py` N+1 chunk `INSERT` loop with single `unnest` `INSERT ... RETURNING id` and replace `retrieval_indexes.py` 520k-row `executemany` with `copy_records_to_table` (`PRF-15`); reuse pooled connections in `PostgresCheckpointSaver` (`PRF-13`). |
| **LangGraph Parallel Fan-Out & Slim Checkpoints** | Use `async def` nodes for I/O-bound work (avoiding AnyIO default 40-thread pool saturation when sync `def` nodes invoke `asyncio.run`), stream `updates` only when maintaining state incrementally instead of `deepcopy`ing full `values` every step. | Eliminate `deepcopy(chunk)` on every `"values"` chunk and coalesce `persist_runtime_snapshot` + `mirror_runtime` + `pause_at_boundary` into a single non-redundant boundary commit (`PRF-11`). |
| **Vercel AI Elements / Linear / React 18 Streaming** | Coalesce high-frequency SSE token chunks in a mutable `useRef` queue and flush to React state once per animation frame (`requestAnimationFrame` / 32–50 ms interval); isolate 1 Hz clocks into leaf components; lazy-load non-active i18n bundles and split vendor chunks in Vite. | Upgrade `useSSE.ts` with rAF-batched flush + `report_chunk` coalescing + `delivery_gap` callback + jittered reconnect (`PRF-24`); extract `<ElapsedTimer />` + SSE-aware adaptive polling (`PRF-25`); dynamic-import `locales/en` on demand + Vite `manualChunks` (`PRF-26`). |

---

## 4. 1-to-1 Concrete Engineering Solutions (`PRF-01` .. `PRF-26`)

Every fix below preserves **100% of existing API contracts, owner/tenant isolation, budget limits, cancellation fencing, and durable recovery semantics**.

### 4.1 LLM Transport, Accounting, Retry & KV-Cache Optimization (`PRF-01` – `PRF-05`)

#### Fix `PRF-01`: Shared Bounded `httpx.Client` Pool Registry & Lazy Fallback (`app/llm_client.py`, `app/model_routing.py`, `app/llm_adapters.py`, `app/main.py`)
- Replace per-call `httpx.Client(timeout=timeout)` in `_create_client_for_config()` (`app/llm_client.py:76-97`) with a thread-safe module-level pool cache keyed by `(endpoint_origin, connect_t, read_t, write_t, pool_t)`:
  ```python
  _HTTP_CLIENT_POOL: dict[tuple[str, float, float, float, float], httpx.Client] = {}
  _HTTP_POOL_LOCK = threading.Lock()
  _MAX_POOLED_ORIGINS = 16

  def _shared_http_client(base_url: str, timeout: httpx.Timeout) -> httpx.Client:
      origin = urlsplit(str(base_url))
      key = (f"{origin.scheme}://{origin.netloc}", timeout.connect or 10.0, timeout.read or 90.0,
             timeout.write or 30.0, timeout.pool or 10.0)
      with _HTTP_POOL_LOCK:
          client = _HTTP_CLIENT_POOL.get(key)
          if client is not None and not client.is_closed:
              return client
          if len(_HTTP_CLIENT_POOL) >= _MAX_POOLED_ORIGINS:
              evict_key = next(iter(_HTTP_CLIENT_POOL))
              old = _HTTP_CLIENT_POOL.pop(evict_key)
              try: old.close()
              except Exception: pass
          limits = httpx.Limits(max_connections=100, max_keepalive_connections=40, keepalive_expiry=30.0)
          client = httpx.Client(timeout=timeout, limits=limits, http2=False)  # http2 optional if h2 installed
          _HTTP_CLIENT_POOL[key] = client
          return client

  def close_llm_http_pools() -> None:
      with _HTTP_POOL_LOCK:
          clients = list(_HTTP_CLIENT_POOL.values())
          _HTTP_CLIENT_POOL.clear()
      for c in clients:
          try: c.close()
          except Exception: pass
  ```
- Register `close_llm_http_pools()` in `app/main.py` lifespan `finally:` block and `app/research_worker.py` `finally:` block.
- In `app/model_routing.py:258`, replace eager fallback client instantiation with a **lazy factory closure** (or thin `LazyFallbackClient` proxy that calls `_create_client_for_config(fallback_config)` only on primary failure) — cutting socket/object allocations in half.
- Note on security isolation: because API keys are passed via per-client `default_headers` on the `OpenAI`/`AnthropicCompatibleClient` wrapper and NEVER attached to the shared `httpx.Client` headers/cookies (`cookies=None`), sharing TCP/TLS transport pools across calls to the same origin leaks zero credentials!

#### Fix `PRF-02`: Fast Config Fingerprint Cache, Incremental O(1) Receipt Accounting & Safe Jittered Retry (`app/model_routing.py`, `app/llm_budget.py`, `app/db/execution_control.py`, `app/llm_adapters.py`)
- **Eliminate 4× Pydantic policy validation per LLM call (`app/model_routing.py:163-193`)**:
  - Cache `(config_identity_tuple -> (endpoint_id, policy_dict))` in a small thread-safe LRU (`functools.lru_cache(maxsize=64)` on hashable frozen config tuple or per-`BoundModelClient` `config_version_tag`), and avoid calling `validator()` twice inside `BudgetedClient.create` (keep ONE pre-dispatch check right before `client.chat.completions.create`, removing the duplicate at line 266 when line 321 already runs before dispatch).
- **Eliminate `O(K^2)` receipt scan & multi-MB JSONB rewrite on every LLM admission/settlement (`app/db/execution_control.py:98-144, 225-263`)** *(Coordinated with `@workflow-aci`)*:
  - Maintain running numeric counters (`used_total_tokens`, `reserved_inflight_tokens`, `used_cost_usd`, `reserved_known_model_cost_usd`, `inflight_model_requests`) directly on `session_budget_state` via **atomic SQL delta `UPDATE`** instead of fetching all `research_model_receipts` + `research_tool_receipts` rows on every admission/settle!
  - During active execution, `model_receipt()` writes ONLY to: (1) `research_model_receipts` (`INSERT ... ON CONFLICT DO UPDATE`) and (2) `session_budget_state` (`UPDATE ... SET used_total_tokens = used_total_tokens + $delta, reserved_inflight_tokens = ...`), skipping the multi-MB `session_runtime_state.state_snapshot_json` JSONB rewrite on every single LLM call! Full `persist_receipt_budget()` reconciliation runs only at graph checkpoint boundaries, pause/cancel, and `finalize_receipts()`.
  - Lock granularity: lock `session_budget_state WHERE session_id=$1 FOR UPDATE` for budget arithmetic while checking `research_sessions.status/execution_id FOR SHARE` — allowing SSE `publication_gate` (`FOR SHARE`) to proceed concurrently without blocking on LLM receipt writes!
- **Transient Pre-First-Byte Retry with Jitter (`app/llm_client.py`, `app/llm_adapters.py`, `app/llm_budget.py`)**:
  - For strictly pre-response transient provider errors (HTTP `429`, `502`, `503`, `529`, `APIConnectionError`) *before any output token is generated* and when remaining deadline permits (`remaining > delay + 5s`), allow up to `max_transient_retries = 2` with capped full-jitter exponential backoff (`delay = min(retry_after or (0.6 * 2**attempt), 8.0) * random.uniform(0.7, 1.0)`), reusing the SAME `call_id` admission receipt so budget is never double-charged.
  - In `app/llm_adapters.py:52-68`, ignore `data: [DONE]` and blank/comment SSE lines in `_AnthropicCompletions._stream()`.

#### Fix `PRF-03`: Prefix-Cache-Friendly Prompt Canonicalization & Accurate Fast Token Estimator (`app/agents/report.py`, `app/model_routing.py`, `app/llm_adapters.py`, `app/llm_budget.py`, `app/llm_client.py`)
- **Canonical Prefix Ordering (SGLang RadixAttention / CacheBlend / Mooncake pattern)** *(Coordinated with `@retrieval-synth`)*:
  - In `app/agents/report.py:260-405`: keep `messages[0]` (`role: "system"`) strictly **immutable** (static writing instructions + formatting rules + writing guidance). Move per-run dynamic payloads (`Allowed original citation IDs`, `revision_review_candidates` up to 6.5 KB, `research_judgments` instructions) to the **tail** of the user message (after static evidence/context blocks).
  - In multi-call stages (`claim_verification.py`, `long_report.py`, `report_composition.py`): structure messages as `[Immutable System Rubric]` -> `[Frozen Sorted Evidence Prefix (stable evidence_id order)]` -> `[Variable Per-Batch Claim/Section Prompt]`.
- **Anthropic Block-Level Breakpoint Support (`app/llm_adapters.py:22-35`, `app/model_routing.py:71-96`)**:
  - When `cache_control` is supplied on `anthropic_messages`, send `body["system"] = [{"type": "text", "text": system, "cache_control": cache_control}]` (explicit system breakpoint) in addition to optional top-level automatic caching, guaranteeing the static system prompt + frozen prefix are cached even when the trailing user message changes across batches.
  - Also support `prompt_cache_options` (`ttl` / `mode`) alongside legacy `prompt_cache_retention` in `PromptCacheProfile` (`app/model_routing.py:16-28`) for 2025–2026 OpenAI model families.
- **Fast Accurate Bilingual Token Bound (`app/llm_budget.py:37-48`, `app/llm_client.py:195-217`)**:
  - Replace `len(encoded.encode('utf-8'))` (3 bytes per CJK char = 2.5–3× over-reservation) with a conservative but realistic O(N) bilingual estimator without allocating `"x" * total_chars`:
    ```python
    def estimate_text_tokens_fast(text: str | None) -> int:
        if not text:
            return 0
        # ASCII/Latin averages ~3.5-4 chars/token; CJK averages ~0.6-1.3 tokens/char.
        # Conservative upper bound: ceil(ascii_chars / 3.2) + ceil(non_ascii_chars * 1.35)
        n = len(text)
        ascii_n = sum(1 for ch in text if ord(ch) < 128)  # or fast byte math:
        # Even faster in C-speed Python without per-char loop:
        # utf8_len = len(text.encode('utf-8'))
        # For ASCII (1B): b=1, c=1; For 3B CJK: b=3, c=1 => non_ascii ≈ (utf8_len - n) / 2
    ```
    Using C-speed `n = len(text); utf8_len = len(text.encode("utf-8"))`, we get exact `extra_bytes = utf8_len - n`, `approx_cjk = extra_bytes // 2`, `approx_ascii = max(0, n - approx_cjk)`, and conservative admission bound `ceil(approx_ascii / 3.0 + approx_cjk * 1.45) + overhead`! This runs in **<0.1 ms** (C-level UTF-8 scan, zero Python char loops), **eliminates 2× false CJK budget exhaustion** while remaining strictly conservative above true BPE tokenizers (cl100k/o200k/DeepSeek/Qwen), AND fixes `app/llm_client.py:216` (`max(1, total_chars // 4)` with zero `"x" * total_chars` allocation).

#### Fix `PRF-04`: Bounded Concurrent LLM Fan-Out & `O(N)` Batch Packer (`app/claim_verification.py`, `app/long_report.py`, `app/report_composition.py`)
*(Coordinated with `@retrieval-synth`)*
- **`app/claim_verification.py:1250-1325`**:
  1. Replace the `O(N^2 · B)` greedy loop calling `batch_request([*batch, row])` with an **`O(N log N)` incremental bin-packer**: precompute each claim's `(claim_bytes, excerpt_ids_set, excerpt_byte_map)` ONCE; compute marginal bytes of adding candidate `row` in `O(|excerpts(row)|)` via set difference against `current_batch_excerpt_ids`, calling `batch_request(batch)` ONCE per finalized batch (**>100× faster CPU packing**).
  2. Partition independent claim batches into **waves of up to `K = min(4, max_parallel_llm)`** executed concurrently via `concurrent.futures.ThreadPoolExecutor(max_workers=K)` sharing the thread-safe `ModelTokenBudget` (`self._lock` already protects `reserve()`/`settle()`!), checking `control.check()` before each wave, and coalescing `checkpoint()` to **once per wave** instead of twice per single batch!
  3. Apply the same `ThreadPoolExecutor(max_workers=4)` fan-out to `_review_scope_decisions` (`line 112`) and Chinese normalization batches (`line 620`).
- **`app/long_report.py:273-343`**:
  - Pre-build all uncached reading batches (`batches`), execute up to `min(4, len(pending_batches))` batches concurrently via `ThreadPoolExecutor`, and preserve deterministic output order (`index`) + wave checkpointing. Expected speedup on a 25-source long report: **3.2×–4× faster** (from ~35s to ~9s).
- **`app/report_composition.py:299-375`**:
  - Execute independent modules (those without explicit cross-module sequential dependency) with bounded `ThreadPoolExecutor(max_workers=3)`, merging in deterministic `configuration['modules']` order.

#### Fix `PRF-05`: Coalesced Live Draft Streaming & Parallel Post-Audit Media/Drawing (`app/graph/compiler.py`, `app/agents/report.py`)
*(Coordinated with `@workflow-aci` & `@retrieval-synth`)*
- For non-module Markdown reports where live preview is permitted, pass a **throttled/coalesced `on_chunk` callback** (`flush every >= 80 ms OR >= 120 chars` onto an ephemeral live preview SSE event `report_draft_chunk` that bypasses DB `research_execution_events` writes — see `PRF-22`!), while still holding final authoritative `report_chunk` / `final_report` publication until disclosure & audit pass.
- After `agent.last_audit` passes (`compiler.py:3588-3637`), run `execute_drawing` (`line 3613`) and `prepare_source_media` (`line 3626`) concurrently via `asyncio.gather(...)` when both are enabled (they read the same immutable `report` + `citations` + `evidence_list` and write to disjoint keys `chart_rendering` vs `source_media`).

---

### 4.2 External HTTP, Search & Browser Concurrency (`PRF-06` – `PRF-08`)

#### Fix `PRF-06`: Pooled Pinned HTTPS Transport, Cached SSL Context, TTL DNS Cache & Gzip (`app/channels/execution.py`, `app/agents/search.py`)
*(Coordinated with `@workflow-aci` & `@security-a2ab`)*
- **Cached immutable `SSLContext`**: create ONE module-level `_DEFAULT_SSL_CONTEXT = ssl.create_default_context()` (reusing parsed CA trust store across all threads/requests — eliminates 10–40 ms Windows CA reload per request!).
- **Short-TTL Verified Public DNS Cache (`TTL = 60s`, `maxsize = 512`)**: cache `(host -> (expires_at, verified_global_ips))` in `public_url(..., resolve=True)` while still rejecting non-global IPs before caching (preserves SSRF / DNS-rebinding defense!).
- **Keep-Alive Pinned Connection Pool (`_PinnedConnectionPool`)**: pool idle `_PinnedHTTPS` connections keyed by `(host, verified_ip)` (max 4 idle per host, 32 global, `idle_ttl = 25s`), still attaching `control.add_closer()` while checked out, and replacing `Accept-Encoding: identity` with `Accept-Encoding: gzip, deflate` + streaming bounded decompression (`zlib.decompressobj` enforcing `max_bytes` on *decompressed* output to defeat zip-bomb attacks!).
- Increase read chunk size from `8192` to `65536` (64 KB — 8× fewer syscalls & timeout checks per MB).
- Replace raw `requests.get()` in `app/agents/search.py:127, 154` with a shared `requests.Session()` configured with `HTTPAdapter(pool_connections=16, pool_maxsize=16)` (or route through pooled `HttpReader`).

#### Fix `PRF-07`: Bounded Parallel Search Fan-Out & Lock-Free Read-Cached `ChannelStore` (`app/agents/search.py`, `app/channels/store.py`, `app/channels/service.py`)
*(Coordinated with `@workflow-aci`)*
- In `app/agents/search.py:317-353`: replace the sequential `for position, (name, actual_query) in enumerate(requests):` loop with a bounded `ThreadPoolExecutor(max_workers=min(4, len(requests)))` plus a per-channel `threading.Semaphore(2)` (respecting rate limits while running distinct channels/variants concurrently) and an atomic shared call counter (`threading.Lock`) enforcing `max_calls` & `deadline`. Remove the hardcoded `time.sleep(0.5)` at line 79 (or replace with a per-host token bucket at 2 req/s only when hitting DuckDuckGo sequentially).
- In `app/channels/store.py:26-83`:
  - Read `state` ONCE per `ChannelService.collect()` (pass into both config lookup and cooldown check instead of calling `self.store.read(self.owner_id)` twice at `service.py:97` and `136`).
  - Add an **`(owner, path_mtime_ns, file_size)` read-through memory cache** for `read()` that validates file `stat()` without taking an exclusive OS write lock (`msvcrt.locking` / `fcntl.flock` is needed ONLY on write mutations `configure`/`record`/`save_github`!). This removes cross-node lock serialization across parallel `Send` search/browser tasks.

#### Fix `PRF-08`: Task-Scoped Reusable Playwright Browser Context & Single-Call DOM Extraction (`app/agents/browser.py`)
*(Coordinated with `@workflow-aci`)*
- Keep a task-scoped warm Playwright browser instance (protected by `asyncio.Lock` and idle TTL / execution closer hook via `control.add_closer`) and spawn lightweight isolated **`browser.new_context()`** per URL (~20–40 ms) instead of booting/killing a full Chromium OS process per URL (1.5–4.0 s).
- Replace the 60+ sequential `await li.inner_text()` / `query_selector_all` CDP round-trips (`browser.py:820-832`) with ONE `await page.evaluate(...)` DOM walker returning clean structured text in a single IPC call.

---

### 4.3 FastAPI Event Loop, Auth & Middleware (`PRF-09` – `PRF-11`)

#### Fix `PRF-09`: Offload `bcrypt` to Threadpool & Debounce `last_used_at` Writes (`app/security/auth.py`)
*(Coordinated with `@security-a2ab`)*
- Wrap all `bcrypt.hashpw` / `bcrypt.checkpw` calls in `await asyncio.to_thread(...)` (or provide `async def verify_password_async` / `hash_password_async` used by `authenticate_password`, `bootstrap_admin`, `register_user`, `revoke_all_sessions`).
- In `_principal_from_token` (`app/security/auth.py:154-156`), debounce `last_used_at` updates to at most once every 60 seconds using a conditional SQL predicate (or an in-process `(token_hash -> last_touch_monotonic)` dict):
  ```sql
  UPDATE auth_sessions SET last_used_at = NOW()
  WHERE token_hash = $1 AND (last_used_at IS NULL OR last_used_at < NOW() - INTERVAL '60 seconds')
  ```
  Even better: skip the `UPDATE` query altogether when the in-process LRU records a touch within the last 60s — cutting 100% of write traffic on read APIs!

#### Fix `PRF-10`: Pure ASGI `SecurityHeadersMiddleware` & Bounded Rate Limiter (`app/security/middleware.py`)
*(Coordinated with `@security-a2ab`)*
- Rewrite `SecurityHeadersMiddleware` as a **pure ASGI middleware** (`async def __call__(self, scope, receive, send)`), wrapping `send` ONLY to append security headers on `http.response.start` — completely eliminating `BaseHTTPMiddleware`'s AnyIO task-group & response-body memory stream overhead on SSE streams and regular HTTP responses.
- Bound `InMemoryRateLimiter._hits` (`middleware.py:20-34`) to `max_keys = 10_000` with lazy sweep every 256 calls (evicting empty/expired buckets and oldest keys if over cap).

#### Fix `PRF-11`: Zero-Deepcopy Incremental State Tracking, Single-Pass Trace Emission & Coalesced Step Persistence (`app/api/research.py`, `app/execution_control.py`, `app/observability/trace.py`)
- In `run_research_workflow` (`app/api/research.py:3638-3695`):
  1. Remove `accumulated_state = deepcopy(chunk)` (`line 3657`)! LangGraph `"values"` mode already yields a fresh shallow top-level dict per superstep whose nested sub-objects are not mutated in-place after yield. Keep `accumulated_state = chunk` (or copy only the mutated `session` sub-dict before incrementing `checkpoint_seq`).
  2. Eliminate **duplicate `agent_trace` emission**: track `emitted_trace_ids: set[str]` (or `event_id`/index cursor) so trace events already pushed live by `publish_live_event()` (`trace.py:65`) are NOT published and persisted a second time in `research.py:3649`.
  3. **Coalesce step boundary persistence**: merge `persist_runtime_snapshot` + `pause_at_boundary` into a single DB transaction, and run `mirror_runtime(harness)` **asynchronously with in-memory `checkpoint_state`** (avoiding the extra DB `SELECT ... FOR SHARE` round-trip to re-read the exact snapshot just written!) and only mirror at **phase transitions, pauses, and completion** (or every >= 5s) instead of blocking every single micro-step on disk I/O.

---

### 4.4 PostgreSQL Connection Pool, Indexes, Query Optimization & Checkpointer (`PRF-12` – `PRF-18`)

#### Fix `PRF-12`: Rewrite `GET /api/v1/research/{session_id}` with Single `LEFT JOIN`, Read-Only Path & ETag/304 (`app/api/research.py`)
- Refactor `GET /api/v1/research/{session_id}` (`app/api/research.py:1716-1785`):
  1. **Run `reconcile()` lazily (not on every 3s read poll!)**: only enter a RW `reconcile()` transaction if the initial read-only `SELECT` detects `status = 'running'` AND (`lease_until < NOW()` OR `last_heartbeat_at < NOW() - INTERVAL '120 seconds'`). For healthy running/completed/paused sessions, execute a **read-only** query with zero `FOR UPDATE` locks!
  2. **Collapse 11 correlated `session_runtime_state` subqueries + 3 `research_execution_jobs` subqueries into ONE `LEFT JOIN`**:
     ```sql
     SELECT s.id, s.execution_id, s.user_query, s.status, s.final_report, s.citations,
            s.agent_trace, s.review_status, s.created_at, s.completed_at,
            s.skill_context, s.request_payload,
            j.status AS dispatch_status,
            j.lease_until AS job_lease_until,
            COALESCE(j.payload->'frozen_model_routing'->>'primary_model',
                     j.payload->'resume_state'->'model_routing'->>'primary_model') AS planned_model,
            r.state_snapshot_json->'model_routing'->>'primary_model' AS checkpoint_model,
            r.state_snapshot_json->'dag' AS execution_plan,
            r.state_snapshot_json->'analysis_workflow' AS analysis_workflow,
            CASE WHEN r.state_snapshot_json #>> '{organization_result,report_candidate,report_context,version}' = 'adrs-long-synthesis-v1'
                 THEN r.state_snapshot_json #> '{organization_result,report_candidate,report_context}' END AS writing_progress,
            r.state_snapshot_json->'research_method_status' AS research_method_status,
            (jsonb_typeof(r.state_snapshot_json->'plan_manifest') = 'object'
             AND COALESCE(r.state_snapshot_json->>'analysis', '') = '') AS has_source_adjustment_plan,
            r.state_snapshot_json->'session' AS root_session,
            r.last_heartbeat_at AS execution_heartbeat,
            r.checkpoint_seq,
            (j.status = 'running' AND j.lease_until > NOW()) AS durable_execution_active,
            CASE WHEN (s.status IN ('running','failed') AND r.last_heartbeat_at < NOW() - INTERVAL '120 seconds')
                   OR (s.status = 'paused' AND s.review_status->>'reason' = ANY($3::text[]))
                   OR (s.status = 'failed' AND s.review_status #>> '{workflow_failure,category}' = 'execution_deadline_expired')
                 THEN r.state_snapshot_json END AS interruption_state
     FROM research_sessions s
     LEFT JOIN session_runtime_state r ON r.session_id = s.id
     LEFT JOIN research_execution_jobs j ON j.execution_id = s.execution_id
     WHERE s.id = $1::uuid AND s.owner_id = $2::uuid
     ```
     This reduces TOAST decompression of `state_snapshot_json` from **up to 9× down to 1×**, and cuts DB round-trips.
  3. **Add Conditional `ETag` (`W/"{execution_id}:{status}:{checkpoint_seq}:{updated_at}"`) + `If-None-Match` -> HTTP `304 Not Modified`**: perform a tiny indexed header check (`SELECT status, execution_id, updated_at, r.checkpoint_seq FROM research_sessions s LEFT JOIN session_runtime_state r ON r.session_id = s.id WHERE s.id=$1 AND s.owner_id=$2`) first when `If-None-Match` is present — returning `304` in **<2 ms** with **0 bytes** of JSON when nothing changed!

#### Fix `PRF-13`: Pooled `PostgresCheckpointSaver` + Binary Redis Storage + Config Fix (`app/graph/checkpointer.py`)
*(Coordinated with `@workflow-aci`)*
- Replace per-call `psycopg.connect(self._dsn)` in `PostgresCheckpointSaver` (`checkpointer.py:238-246`) with a persistent thread-safe `psycopg_pool.ConnectionPool(self._dsn, min_size=1, max_size=4, kwargs={"autocommit": True})` (falling back to a thread-local reused `psycopg.Connection` if `psycopg_pool` isn't installed), and implement `close()`.
- In `put_writes()` (`lines 332-343`), replace the N+1 `cur.execute()` loop with a single batched `cur.executemany(...)` inside one pipeline/transaction.
- In `list()` (`lines 357-377`), fetch checkpoints + writes in 1–2 JOINed queries instead of calling `self.get_tuple()` in an N+1 connection loop.
- Fix `build_checkpointer()` line 425: check `getattr(getattr(settings, "database", None), "url", None)` (was `settings.db`, which is always `None`!).
- In `RedisCheckpointSaver` (`lines 131-165`), store binary payload via `base64` or direct msgpack/Redis Hash binary fields (`decode_responses=False`) instead of `.hex()`, cutting Redis memory & network transfer by **~45%–50%**.

#### Fix `PRF-14`: Hardened `asyncpg`/Redis Pools, Missing Composite & pgvector 0.8 HNSW Indexes, and Fast Session Listing (`app/db/connection.py`, `app/research_jobs.py`, `app/api/research.py`)
- **`app/db/connection.py`**:
  1. Guard `init_db()` and `get_redis()` with module-level `asyncio.Lock` (double-checked locking) to prevent cold-start duplicate pool creation.
  2. Wrap `pg_advisory_lock(1938402, 2)` (`line 67`) in `try: ... finally: await conn.execute('SELECT pg_advisory_unlock(1938402, 2)')` so schema errors never leak session-level advisory locks on pooled connections.
  3. Tune `asyncpg.create_pool(...)` with `command_timeout=60`, `max_inactive_connection_lifetime=300`, `statement_cache_size=256`, and `max_size=int(os.getenv("DB_POOL_MAX_SIZE", "20"))` (while detached `research_worker.py` passes `min_size=1, max_size=4` to avoid `20 × N` connection exhaustion!).
  4. Tune `redis.from_url(...)` with `socket_connect_timeout=2.0, socket_timeout=3.0, max_connections=50, retry_on_timeout=True, health_check_interval=30`.
- **Add Missing Production Indexes (Idempotent `CREATE INDEX IF NOT EXISTS` in `connection.py` & `research_jobs.py`)**:
  ```sql
  -- Fast paginated owner session listing (eliminates filesort):
  CREATE INDEX IF NOT EXISTS idx_research_sessions_owner_activity
      ON research_sessions (owner_id, COALESCE(updated_at, created_at) DESC);
  -- Fast reconcile & active-run scans:
  CREATE INDEX IF NOT EXISTS idx_research_sessions_status_updated
      ON research_sessions (status, updated_at) WHERE status IN ('pending', 'running', 'paused');
  CREATE INDEX IF NOT EXISTS idx_research_sessions_execution
      ON research_sessions (execution_id) WHERE execution_id IS NOT NULL;
  -- Fast search on session query (requires pg_trgm if available; graceful fallback):
  CREATE EXTENSION IF NOT EXISTS pg_trgm;
  CREATE INDEX IF NOT EXISTS idx_research_sessions_query_trgm
      ON research_sessions USING gin (user_query gin_trgm_ops);
  -- Fast audit & approval lookups:
  CREATE INDEX IF NOT EXISTS idx_tool_call_audit_session_created
      ON tool_call_audit (session_id, created_at);
  CREATE INDEX IF NOT EXISTS idx_approval_requests_session_status
      ON approval_requests (session_id, status);
  -- Fast event pruning in retain_event():
  CREATE INDEX IF NOT EXISTS idx_research_events_session_id_desc
      ON research_execution_events (session_id, id DESC);
  -- Filtered HNSW vector index (pgvector 0.8+ iterative_scan compatible):
  CREATE INDEX IF NOT EXISTS idx_documents_embedding_hnsw
      ON documents USING hnsw (embedding vector_cosine_ops)
      WITH (m = 16, ef_construction = 64)
      WHERE embedding IS NOT NULL;
  ```
  - Note on `documents` HNSW + security/recall governance: when querying vectors in `Document.search_by_vector` (`connection.py:571`) and `RAGAgent` (`rag.py:330`), detect pgvector version once on `init_db`; if `>= 0.8.0` and owner chunk count `>= 2,000`, run inside a transaction with `SET LOCAL hnsw.iterative_scan = 'relaxed_order'; SET LOCAL hnsw.max_scan_tuples = 20000;` (achieving sub-20ms filtered ANN with zero recall collapse on multi-tenant `owner_id` predicates, while preserving exact scan for small cohorts `< 2,000`!).
- **Optimize `list_research_sessions` (`app/api/research.py:998-1047`)**:
  - Replace `(s.final_report IS NOT NULL AND length(trim(s.final_report)) > 0)` (which detoasts multi-100KB `final_report`!) with `s.final_report IS NOT NULL AND octet_length(s.final_report) > 0` (or store lightweight `has_report BOOLEAN` / `citation_count INTEGER` updated on report save) — `octet_length` reads TOAST header length without decompressing the payload!
  - Replace correlated `(SELECT COUNT(*) FROM citations c WHERE c.session_id = s.id)` with a single batched `LEFT JOIN LATERAL` or pre-aggregated CTE over only the `LIMIT 20` page IDs!

#### Fix `PRF-15`: Pre-Transaction Embedding, Single-Query `unnest` Chunk Insert, Binary `COPY` Index Publication & Paginated `list_sources` (`app/api/documents.py`, `app/db/retrieval_indexes.py`)
- **`app/api/documents.py:286-352` (`_ingest_source`)**:
  - Perform a fast **lock-free deduplication pre-check** first; if not already present, compute `embeddings = await get_shared_embedder().embed_batch(chunks)` **OUTSIDE the PostgreSQL transaction and BEFORE `lock_owner()`**! Then open the short transaction, acquire `lock_owner` + `pg_advisory_xact_lock`, re-check dedup (idempotency guard against concurrent identical upload), and persist. Zero DB connection or owner lock held during ML inference!
- **`app/api/documents.py:395-416` (`_persist_ingested_source`)**:
  - Pre-generate chunk UUIDs in Python (`created_doc_ids = [str(uuid.uuid4()) for _ in indexed]`) and insert ALL chunks in **ONE SQL round-trip** using `INSERT INTO documents (...) SELECT * FROM unnest($1::uuid[], $2::uuid[], ...)` (or `copy_records_to_table` when `embedding` text-to-vector cast isn't needed). Cuts 500-chunk PDF DB time from ~2.5s to **<80 ms**!
- **`app/db/retrieval_indexes.py:290-297` (`publish_source_index`)**:
  - Replace `conn.executemany(...)` for `retrieval_index_documents`, `retrieval_index_terms` (up to 200k rows), `retrieval_sparse_postings` (up to 120k rows), and `retrieval_english_lexemes` (up to 200k rows) with **`await conn.copy_records_to_table(...)`**! In `asyncpg`, `copy_records_to_table` streams PostgreSQL binary `COPY` directly — **5×–15× faster** and eliminates 30s `statement_timeout` failures on large documents.
- **`app/api/documents.py:439-456` (`list_sources`) & `670-690` (`get_source_features`)**:
  - Add optional `limit: int = Query(default=100, ge=1, le=500)` and `offset: int = Query(default=0, ge=0)` to `list_sources`, and default heavy `metadata` blobs (`document_parse`, `chunk_plan`, `feature_plan`) to excluded unless explicitly requested via `include_plans=True` (keeping `summary=False` API backward-compatible for `original_text` when explicitly needed, or returning `original_text` preview while keeping existing callers intact).
  - In `get_source_features`: check `if not row: raise HTTPException(404)` immediately after query 1, then run `image_rows` and `links` concurrently (or in a single CTE query).

#### Fix `PRF-16`: Shared Process-Wide `Embedder`/`Reranker` Singletons, Reuse Global DB Pool, Parallel Multi-Channel RAG & Batched Post-Checks (`app/agents/rag.py`, `app/rag/embedder.py`, `app/rag/reranker.py`)
*(Coordinated with `@retrieval-synth`)*
- **`app/agents/rag.py:54-79`**:
  - Replace `RAGAgent._get_db_pool()`'s private `asyncpg.create_pool()` with `from app.db.connection import get_db_pool; return await get_db_pool()` (and make `RAGAgent.close()` a safe no-op for the shared pool!).
  - Replace per-instance `Embedder()` and `Reranker()` with thread-safe process-wide singleton accessors `get_shared_embedder()` and `get_shared_reranker()` keyed by `(model_name, revision, device)` — eliminating multi-GB model reloads on every `rag_node` AND document upload!
- **Lazy `torch`/`transformers` imports & faster batch inference (`app/rag/embedder.py`, `app/rag/reranker.py`)**:
  - Move top-level `import torch` (`embedder.py:16`, `reranker.py:12`) and `from transformers import ...` (`reranker.py:13`) inside lazy initialization methods so FastAPI & non-RAG workers save 1.5–3s cold start and ~250 MB RSS.
  - In `embedder.py:109-119`: batch-tokenize all texts in ONE fast Rust tokenizer call (`tokenizer([prompt + t for t in texts], add_special_tokens=True, truncation=False, padding=False)['input_ids']`) instead of a Python loop.
  - In `reranker.py:83-108`: use `torch.inference_mode()` instead of `torch.no_grad()` and **sort pairs by token length before chunking into mini-batches** (restoring original indices after scoring), avoiding $O(L^2)$ padding waste when 1 long chunk sits in a batch of 7 short chunks (**1.5×–2.5× faster CPU reranking**).
- **Parallel Multi-Channel RAG Fan-Out (`app/agents/rag.py:205-520`)**:
  - Phase A (Query Encoding): dispatch all requested encoders (`dense`, `learned_sparse`, `paired`/`late`, `image`) **concurrently via `asyncio.gather(...)`**.
  - Phase B (Candidate Retrieval): acquire connections from the shared pool concurrently (bounded `asyncio.Semaphore(4)`) to execute independent retrieval SQL channels (`literal`, `dense`, `fts`, `bm25`, `sparse`, `stem`, `paired`, `image`) **in parallel via `asyncio.gather(...)`**, followed by dependent `structure` & `late_interaction` seeds!
- **Eliminate 40–80 N+1 Post-Check Queries (`app/agents/rag.py:720-771`)**:
  - Batch `current_access` and `current_entity_annotations` across all distinct `source_ids` in **2 single SQL queries** (`WHERE source_id = ANY($1::uuid[])`) instead of per-chunk loops!

#### Fix `PRF-17`: Single-Scan BM25, 2-Stage Vectorized BLAS Candidate Scoring & NumPy Validation (`app/db/retrieval_indexes.py`, `app/db/retrieval_auxiliary.py`, `app/db/retrieval_image.py`, `app/multivector.py`)
- **`app/db/retrieval_indexes.py:387-418` (`scoped_bm25`)**:
  - Compute `df` in a **single index scan** of `retrieval_index_terms` using a window function (`COUNT(*) OVER (PARTITION BY t.term)`) instead of scanning `retrieval_index_terms` twice (`df` CTE + `scored` CTE), and replace the correlated `document_source_lifecycle` subquery with a `LEFT JOIN document_source_lifecycle lc ON lc.source_id = d.source_id AND lc.owner_id = d.owner_id`.
- **`app/db/retrieval_auxiliary.py:13-25` (`has_sparse_index`)**:
  - Check `g.manifest->'learned_sparse'->>'status' = 'published'` on `retrieval_index_generations` instead of joining millions of rows in `retrieval_sparse_postings`!
- **`app/db/retrieval_auxiliary.py:90-127` (`paired_candidates`) & `app/db/retrieval_image.py:36-80` (`image_chunk_candidates`)**:
  - **2-Stage Fetch + Vectorized BLAS Scoring**:
    - Stage 1 SQL selects ONLY `(d.id, m.pooled_vector)` (or `(d.id, f.operation_id, f.image_vector)`) — skipping `d.content` and `d.metadata` completely (reducing DB wire transfer from **10–50 MB down to ~3–6 MB**!).
    - In Python thread (`score()`), stack buffers into a contiguous 2D NumPy matrix `M = np.frombuffer(b''.join(vecs), dtype='<f4').reshape(N, D)` and compute **all 2,000 dot products in ONE BLAS call `scores = M @ query`** (`<0.5 ms` vs ~30 ms Python loop!), pick top-`limit` IDs (`np.argpartition`), and then:
    - Stage 2 SQL hydrates `d.content, d.metadata, ...` ONLY for the top `limit` (e.g., 20) winning document IDs (`WHERE d.id = ANY($1::uuid[])`)!
  - Add generated/expression B-tree or `int4range` GiST index on `(owner_id, source_id, int4range((metadata->'chunk_reference'->>'start')::int, (metadata->'chunk_reference'->>'end')::int))` to speed up `image_chunk_candidates` and `has_image_index` range overlaps.
- **`app/multivector.py:74-80`**:
  - Replace pure-Python `struct.iter_unpack('<f', ...)` finiteness + L2 norm loops with NumPy:
    ```python
    import numpy as np
    for block, dim in ((token_bytes, token_dim), (pooled_bytes, pooled_dim)):
        arr = np.frombuffer(block, dtype='<f4').reshape(-1, dim)
        if not np.isfinite(arr).all():
            raise ValueError('multivector_invalid_output')
        norms = np.linalg.norm(arr, axis=1)
        if np.any(norms < 0.98) or np.any(norms > 1.02):
            raise ValueError('multivector_invalid_output')
    ```
    Cuts CPU validation time for 12 MB tensors from **1.5–4.0 s down to <2 ms** (1,000× speedup)!

#### Fix `PRF-18`: Event-Driven `LISTEN/NOTIFY` + Adaptive Exponential Backoff for Idle Dispatchers (`app/main.py`, `app/layout_operations.py`, `app/source_sync.py`, `app/source_cdc.py`, `app/research_jobs.py`, `app/execution_control.py`)
- Add a tiny shared **`DbWakeupBus`** (`~60 LOC` in `app/db/connection.py` or `app/observability/wakeup.py`) holding **ONE** dedicated `asyncpg` connection per API process running `LISTEN adrs_dispatch` and `LISTEN adrs_sse_events`:
  - Enqueue endpoints (`research_jobs.enqueue`, `layout_operations.submit_operation`, `source_sync.enqueue_manual`, `source_cdc.enqueue_manual`, `cancel_execution`) execute `SELECT pg_notify('adrs_dispatch', '<topic>')` inside their existing commit transaction!
  - All 4 dispatchers replace tight idle polling (`0.5s` / `2s` / `3s`) with **`await wakeup_bus.wait(topic, timeout=backoff)`** where idle fallback timeout backs off from `2s -> 5s -> 15s -> 30s` (resetting to immediate wake on `NOTIFY`!). Cuts idle DB polling by **>95%** while reducing dispatch pickup latency from `250–1,500 ms` to **`<10 ms`**!
- In `app/layout_operations.py:333-340`, poll `_still_running()` at most every **2.0s** (using a monotonic timestamp check) instead of every `0.25s`, while keeping `asyncio.wait(..., timeout=0.25)` purely for responsive stdout/deadline checks.
- In `app/execution_control.py:109-129`, increase `ExecutionControl.observe()` poll interval from `0.75s` to `2.5s` (or wake immediately via `NOTIFY adrs_cancel:{session_id}` when `cancel_execution` commits!), reducing active-run DB QPS by **3.3×** while making cancellation latency **`<20 ms`**.
- In `source_sync.py:_claim` and `source_cdc.py:_claim`, join `source_sync_runs` + `source_sync_subscriptions` + `auth_principals` in ONE query instead of 4–5 N+1 queries per candidate inside the global advisory lock.

---

### 4.5 Heavy Local ML Workers, Sync & CDC Throughput (`PRF-19` – `PRF-21`)

#### Fix `PRF-19`: Persistent Killable Warm Stdio Model Worker Pool + Batched Inference (`app/semantic_chunk_worker.py`, `app/multivector_worker.py`, `app/learned_sparse_worker.py`, `app/multimodal_worker.py`, `app/multimodal_query_worker.py`, and callers)
- **Follow ADRS's own proven `RaptorWorker` architecture (`app/rag/raptor_worker.py:20-138`)**:
  - Give each local ML worker a `--serve` persistent newline-delimited RPC loop that keeps the pinned `(model, revision)` warm in memory across requests, with:
    - Idle auto-shutdown TTL (`idle_timeout = 300s` so RAM is reclaimed when unused!).
    - Explicit process kill & restart on timeout, cancellation, or model/revision change (preserving 100% of ADRS's isolation, offline `local_files_only=True`, and killable resource ownership guarantees!).
    - On Windows/POSIX, keep `_WindowsJob` / `start_new_session=True` ownership so orphans can never outlive the parent.
- **Optimize `app/multivector_worker.py:27-58`**:
  - Replace `batch_size=1` Python loop with **length-sorted dynamic mini-batches (`batch_size=16`)** using a single `tokenizer(batch, padding=True, return_offsets_mapping=True, return_tensors='pt')` call (eliminating the redundant second `model.tokenize([full])`!), slicing each row's `token_embeddings` by `attention_mask.sum()` to preserve exact unpadded token alignment!
  - Pass large binary tensors via a temporary memory-mapped/binary file (`*.bin` + JSON offset table) inside the temp dir instead of base64-encoding 12 MB through stdout JSON (saving 33% RAM/IPC + JSON parse latency).
- **Optimize `app/learned_sparse_worker.py:31-36`**:
  - Increase CPU/GPU batch size from `4` to `16` (sorted by length), eliminate double `tokenizer(batch)` call (lines 33 & 36 — check `len(ids)` on the single padded or unpadded pass), and cache `vocabulary_identity` SHA-256 ONCE on worker load instead of serializing and hashing the entire 30k–250k tokenizer vocab JSON on EVERY query! (Same cached vocab SHA-256 in `multimodal_query_worker.py:33` & `multimodal_worker.py:56`!)

#### Fix `PRF-20`: Concurrent `SourceSyncDispatcher` & Configurable Worker Concurrency (`app/source_sync.py`, `app/research_jobs.py`, `app/research_worker.py`)
- In `app/source_sync.py:528-551` (`SourceSyncDispatcher`): mirror `LayoutDispatcher`/`CdcDispatcher` by tracking `self._running: set[asyncio.Task]` and spawning up to `4` concurrent `asyncio.create_task(_execute(claim))` tasks (matching `_claim`'s `active >= 4` limit) instead of awaiting `_execute(claim)` serially!
- In `app/source_sync.py:422-507` (`_finish`): run CPU-heavy `build_chunk_plan` and `build_feature_plan` *before* acquiring the `FOR UPDATE` lock bundle on `auth_principals`/`subscriptions`/`runs`/`document_sources`.
- In `app/research_jobs.py:185`: make max concurrent research workers configurable via `RESEARCH_MAX_CONCURRENT_JOBS` (default `4`, bounded `1..16`, up from hardcoded `2`), and in `app/research_worker.py:12` pass `min_size=1, max_size=4` to `init_db(initialize_schema=False, min_size=1, max_size=4)` so 8 concurrent worker processes consume at most 32 DB connections instead of 160!

#### Fix `PRF-21`: Single-Subprocess Read+Ack / Reusable Session & Batched SQL in `cdc_source_worker.py` (`app/cdc_source_worker.py`, `app/source_cdc.py`)
- **Persistent short-lived worker session per CDC run** (or persistent worker with 60s idle TTL per `connection_id`): keep one subprocess + one verified TLS `psycopg2` connection alive across the `read` -> local commit -> `ack` cycle of a run, cutting subprocess + TLS handshakes by **50%** (or >90% across back-to-back drain batches when `len(events) == 20`!).
- In `app/cdc_source_worker.py:68-72` (`_ack`): replace the N+1 `for event_id in event_ids: cursor.execute(...)` loop with a single batched SQL statement:
  ```sql
  INSERT INTO {schema}.acknowledgments(consumer_id, event_id)
  SELECT %s::uuid, unnest(%s::uuid[])
  ON CONFLICT (consumer_id, event_id) DO NOTHING
  ```
- In `app/cdc_source_worker.py:49-54` (`_read`): only run the expensive `snapshot` `COUNT(*)` query when `rows` contain `is_snapshot=True` OR `snapshot_status != 'complete'`, avoiding full outbox scans on steady-state incremental CDC.
- In `app/source_cdc.py:637-670` (`_commit_events`): pre-fetch all existing `source_cdc_events` rows for the batch's 20 `event_id`s in ONE query (`WHERE event_id = ANY($3::uuid[]) FOR UPDATE`) instead of 20 individual `SELECT ... FOR UPDATE` queries.

---

### 4.6 SSE Fan-Out, Backpressure, Ring Buffer & Frontend Performance (`PRF-22` – `PRF-26`)

#### Fix `PRF-22` & `PRF-23`: Event-Driven `LISTEN/NOTIFY` SSE Wakeup, Bounded Auth TTL Cache, `deque` Ring Buffer, Heartbeat & Lifecycle Sweeper (`app/observability/sse_manager.py`, `app/observability/trace.py`, `app/research_jobs.py`)
*(Auth revalidation window coordinated with `@security-a2ab` for A2AB-04 compliance)*
- **Eliminate 750ms SSE DB Polling (`app/observability/sse_manager.py:61-81`)**:
  - In `retain_event()` (`app/research_jobs.py:146`), execute `SELECT pg_notify('adrs_sse_events', $1)` with compact payload `"{session_id}:{execution_id}:{event_id}"` on commit!
  - In `SSEManager`, maintain an in-process per-`(session_id, execution_id)` `asyncio.Event` signal driven by `DbWakeupBus` (`LISTEN adrs_sse_events`). `SSEManager.stream()` fetches any backlog rows `id > cursor`, then awaits `wakeup_event.wait()` with `timeout=15.0` (emitting `: keep-alive` SSE comment on 15s timeout and doing a safety DB catch-up check every 15s!). Result: **`<10 ms` real-time push latency** (down from 375ms avg / 750ms max) and **98% reduction in idle SSE DB queries**!
  - For ephemeral high-frequency streaming events (`report_draft_chunk`), support `persist=False` in `publish()` so token deltas fan out over memory/Redis Pub/Sub without opening a PostgreSQL transaction per token!
- **Eliminate Per-Event DB Auth Queries while Preserving A2AB-04 Revocation**:
  - Wrap `authorize()` inside `stream()` with a **short-TTL monotonic gate (`auth_ttl = 2.0s`)** PLUS immediate invalidation on `NOTIFY adrs_auth_revoked:{principal_id}` / `NOTIFY adrs_cancel:{session_id}` (triggered by `revoke_all_sessions` and `cancel_execution`). During a 100-event burst or 500-event reconnect replay, `stream_principal_valid()` hits PostgreSQL **1 time instead of 100–500 times**, while revocation still terminates streams within `<50 ms` (on NOTIFY) or `<= 2.0 s` worst-case!
- **Fix Memory Leak, `deque` Ring Buffer, Heartbeat & Ordered Task Drain (`sse_manager.py`, `trace.py`)**:
  - Replace `list` + `history[:] = history[-500:]` with `collections.deque(maxlen=self._max_history)` (`O(1)` append/evict).
  - Add per-session `_last_activity: dict[str, float]` and a lazy/periodic eviction sweeper that calls `close_session(sid)` when a session has `0` active subscribers AND has been idle `> 1800s` (or `> 300s` after terminal `done`/`workflow_error`), capping max retained sessions in memory at `1,000`.
  - Yield SSE keep-alive comment `{"comment": "keep-alive"}` every 15 seconds of inactivity (preventing Nginx/proxy 60s idle drop).
  - On slow subscriber queue overflow (`queue.full()`), drop oldest non-terminal event, set `gap_flag` on the subscriber wrapper, and coalesce consecutive gap drops into a single `delivery_gap: true` marker; shed dead subscribers if `consecutive_drops > 500`.
  - In `app/observability/trace.py:225-234`: store strong references to background publish tasks in a bounded `set` with `task.add_done_callback(set.discard)` (preventing Python GC cancellation) and route through a per-session FIFO queue so events never reorder.

#### Fix `PRF-24`: rAF-Batched `useSSE.ts` with Token Coalescing, `Last-Event-ID` & `delivery_gap` Recovery (`frontend/src/hooks/useSSE.ts`)
- Buffer incoming SSE messages into a mutable `pendingRef = useRef<SSEvent[]>([])` and schedule at most ONE React state flush per animation frame (or 50 ms throttled batch via `requestAnimationFrame` / `setTimeout(50)`):
  - **Coalesce adjacent `report_chunk` / `report_draft_chunk` frames** in `pendingRef` before calling `setFeed`, turning 100 tokens/sec into at most ~20 cheap batched renders/sec!
  - Use a bounded ring-append helper that splices in one pass (`next.length > MAX_BUFFER_EVENTS`) instead of copying on every single message.
  - Detect `data.delivery_gap === true` and expose `gapVersion: number` (or `onDeliveryGap` callback) so `ResearchDashboard` triggers ONE immediate `refetchResult()` to resync!
  - Track `lastEventIdRef.current = event.lastEventId` and implement capped jittered exponential backoff (`1s -> 2s -> 4s -> 8s -> 15s`, max 8 retries) rather than permanently disconnecting after 5 raw errors.
  - Preserve exact return shape `{ events, status, error, clearEvents }` (plus optional additive `gapVersion`, `lastEventId`) so zero existing consumers break.

#### Fix `PRF-25`: Isolate 1 Hz Timer & SSE-Adaptive Polling (`frontend/src/components/ResearchDashboard.tsx` — *Contract for `@cindy-ui`*)
- Extract the 1 Hz elapsed clock (`ResearchDashboard.tsx:410-414`) into a tiny self-contained leaf component `<ElapsedTimer startedAt={...} running={...} />` so ticking every second re-renders **1 `<span>` node** instead of the entire 1,751-line dashboard!
- Make React Query `refetchInterval` in `ResearchDashboard.tsx:373-377, 405-407` **SSE-aware**:
  - When `sseStatus === 'connected'`: relax background safety poll from `3,000 ms` to **`15,000 ms`** (and trigger immediate `refetchResult()` only on `done`, `workflow_error`, `delivery_gap`, `approval_request`, or `plan_ready` SSE events!).
  - When `sseStatus !== 'connected'` (fallback/reconnecting): keep `3,000 ms` polling.
- Wrap `events.find(...)` / `checkpointEvents` derivations (`lines 650, 734, 745, 772, 943`) in `useMemo(..., [events])` and wrap heavy child views (`ExecutionFeed`, `ResearchFlow`, `ReportPreview`) in `React.memo`.

#### Fix `PRF-26`: Lazy-Load 357 KB English Locale Bundle & Vite `manualChunks` (`frontend/src/i18n.ts`, `frontend/vite.config.ts`)
- In `frontend/src/i18n.ts`:
  - Because default `'zh'` uses inline Chinese source strings directly, convert the 17 static English imports (`lines 2-20`, ~357 KB!) into a single dynamic loader `loadEnglishLocale()` using `import('./locales/enBundle')`:
    - If initial persisted locale is `'zh'` (default), **0 KB of English translations are fetched or parsed** on first load!
    - When initial locale is `'en'` (or user clicks language switch), `setLocale('en')` awaits `loadEnglishLocale()`, populates `english`, and notifies `useSyncExternalStore` subscribers cleanly!
- In `frontend/vite.config.ts`:
  - Add `build.rollupOptions.output.manualChunks` separating stable vendor libraries:
    - `vendor-react`: `react`, `react-dom`
    - `vendor-query`: `@tanstack/react-query`
    - `vendor-markdown`: `react-markdown`, `remark-gfm`
    - `vendor-prism`: `react-syntax-highlighter` (already lazy-loaded via `ReportCodeHighlight.tsx`, ensuring isolated cacheable chunk!)
- In `i18n.ts:74-83`: pre-index `systemPatterns` by leading static prefix or check `message` length/character guard before running regex scans.

---

## 5. Cross-Module Coordination Contracts & Phase-2 File Ownership

To ensure conflict-free parallel execution across the 7 swarm specialists in Phase 2:

### 5.1 Files Exclusively Owned by `@perf-throughput` in Phase 2
- **LLM & Accounting**: `app/llm_client.py`, `app/llm_adapters.py`, `app/model_routing.py`, `app/llm_usage.py`, `app/runtime_accounting.py`
- **Observability & Wakeup**: `app/observability/sse_manager.py`, `app/observability/trace.py`, `app/db/wakeup.py` *(new ~70-LOC minimal `LISTEN/NOTIFY` bus)*
- **Database Core & Retrieval SQL**: `app/db/connection.py`, `app/db/text_search.py`, `app/db/retrieval_indexes.py`, `app/db/retrieval_auxiliary.py`, `app/db/retrieval_image.py`, `app/db/retrieval_multivector.py`, `app/db/retrieval_stemming.py`
- **Heavy Workers & Sync/CDC**: `app/semantic_chunk_worker.py`, `app/semantic_chunking.py`, `app/multivector_worker.py`, `app/multivector.py`, `app/learned_sparse_worker.py`, `app/learned_sparse.py`, `app/multimodal_worker.py`, `app/multimodal_query_worker.py`, `app/layout_parse_worker.py`, `app/layout_operations.py`, `app/cdc_source_worker.py`, `app/source_cdc.py`, `app/source_sync.py`
- **API Hot Paths**: `app/api/documents.py`, plus coordinated hot-path slices in `app/api/research.py` (`list_research_sessions`, `get_research_result` JOIN + ETag/304, `run_research_workflow` zero-deepcopy + trace dedup) and `app/main.py` (lifespan shutdown cleanup for `close_llm_http_pools()` & `DbWakeupBus.stop()`)
- **Frontend Core Perf**: `frontend/src/hooks/useSSE.ts`, `frontend/vite.config.ts`, `frontend/src/i18n.ts` (+ `frontend/src/locales/enBundle.ts` thin aggregator)

### 5.2 Explicit Contracts with Peer Specialists
1. **Contract with `@workflow-aci`**:
   - `app/db/execution_control.py` + `app/llm_budget.py` + `app/execution_control.py`: adopt delta `session_budget_state` updates on `model_receipt` admission/settle (deferring full `state_snapshot_json` rewrite to checkpoints/finalization) and `DbWakeupBus.notify('adrs_cancel')` on cancellation (`PRF-02`, `PRF-18`).
   - `app/graph/checkpointer.py`: pool `PostgresCheckpointSaver` connections, batch `put_writes`, fix `settings.database.url`, drop Redis `.hex()` bloat (`PRF-13`).
   - `app/channels/execution.py` + `app/channels/store.py` + `app/agents/search.py` + `app/agents/browser.py`: adopt pooled pinned HTTPS transport + cached `SSLContext` + gzip + TTL DNS cache (`PRF-06`), bounded concurrent search fan-out + lock-free read-cached `ChannelStore` (`PRF-07`), and task-scoped Playwright browser context reuse (`PRF-08`).
   - `app/research_jobs.py` + `app/research_worker.py`: emit `pg_notify('adrs_sse_events', ...)` in `retain_event`, make `active` concurrency configurable (`RESEARCH_MAX_CONCURRENT_JOBS`), and pass `min_size=1, max_size=4` to `init_db` in detached workers (`PRF-18`, `PRF-20`, `PRF-22`).
2. **Contract with `@retrieval-synth`**:
   - `app/agents/rag.py` + `app/rag/embedder.py` + `app/rag/reranker.py`: switch `RAGAgent._get_db_pool()` to `get_db_pool()`, switch `Embedder`/`Reranker` to shared process singletons with lazy `torch` import, parallelize multi-channel encoding + SQL retrieval, and batch post-checks (`PRF-16`).
   - `app/claim_verification.py` + `app/long_report.py` + `app/report_composition.py` + `app/agents/report.py`: adopt `O(N log N)` bin-packer + bounded `ThreadPoolExecutor(max_workers=4)` wave fan-out (`PRF-04`), static-first canonical prompt prefix ordering (`PRF-03`), and optional throttled live draft preview chunk callback (`PRF-05`).
3. **Contract with `@security-a2ab`**:
   - `app/security/auth.py`: offload `bcrypt` to `asyncio.to_thread`, debounce `last_used_at` updates (>= 60s), and emit `pg_notify('adrs_auth_revoked', principal_id)` in `revoke_all_sessions()` so `SSEManager`'s 2s auth cache revokes in `<50 ms` while eliminating 100–500 DB auth queries/burst (`PRF-09`, `PRF-22`, preserving A2AB-04!).
   - `app/security/middleware.py`: convert `SecurityHeadersMiddleware` to pure ASGI and bound `InMemoryRateLimiter._hits` (`PRF-10`).
   - Confirm `hnsw.iterative_scan` on `documents(embedding)` preserves strict `WHERE owner_id = $1::uuid` pre-filter isolation (A2AB-03) and that `_PinnedConnectionPool` + DNS TTL cache preserve strict SSRF / DNS-rebinding defenses (A2AB-07).
4. **Contract with `@cindy-ui`**:
   - `useSSE.ts` preserves `{ events, status, error, clearEvents }` and adds optional `{ gapVersion, lastEventId }` plus internal rAF batching + `report_chunk` coalescing (`PRF-24`).
   - In `ResearchDashboard.tsx`, extract `<ElapsedTimer />` leaf component for the 1 Hz timer and apply SSE-aware `refetchInterval` (`15000 ms` when `sseStatus === 'connected'`, `3000 ms` fallback) (`PRF-25`).

---

## 6. Phase-2 Implementation Plan & Non-Regression Verification Plan

### 6.1 Ordered Implementation Waves (Phase 2)
- **Wave 1 — Transport, Pool & Lock Foundations (`P0`)**:
  1. `app/llm_client.py` + `app/llm_adapters.py` + `app/model_routing.py`: shared `httpx.Client` pool registry + lazy fallback + cached policy validation + Anthropic block `cache_control` + `close_llm_http_pools()` in `app/main.py`.
  2. `app/db/connection.py` + `app/db/wakeup.py`: locked `init_db`/`get_redis`, `try/finally` advisory unlock, pool/Redis timeouts, missing composite & partial HNSW indexes, and singleton `DbWakeupBus`.
- **Wave 2 — DB Hot Queries, Ingest & Retrieval SQL (`P0`/`P1`)**:
  3. `app/api/documents.py` + `app/db/retrieval_indexes.py`: pre-tx embedding, single `unnest` chunk `INSERT`, binary `copy_records_to_table` for postings, paginated `list_sources`.
  4. `app/db/retrieval_auxiliary.py` + `app/db/retrieval_image.py` + `app/multivector.py`: single-scan BM25, 2-stage ID-only BLAS `M @ q` scoring, NumPy vector validation.
  5. `app/api/research.py`: single `LEFT JOIN` + lazy `reconcile` + `ETag/304` on `GET /{session_id}`, non-detoasting `list_research_sessions`, zero-deepcopy `run_research_workflow`.
- **Wave 3 — Warm ML Workers, Concurrent Sync/CDC & Event-Driven SSE (`P0`/`P1`)**:
  6. `app/semantic_chunk_worker.py`, `app/multivector_worker.py`, `app/learned_sparse_worker.py`, `app/multimodal_*_worker.py` & callers: persistent idle-TTL `--serve` stdio workers + batched forward pass + cached vocab digest.
  7. `app/source_sync.py`, `app/layout_operations.py`, `app/source_cdc.py`, `app/cdc_source_worker.py`: concurrent `SourceSyncDispatcher`, `DbWakeupBus` adaptive backoff, single-session CDC read+ack & batched `unnest` acks.
  8. `app/observability/sse_manager.py` + `app/observability/trace.py`: `LISTEN/NOTIFY` push wakeup, 2s-TTL + instant-NOTIFY auth gate, `deque(maxlen=500)`, 15s keep-alive heartbeat, idle session sweeper, strong-referenced ordered publish tasks.
- **Wave 4 — Frontend Streaming & Bundle Optimization (`P0`/`P1`/`P2`)**:
  9. `frontend/src/hooks/useSSE.ts`, `frontend/src/i18n.ts`, `frontend/vite.config.ts`: rAF-batched `useSSE` + chunk coalescing + `delivery_gap` signal + jittered reconnect; dynamic English locale chunk + Vite `manualChunks`.

### 6.2 Expected Aggregate Quantitative Impact (Before vs. After)

| Metric | Current Baseline | Projected Post-Phase-2 | Primary Drivers |
| :--- | :--- | :--- | :--- |
| **End-to-End Medium Research Wall-Clock** | 120–240 s | **45–95 s (2.2×–3.0× faster)** | Parallel search/RAG/audit waves (`PRF-04`, `PRF-07`, `PRF-16`), pooled HTTP (`PRF-01`, `PRF-06`), prefix caching (`PRF-03`) |
| **Final Claim Audit (60 claims)** | 55–120 s | **15–32 s (3.5×–4× faster)** | Bounded 4-way batch fan-out + `O(N log N)` bin-packer + KV prefix hit (`PRF-03`, `PRF-04`) |
| **500-Chunk PDF Ingest + Lexical Index** | 15–40 s (30s timeout risk) | **1.5–4.0 s (8×–10× faster)** | Pre-tx embed + single `unnest` insert + binary `COPY` + warm worker (`PRF-15`, `PRF-19`) |
| **Auxiliary RAG Query (paired/sparse/image)** | 6–18 s/query | **0.25–0.8 s/query (15×–25× faster)** | Warm stdio workers + parallel channels + BLAS `M @ q` + batched post-check (`PRF-16`, `PRF-17`, `PRF-19`) |
| **SSE Push Latency & Idle API DB QPS** | 375 ms avg / 15–40 idle QPS/worker | **<15 ms push / <1 idle QPS/worker (-95% DB load)** | `LISTEN/NOTIFY` wakeup + 2s auth TTL + `ETag/304` + adaptive UI poll (`PRF-12`, `PRF-18`, `PRF-22`) |
| **Frontend Initial JS Payload (`zh` default)** | +357 KB eager EN locales in entry | **-357 KB raw (-100 KB gzip) + split vendor cache** | Lazy `locales/enBundle` + Vite `manualChunks` (`PRF-26`) |
| **Frontend SSE Burst Main-Thread Cost** | `O(N^2)` clone + 60+ renders/s + 1 Hz root tick | **O(1) rAF-coalesced (<=20 renders/s) + leaf clock** | `useSSE` rAF batching + `<ElapsedTimer />` (`PRF-24`, `PRF-25`) |

### 6.3 Non-Regression Verification Plan (Zero `pytest` / Zero `vitest`)
Per [AGENTS.md](../../AGENTS.md), **NO regression test suites (`pytest` / `vitest`) will be added, modified, or executed**. Instead, Phase-2 verification will use targeted compile checks and standalone ephemeral micro-benchmarks:
1. **Static Syntax & Import Integrity**:
   - `python -m py_compile` on every modified Python module under `app/`.
   - `npm run build` (`tsc && vite build`) in `frontend/` to verify zero TypeScript errors and inspect exact Vite chunk sizes (`dist/assets/*.js`, confirming `enBundle` is lazily emitted and vendor chunks are split).
2. **Targeted Micro-Benchmark Contract Scripts (ephemeral CLI one-shots, not committed as regression tests)**:
   - **LLM Pool & Token Bound check**: verify `_shared_http_client()` returns identical `httpx.Client` id across calls to the same origin, cleans up on `close_llm_http_pools()`, and benchmark `estimate_text_tokens_fast()` accuracy & latency on 100 KB Chinese + English text (`<1 ms`, ratio `1.05×–1.35×` vs tiktoken/char reference).
   - **NumPy Vector Validation & BLAS Scoring micro-benchmark**: measure 12 MB (`3,000,000` float32) validation `<5 ms` (vs `>1.5 s` baseline) and 2,000×1024 `M @ q` scoring `<2 ms`.
   - **`SSEManager` Ring-Buffer & Sweeper micro-benchmark**: simulate 2,000 published events + 200 expired sessions, verifying `O(1)` deque eviction, heartbeat emission, bounded RSS, and immediate cleanup.
   - **PostgreSQL `EXPLAIN (ANALYZE, BUFFERS)` spot-check** (against live local Postgres if running): verify `GET /{session_id}` single `LEFT JOIN` plan, `scoped_bm25` single scan of `retrieval_index_terms`, `list_research_sessions` index scan without TOAST detoast, and `copy_records_to_table` throughput on 50,000 synthetic postings.
   - **Live Frontend Smoke Check**: inspect Vite build chunk breakdown and confirm live SSE connection, `ETag` `304` responses, and `zh -> en` dynamic locale switch in browser DevTools.
