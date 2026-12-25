# ADRS End-to-End Workflow Orchestration, ACI & Reliability Audit and Phase-2 Design Blueprint

> **Scope**: End-to-end research orchestration, LangGraph state machine & routing, ACI tool contracts & error recovery, reflection/replanning boundedness, budgets/clocks, pause/resume/checkpointing, worker dispatch & lease lifecycle, and legacy/dual execution paths (`app/graph/`, `app/execution_control.py`, `app/research_worker.py`, `app/research_dispatcher.py`, `app/research_jobs.py`, `app/research_recovery.py`, `app/recovery_policy.py`, `app/research_interruption.py`, `app/research_diagnostics.py`, `app/adaptive_budget.py`, `app/research_limits.py`, `app/llm_budget.py`, `app/tool_handoff.py`, `app/tools/`, `app/channels/execution.py`, `app/agents/{reflection,search,browser}.py`, `app/native_research.py`, `app/openminion_research.py`, `app/governance/runtime.py`, `app/guardrails/policy.py`, `app/api/research.py`).
>
> **Core ADRS Constraints**: Every proposed change strictly adheres to `docs/DESIGN_PRINCIPLES.md` (minimal structure, transparent plan/state/replan evidence, ACI as a product interface, preserving security/approval/budget/recovery boundaries) and `AGENTS.md` (**HARD RULE: zero regression tests — never add, modify, or execute `pytest`/`vitest`**).

---

## 1. Executive Summary

A line-by-line source audit of ADRS's workflow orchestration, ACI, and runtime control plane uncovered **21 concrete defects** (**7 P0**, **10 P1**, **4 P2**). Rather than missing capability, ADRS suffers from **structural accrual**: defensive patches layered onto a 4,153-line monolithic `app/graph/compiler.py`, three overlapping state-persistence layers (one of which is write-only dead weight), four disconnected recovery state machines, eleven separate resume endpoints with ~450 lines of incident-specific forensic predicates, and broken exception/reducer/schema boundaries that actively break production runs.

### Highest-Impact Live Production Bugs Verified in Source
1. **Cancellation & auth-revocation silently swallowed (`WFL-01`, P0)**: `ExecutionControl.check()` raises `TokenBudgetExceeded`, which subclasses `RuntimeError`, and 6+ tool/agent catch blocks catch `RuntimeError` — swallowing user cancellation, superseding, and authorization revocation mid-run.
2. **Uncaught `KeyError('analysis')` crash in stop diagnostics (`WFL-02`, P0)**: `diagnose_stop()` sets `action='analysis'` for `analysis_checkpoint_unavailable` and indexes a lookup dict missing `'analysis'`, crashing inside `_model_budget_pause`, `persist_runtime_snapshot`, and `persist_workflow_failure`.
3. **Permanent approval deadlock on RAG `source_ids` (`WFL-03`, P0)**: `rag_node` includes `source_ids` in approval `request_payload`, while `approval.py:action_payload()` omits it — rejecting every approve/reject request with HTTP 409 `approval_payload_changed`.
4. **Browser `SmartScroller` sleeps 1,000 seconds (16.7 min) / 500 seconds (8.3 min) (`WFL-04`, P0)**: `app/agents/browser.py:164, 223` passes milliseconds (`1000`, `500`) to `asyncio.sleep()` (seconds!), hanging any page with a visible "Load More / Read More / 查看更多" button until hard timeout.
5. **Append-only `merge_lists` defeats `replan_node` resets + `replan_node` drops `revision_focus` (`WFL-05`, `WFL-16`, P0/P1)**: `replan_node` returns `collected_evidence: []` and `node_outcomes: []` (silent no-ops under `merge_lists`), leaving stale outcomes for reused node IDs — and **never passes `verification.revision_focus`, `hallucinated_claims`, or `conflicts` to `PlannerAgent.create_dag()`**.
6. **Wall-clock budget burns during queue & pause idle time (`WFL-06`, P0)**: `effective_research_start()` anchors wall-clock time to original `created_at` without excluding queued/paused durations, causing paused or approval-gated tasks to expire immediately upon resume.
7. **Three-layer split-brain persistence + write-only orphaned LangGraph checkpointer (`WFL-07`, P0)**: `run_research_workflow()` creates a random throwaway `thread_id = f"{session_id}:{uuid4()}"` on every run/resume, making Redis/Postgres LangGraph checkpoints write-only bloat, calling sync `graph.get_state()` on the async event loop, opening unpooled `psycopg.connect()` per query, and holding a PG `FOR SHARE` row lock across `HarnessSupervisor` disk I/O.

---

## 2. Defect Inventory Table (`WFL-01` .. `WFL-21`)

| ID | Sev | Area | Exact Location (`file:line`) | Concrete Failure Mode | Root Cause | User-Facing / System Impact |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **WFL-01** | **P0** | Execution Control / Exception Taxonomy | `app/llm_budget.py:14-17`; `app/execution_control.py:71-74`; `app/graph/compiler.py:1868,2119,2402`; `app/tool_handoff.py:119`; `app/agents/browser.py:653`; `app/agents/search.py:81`; `app/tools/public_browser.py:76` | User `/cancel`, session superseding, or auth revocation triggers `ExecutionControl.check()` → raises `TokenBudgetExceeded(RuntimeError)`. Tool nodes, `PublicBrowserGateway.route`, `BrowserAgent`, `SearchAgent.execute`, and `bound_tool_node` catch `RuntimeError`, swallow the stop signal, convert it to `unknown_error` / `blockedbyclient` / fallback result, and continue executing remaining steps. | Control-plane abort signals (`execution_canceled`, `execution_superseded`, `execution_authorization_revoked`, budget exhaustion) share a single `TokenBudgetExceeded(RuntimeError)` class instead of a distinct non-swallowed `BaseException`/control-signal hierarchy explicitly re-raised before tool error handlers. | Canceled or revoked runs keep burning external API/browser calls and misreport cancellations as `terminal_error` / `tool_result_unknown:TokenBudgetExceeded`. |
| **WFL-02** | **P0** | Stop Diagnostics / Failure Persistence | `app/research_diagnostics.py:257-267,320-344`; callers: `app/graph/compiler.py:632`, `app/db/execution_control.py:208`, `app/governance/runtime.py:337` | When `reason == 'analysis_checkpoint_unavailable'` and auto-recovery is ineligible (attempts exhausted, blockers present, or `workflow.status != 'paused'`), `result['action']` stays `'analysis'`. Line 343 looks up `result['action']` in a dict lacking `'analysis'` → raises uncaught `KeyError: 'analysis'`. | Missing `'analysis'` key in `action_label` dict (and no `.get()` fallback) despite line 263 setting `action='analysis'`. | Crashes inside `_model_budget_pause`, `persist_runtime_snapshot`, and `persist_workflow_failure`; DB transaction rolls back, losing failure diagnostics and leaving session stuck in `running`. |
| **WFL-03** | **P0** | Approval Binding / ACI Contract | `app/graph/compiler.py:2233,2268-2274,1965,1999-2005`; `app/graph/approval.py:9-16,51-53` | When a `rag` node with `source_ids` requires approval, `compiler.py` stores `{"query": ..., "top_k": 10, "source_ids": [...]}` in `request_payload`. On resolution, `approval.py:action_payload()` returns `{"query": ..., "top_k": 10}` without `source_ids`, failing `expected != approval["request_payload"]` → HTTP `409 invalid_approval_checkpoint`. Similarly, `browse_webpage` binds `max_chars: 2000` while `BrowserAgent` extracts 8,000–160,000 chars. | Duplicated hardcoded payload constructors in `compiler.py` and `approval.py` instead of a single canonical ACI payload builder. | Any approval-gated RAG node with `source_ids` permanently deadlocks the session (neither approve nor reject succeeds). |
| **WFL-04** | **P0** | Browser Execution / Timeout Hang | `app/agents/browser.py:164,223` (called via `open_and_browse` at `app/agents/browser.py:575-579`) | `SmartScroller.auto_scroll()` executes `await asyncio.sleep(1000)` after clicking any "Load More / Read More / 查看更多" button (16.7 minutes!); `find_and_click_target()` executes `await asyncio.sleep(500)` (8.3 minutes!). | Milliseconds (`1000`, `500`) passed directly to Python's `asyncio.sleep()` (which takes seconds), unlike line 142 (`self.scroll_delay_ms / 1000`). | Every webpage containing a visible "Read More / Load More / 查看更多" button hangs the browser worker until hard timeout, guaranteeing `tool_result_timeout_unknown` and lost evidence. |
| **WFL-05** | **P0** | Graph State Reducers / Replan Reset | `app/graph/state.py:51-57,650,656-657,688-689,691-725,719,749-804`; `app/graph/compiler.py:1252,3068-3070`; `app/graph/approval.py:71` | `replan_node` returns `"collected_evidence": [], "node_outcomes": []` expecting to clear/scope state, and `approval.py` sets `pending_approvals = []`. Because `merge_lists(left, [])` returns `list(left)`, clearing is a silent no-op. `dag_executor_node:1252` indexes `node_outcomes` by `node_id` without `plan_version`/`operation_id` filtering, reading stale outcomes from revision N-1 if a node ID repeats. `create_initial_state` also omits 6 declared `ResearchState` keys (`evidence_ledger`, `evidence_access_gaps`, `analysis_workflow`, `method_workflow`, `research_method_status`, `model_routing`). | Append-only `merge_lists` reducer has no reset/replace/deduplicate semantics (`ReplaceList` / ID-keyed upsert), and `dag_executor_node` lacks `plan_version` scoping on `node_outcomes`. | Replanned conditional edges (`evidence_found`/`no_evidence`) misroute on stale prior-round outcomes; same-thread LangGraph replay would duplicate all evidence/traces and never clear `pending_approvals`. |
| **WFL-06** | **P0** | Wall-Clock Budget & Pause Semantics | `app/research_limits.py:165-188,191-208`; `app/graph/compiler.py:345-348`; `app/api/research.py:2450-2464`; `app/research_worker.py:27-42` | `effective_research_start()` anchors wall clock to `min(created_at, original_created_at, ...)` and computes `elapsed = now - start`. Queue wait time (behind max-2 concurrency), human approval wait time, and user pause idle time all count against `max_wall_clock_seconds` (180s/420s/2700s). | No separation between **active execution time** (`active_elapsed_seconds`, accumulated only across running intervals) and **session wall-clock TTL**. | A session paused for 10 minutes for user review or approval immediately fails with `execution_deadline_expired` / `409 resume_original_allowance_exhausted` upon resume. |
| **WFL-07** | **P0** | Durable Persistence / Checkpointing | `app/api/research.py:3620,3628,3636,3664`; `app/graph/checkpointer.py:136-146,185,238-246,345-377,412-437`; `app/execution_control.py:212-265` | (1) `run_research_workflow` recompiles the graph per run and assigns a brand-new random `thread_id = f"{session_id}:{uuid4()}"`, so LangGraph's Redis/Postgres checkpoints are write-only orphans never read back. (2) Sync `graph.get_state(config)` runs directly on the asyncio event loop every superstep. (3) `PostgresCheckpointSaver._connect()` opens a brand-new unpooled `psycopg.connect()` per call (N+1 connections in `list()`). (4) `build_checkpointer` prefers volatile 7-day-TTL Redis over PG, uses 2x-bloated hex-in-JSON, duplicates index entries on `lpush`, and its `except` clause misses `psycopg.Error`/`redis.RedisError`. (5) `mirror_runtime` holds a PG `FOR SHARE OF s` lock while writing the full JSON snapshot to disk. | Dual persistence evolved ad-hoc: custom `RuntimePersistence` (`session_runtime_state`) became the real checkpointer while LangGraph's `BaseCheckpointSaver` + `HarnessSupervisor` file mirror remained active on every step. | Severe DB connection churn, event-loop stalls, storage bloat, and `lock_timeout` contention blocking `/cancel` and `/approvals`. |
| **WFL-08** | **P1** | ACI Tool Contracts & Dead Tool Layer | `app/tools/retrieval_tools.py:53,66,95-106`; `app/tools/browser_tools.py:20-55,65,75-76,93,108-110`; `app/tools/search_tools.py:16-42`; `app/guardrails/policy.py:171-210,350-387`; `app/graph/compiler.py:1675,1957,2233,4028` | (1) `app/tools/{search,browser,retrieval}_tools.py` are completely unreferenced by the graph; `scoped_knowledge_base_search` lacks a docstring (crashes LangChain `@tool` with `ValueError`). (2) `browser_tools.py` calls `nest_asyncio.apply()` (corrupting event loop), spawns a new Chromium per call, returns `"Error: ..."` text indistinguishable from page content, uses narrow `"article p, main p, .content p"` selectors, and misses Playwright `TimeoutError`. (3) `guardrails/policy.py:_validate_schema()` silently ignores `"type": "array"` (`source_ids`), `minItems`/`maxItems`/`uuid`. (4) `mcp_node` logs `agent_type=AgentType.BROWSER` because `AgentType` lacks `MCP`. (5) `compiler.py` hardcodes fake `"duckduckgo_search"` name for multi-channel search. | Tool definitions, schemas, validation, and executors drifted across 4 separate locations (`app/tools/`, `guardrails/policy.py`, `compiler.py`, `app/agents/`). | Violates ADRS ACI product-interface contract; invalid `source_ids` bypass schema validation; tool audit logs misattribute MCP calls to Browser and search backends to DuckDuckGo; dead wrappers fail if invoked. |
| **WFL-09** | **P1** | Tool Handoff / Retry Classification | `app/tool_handoff.py:19-25,100-101,113-120,167-170,215-218` | (1) Any tool `TimeoutError` (`tool_result_timeout_unknown`) or escaped exception (`tool_result_unknown:<Type>`) in `bound_tool_node` is converted by `accept_results` into `status='terminal_error'`, permanently preventing retries even when `retry_count == 0`. (2) Non-`OSError`/`RuntimeError` exceptions (`httpx.HTTPError`, `asyncpg.PostgresError`, `PlaywrightError`) escape `bound_tool_node` uncaught and crash `graph.astream`. (3) When `remaining_calls < len(nodes)`, `divmod` assigns `call_allowance=0` to trailing nodes, dispatches them anyway, and marks them `terminal_error: tool_budget_not_reserved`. (4) `max(1, ...)` charges 1 call even for 0-network-call cache hits. | `accept_results` treats all rejection reasons uniformly as `terminal_error` without consulting retryability taxonomy; `prepare_handoffs` does not trim batch size to `remaining_calls`. | Transient network/browser timeouts kill research nodes permanently on first attempt; unexpected SDK errors crash the entire research job. |
| **WFL-10** | **P1** | Worker Dispatch, Leasing & Heartbeat | `app/research_jobs.py:62-92,94-129,185,199-212`; `app/research_worker.py:32-38,51-58`; `app/execution_control.py:109-129` | (1) Hardcoded max-2 concurrent workers (`active >= 2`). (2) `subprocess.Popen` per run/resume pays full cold-start + `SkillRegistry.load()` and leaks `outputs/research-workers/{execution}.log` forever. (3) Dispatcher discards dead child exit codes (`value.poll() is None`), waiting full 120s lease expiry to detect immediate worker crash. (4) `research_worker.py:heartbeat()` has no `try/except`; one DB hiccup kills heartbeat silently while job runs until lease expiry. (5) `research_worker.py:57` marks crashed/timed-out jobs `status='finished'` (`error_category=NULL`), and line 53 double-writes `execution_interrupted` over specific failure categories. (6) `ExecutionControl.observe()` polls PG every `0.75s` and kills the run on the FIRST transient DB blip. (7) `_settle_lost_reads` skips `inflight` tool receipts whose `expires_at > observed_at`, and global `reconcile` never revisits `status='failed'`, stranding `reserved_inflight_tool_calls > 0` forever. | Ad-hoc subprocess supervision without retry tolerance, structured exit-code reconciliation, or periodic settlement of orphaned inflight receipts on failed roots. | Slow crash detection (2 min hang), brittle kills on brief DB blips, mislabeled `finished` job rows, leaked log files, and permanently unresumable sessions due to orphaned inflight receipts. |
| **WFL-11** | **P1** | Monolithic Graph Compiler (`compiler.py`) | `app/graph/compiler.py:1-4153` (esp. `947-1027`, `3076-3870`, `3254` vs `3662`); `app/graph/nodes.py:1-32`; `app/graph/edges.py:1-17` | 4,153-line god-file (`report_node` alone is 794 lines) mixing budget math, failure memory, error taxonomy, 10 nodes, nested thread-bridge callbacks, and graph wiring. `nodes.py`/`edges.py` are empty re-export stubs. `track_tool_call` (lines 947-1027) is dead code mutating `state["tool_histories"]` in-place. `save_report_candidate` (line 3254) references outer-scope variable `surface_view` not assigned until line 3662 (fragile late-binding closure). | Incremental feature additions appended directly into `compiler.py` without modular boundaries. | High defect density, difficult code review, late-binding closure hazards, and heavy cognitive overhead for any orchestration change. |
| **WFL-12** | **P1** | Resume Endpoint Explosion & Forensic Patch Debt | `app/api/research.py:2265,2368-2394,2583-2649,2785-3000+`; `app/research_interruption.py:57,63,137-153,185,198`; `app/recovery_policy.py:37,78-80`; `app/graph/compiler.py:3910-3913,3960-3965` | (1) 11 separate HTTP resume/continuation endpoints and 4 dummy no-op graph resume nodes (`approval_resume`, `analysis_resume`, `report_resume`, `user_resume`). (2) ~450 lines of one-off forensic predicates in `_resume_retained_synthesis` (e.g., matching literal `"name 'APIError' is not defined"` at line 2974) and `ast.literal_eval` scraping OpenAI `"Error code: 429 - "` strings in `research_interruption.py:149-152`. (3) Automatic recovery (`recovery_policy.py:37`) ONLY covers `analyst` stage — transient 429/502/timeout in `planner`, `reflection`, or `report` has zero auto-recovery (`llm_budget.py:310` also sets `max_retries: 0`), and line 78-80 leaks `organization_data` JSON schema into generic structure-repair prompts! (4) `acquisition_resume_node`/`budget_checkpoint_node` reject recovery if any non-tool node lacks `node_id == 'root_synthesis'` (breaking when `root_synthesis_next` or `mcp` exists). | Lack of a unified `CheckpointCursor` + `ContinuationAction` state machine and stage-agnostic retry policy; historical production bugs patched inline in API handlers instead of fixed at root. | Transient LLM errors outside `analyst` abort/pause runs needlessly; non-OpenAI providers fail 429 detection; UI/operators cannot reliably navigate 11 resume routes. |
| **WFL-13** | **P1** | Token Admission Overestimation & Budget Poisoning | `app/llm_budget.py:37-47,138-153,141,209-213,270-275,310` | (1) `request_token_bound` uses `len(utf8_bytes) + 256 + 64*N`, overestimating English prompts by ~4x and CJK prompts by ~2.5-3x → premature `model_context_capability_exceeded` and `token_budget_exhausted`. (2) `settle()` permanently poisons `self.stop_reason = 'provider_usage_exceeded_reservation'` whenever provider `total > reserved_tokens`, even by 1 token while well below `self.limit`. (3) `max_retries=0` disables transport-level jittered retries for transient 429/5xx across all non-analyst stages. (4) Hardcoded `deepseek-flash` thinking-disable hack inside budget layer. | Byte-count heuristic used as exact token bound; over-strict single-call reservation check conflated with root limit breach; retry responsibility dropped between SDK and non-analyst nodes. | False-positive context/budget pauses waste 60–75% of model context window and abort runs on tiny provider accounting variance or brief HTTP 502s. |
| **WFL-14** | **P1** | DAG Backoff Spin-Loop & Unchecked Scheduler Edge Cases | `app/graph/compiler.py:1174,1232,1248-1249,1324-1352,1555-1593,1947`; `app/graph/state.py:243-284` | (1) `dag_executor_node` sleeps max 5.0s per superstep during retry backoff, spinning up to 12 full `dag_executor -> dag_aggregator -> dag_executor` graph cycles (12 full DB/file/LG snapshots + SSE bursts) for a 60s `Retry-After`. (2) `parallel_limit` checks `remaining_calls` but ignores `remaining_seconds <= 0`, allowing zero-TTL handoffs that fail `result_lease_expired`. (3) `browser_node:1947` silently slices `browser_nodes[:max_results]` without emitting `skipped` `node_outcomes` for dropped nodes (unlike `search_node:1661-1663`). (4) `DAGDefinition.get_executable_order()` (`state.py:243-284`, still called at `compiler.py:1174` & `state.py:294`) has no cycle detection (silently drops cyclic nodes) and raises `KeyError` on dangling edges. | Synchronous sleep-chunking loop inside LangGraph node; incomplete boundary checks across node types; duplicate topological-sort implementations (`state.py` vs `planning_control.py:dependency_batches`). | Unnecessary DB/SSE storms during rate-limit backoff; silent node drops in `browser_node`; potential `KeyError`/silent drops in DAG visualization. |
| **WFL-15** | **P1** | Dual/Legacy Execution Paths & Unrecoverable Native Loop | `app/openminion_research.py:1-713` (esp. `24,574-576`); `app/native_research.py:149-229` (esp. `174,180-211`); `app/agents/browser.py:376-455` | (1) `openminion_research.py` (713 lines) maintains an entire parallel SDK orchestrator that mutates process-global `os.environ["OPENMINION_HOME"]` under a global lock, duplicating search/read/synthesis/audit — yet core `app/` only imports its 48-line `_PageText` HTML parser (`organization_corpus.py:258`, `source_sync.py:268`). (2) `native_research.py:prepare_self_rag` runs sequential per-passage inference with TWO full DB checkpoints per passage (`2*N + 3` writes) and hard-stops with `ValueError('self_rag_response_recovery_required')` on line 174 if interrupted mid-passage, with no recovery handler. (3) `PageAnalyzer` in `browser.py:376-455` is unbudgeted dead code. | Experimental OpenMinion CLI and native Self-RAG/Search-R1 adapters coupled into core modules without extracting shared primitives or integrating with unified recovery. | Architectural drift, global env-var hazard if invoked in-process, unrecoverable Self-RAG interruptions, and maintenance drag. |
| **WFL-16** | **P1** | Reflection→Replan Misalignment & False-Positive Replan Trigger | `app/graph/compiler.py:2985-3009`; `app/agents/reflection.py:304,332,359-370`; `app/planning_control.py:356-401` | (1) `replan_node` **never passes `verification.revision_focus`, `hallucinated_claims`, or `conflicts`** into `PlannerAgent.create_dag()` — `planning_hints` only includes failure memory, learning hints, and perspectives! (2) When reflection fails JSON parsing or hits a provider error, `_default_result()` sets `needs_revision=True` with non-empty `revision_focus`, which under `readiness` mode (`planning_control.py:357`) sets `gaps=['material_research_focus']` and triggers a **full expensive replan + web collection cycle** just because reflection errored! | Broken inter-stage handoff contract between `reflection_node` and `replan_node`; failure sentinel conflated with substantive evidence gap. | Replanning runs "blind" without knowing which claims failed verification (MAST Failure Mode 2.1/3.3), and transient reflection parse errors waste entire research cycles. |
| **WFL-17** | **P1** | Budget Policy Sprawl & Organization-Only Forecasting | `app/adaptive_budget.py:5-7,10-46,246-284`; `app/research_limits.py:120-127,155-161`; `app/graph/compiler.py:276-399,437-481`; `app/db/execution_control.py:42-95` | 4 coexisting `budget_policy_version` modes (v1–v4) + `unlimited`; `adaptive_budget.remaining_work()` models only `organization_research` (`modules`/`deep_dive`/`corpus_progress`), yielding `analysis_units=0` for ordinary deep research. Usage is mirrored across 5 places (`session.total_tokens`, `budget_state.used_total_tokens`, `llm_usage`, `model_requests`, `research_model_receipts`), needing `repeated_rollup_usage()` reconciliation heuristics to undo double-counting. | Budget policies evolved via versioned conditionals instead of a single normalized `BudgetPolicy` + receipt-derived ledger; scale semantics ("小范围/小规模") not uniformly bound. | General deep-research tasks get misallocated stage reserves; budget accounting is opaque and error-prone across resumes. |
| **WFL-18** | **P2** | `PublicBrowserGateway` Error Conflation & Double Request Counter | `app/tools/public_browser.py:18-19,44-50` | Timeout (`remaining <= 0`), request cap (`remaining_requests <= 0`), and byte cap (`limit <= 0`) all raise `ChannelError("output_limit")`. Both `self.remaining_requests` and `self.budget.take()` decrement separately, diverging whenever HTTP redirects occur. | Redundant counters and coarse exception code. | Timeout failures are misclassified as terminal `output_limit` instead of retryable `timeout`. |
| **WFL-19** | **P2** | `SearchAgent` Plain-Web SSRF/Channel Bypass & Broken CJK Ranking | `app/agents/search.py:79,127,154,266-275,301-302` | (1) When `owner_id is None` and optional params are omitted (`line 301-302`), `execute_search` bypasses `ChannelService` and calls unpooled `requests.get()` directly (bypassing `HttpReader` pinned DNS/TLS controls). (2) `execute()` calls blocking `time.sleep(0.5)`. (3) `_rank_results()` tokenizes with `.split()` (whitespace only), assigning `overlap = 0` to Chinese queries. | Legacy fallback path retained alongside `ChannelService`. | Inconsistent security/retry enforcement across search call sites and degraded CJK ranking on legacy path. |
| **WFL-20** | **P2** | Cross-Process SSE Redundancy & Thread-to-Loop Bridge Fragility | `app/observability/sse_manager.py:32-81`; `app/api/research.py:1079,2579,3609`; `app/execution_control.py:50-65,172-197`; `app/graph/compiler.py:2678-2687,3211-3217,3305-3310` | (1) Worker populates unused worker-local `SSEManager` memory buffers while API polls `research_execution_events` every `0.75s` and re-runs `authorize()` per row. (2) Three duplicated `run_coroutine_threadsafe(...).result(timeout=30)` bridges in `compiler.py` + one in `execution_control.py:191-197` fail hard on 15s/30s DB latency and leave `future.cancel()` unawaited. (3) Dead `BackgroundTasks` params across 9 API handlers. | Migration from in-process FastAPI `BackgroundTasks` to detached `research_worker` subprocess left legacy in-process SSE and sync-in-thread bridges behind. | Wasted memory/DB polling, fragile 30s bridge timeouts turning slow checkpoints into task pauses. |
| **WFL-21** | **P2** | `CommandRunner` 50 Hz Busy-Wait & Unpooled `HttpReader` Connections | `app/channels/execution.py:151,204,278,342-356` | `CommandRunner.run()` polls subprocess stdout/exit every `20ms` (50 Hz busy-wait). `HttpReader.read()` opens and closes a fresh TCP+TLS `_PinnedHTTPS` connection per request (zero keep-alive reuse per pinned `(host, ip)`). `classify_failure()` relies on ad-hoc substring checks. | Custom `http.client` wrapper without per-host pinned connection cache and thread-polling loop instead of `select`/blocking join with timeout. | Elevated CPU wakeups under concurrent CLI tools and repeated TLS handshake latency when fetching multiple pages from the same host (e.g., `arxiv.org`). |

---

## 3. Top-Tier Academic Literature & Mature OSS Survey (2024–2026)

### 3.1 Top-Tier Conference & Journal Literature

| Paper / Source | Venue & Year | Core Mechanism & Empirical Findings | Direct Adaptation to ADRS (Minimal-Structure Fit) |
| :--- | :--- | :--- | :--- |
| **SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering** (Yang et al., Princeton/Stanford) | **NeurIPS 2024** | Introduces **ACI** as a first-class discipline: constrained inputs, *poka-yoke* validation before side effects, windowed/bounded structured outputs, and explicit empty-state vs error feedback. Proves ACI design yields large reliability gains without changing model weights. | Replace fragmented `app/tools/` + `guardrails/policy.py` + `compiler.py` string dicts with one canonical `ToolSpec` + `ToolResultEnvelope` contract distinguishing `ok`, `empty` (with reason), `retryable_error`, `terminal_error`, and `approval_required` (`WFL-03`, `WFL-08`). |
| **Building Effective Agents** (Anthropic Research) | **Anthropic Technical Report, Dec 2024** | Advocates **minimal composable workflows** (augmented LLM → routing → parallelization → evaluator-optimizer) before complex multi-agent frameworks; emphasizes spending equal or more engineering effort on ACI *poka-yoke* schemas and actionable error hints than on prompts. | Directly validates `docs/DESIGN_PRINCIPLES.md`: decompose monolithic `compiler.py` into clean functional modules without adding new autonomous agents; make every tool self-describing with strict Pydantic v2 validation (`WFL-08`, `WFL-11`). |
| **Why Do Multi-Agent LLM Systems Fail? (MAST Taxonomy)** (Cemri, Stoica, Zaharia, Gonzalez et al., UC Berkeley) | **arXiv / NeurIPS Workshop & Systems Track 2025** | Analyzes 1,600+ traces across 7 MAS frameworks ($\kappa=0.88$), identifying 14 failure modes across **System Design** (state/context loss, termination deficits), **Inter-Agent Misalignment** (handoff loss, role overlap, hallucination cascades), and **Verification/QC** (superficial verification, failure to self-correct). Shows architectural fixes beat stronger base models. | Directly diagnoses `WFL-05` (state reducer leak), `WFL-16` (`replan_node` dropping `revision_focus` — classic MAST Cat-2/Cat-3 failure), and `WFL-01` (swallowed stop signals). Drives explicit typed handoff payloads (`ReplanBrief`) and deterministic termination invariants. |
| **Large Language Models Cannot Self-Correct Reasoning Yet** (Huang et al.) & **When Can LLMs Actually Correct Their Own Mistakes?** (Kamoi et al.) | **ICLR 2024** & **TACL 2024** | Proves intrinsic LLM self-critique without grounded external verification often degrades accuracy and wastes compute. Self-correction succeeds only when anchored to **external deterministic oracles/verifiers** (source excerpts, schema validators, execution feedback) with strict iteration bounds. | Never trigger replanning on reflection parse failures (`WFL-16`); keep reflection strictly grounded in verifiable evidence gaps (`hallucinated_claims`, `conflicts`, unmet required facets) with deterministic no-gain & max-replan cutoffs (`planning_control.py`). |
| **An LLM Compiler for Parallel Function Calling (LLMCompiler)** (Kim et al., UC Berkeley) | **ICML 2024** | Compiles plans into explicit dependency DAGs and dispatches independent tool tasks concurrently with dynamic join/replan only when outputs invalidate downstream assumptions. | Aligns with ADRS's DAG executor (`dag_executor` → `Send` fan-out → `dag_aggregator`), highlighting the need to fix `WFL-09`/`WFL-14` (batch size bounded by `remaining_calls` AND `remaining_seconds`, cycle-safe single topo-sort, zero busy-spin backoff). |
| **AFlow: Automating Agentic Workflow Generation** (Zhang et al.) | **ICLR 2025 (Oral)** | Represents agentic workflows as typed code graphs over explicit operators and conditional edges, optimizing operator placement and review-revise loops via execution feedback rather than brittle prompt sprawl. | Reinforces keeping ADRS's graph topology clean, minimal, and explicit in code (`planner → dag_loop → analyst → reflection → [replan | report]`) rather than hiding state machines inside 800-line node closures (`WFL-11`). |
| **SagaLLM: Context Management, Validation, and Transaction Guarantees for Multi-Agent LLM Planning** (Chang et al.) | **PVLDB / VLDB 2025** | Applies the **Saga pattern** to multi-agent workflows: explicit compensable transactions, modular checkpoints, independent validation boundaries, and structured rollback/compensation rather than ad-hoc retries. | Guides `WFL-07`, `WFL-10`, `WFL-12`: unify pause/approval/interruption/budget continuation around one transactional PostgreSQL `CheckpointCursor` with idempotent receipt settlement and clean compensation of expired inflight reservations. |
| **AIOS: LLM Agent Operating System** (Mei et al.) & **AgentSpec** (Wang et al.) | **COLM 2025** & **arXiv / Systems-Security 2025** | Separates OS-like runtime resource scheduling (concurrency quotas, preemption, context/budget isolation) and deterministic runtime constraint enforcement (`trigger -> predicate -> enforce`) from agent reasoning logic. | Directly informs `WFL-01` (dedicated preemptive `ExecutionControlSignal`), `WFL-06` (active-execution clock accounting), `WFL-10` (configurable worker concurrency & healthy heartbeat supervision), and `WFL-13` (accurate tokenizer-aware budget admission). |

### 3.2 Mature Open-Source Production Patterns

| OSS System | Key Architectural Patterns | Lessons & Direct Takeaways for ADRS |
| :--- | :--- | :--- |
| **LangGraph Durable Execution (v0.3–v1.x, 2025–2026)** | Stable `thread_id = session_id` cursor; `PostgresSaver` with connection pool; `interrupt(payload)` + `Command(resume=...)` instead of dummy resume nodes; explicit `Replace` vs `Append` state reducers; idempotency keys on all side-effecting activities. | **Critical finding for ADRS**: Because ADRS already uses PostgreSQL `session_runtime_state` + `research_model_receipts` + `research_tool_receipts` as its transactional authority (co-located with `research_sessions` row locks!), keeping a *second* LangGraph Redis/Postgres `BaseCheckpointSaver` on random throwaway `thread_id`s is pure anti-pattern (`WFL-07`). **Minimal-structure choice**: compile the graph with `checkpointer=None` (or lightweight in-run `MemorySaver` only for intra-run `get_state().next` inspection) while PostgreSQL `session_runtime_state` remains the **single durable authority** — OR consolidate into a single pooled PG checkpointer. Keeping PG `session_runtime_state` as single authority is simpler, preserves atomic `FOR UPDATE` fencing with `research_sessions`, and eliminates 100% of dual-persistence split-brain! |
| **Temporal & Restate** | Deterministic workflow spine vs non-deterministic activities; **error-class-aware retries** (respecting `Retry-After`, never blindly retrying HTTP 400/auth/billing); **non-blocking durable timers** instead of sleeping inside worker loops; zero-resource long waits during HITL approvals (active clock pauses while suspended!). | Directly fixes `WFL-06` (pause clock stops active timer!), `WFL-09` (timeout/5xx/429 are retryable with jittered backoff; auth/schema/scope errors are terminal), `WFL-13` (bounded transport retry for transient LLM 429/5xx across *all* stages, not just `analyst`), and `WFL-14` (single interruptible wait instead of 12 superstep spin loops). |
| **DBOS Transact (VLDB / Production Python)** | Co-locates workflow checkpoints, idempotency receipts, and business state in the **same PostgreSQL ACID transaction**, preventing lost writes and duplicate external billing on crash recovery. | Validates ADRS's existing PG `research_sessions` + `session_runtime_state` + `research_*_receipts` design, and proves why `HarnessSupervisor` file I/O MUST be moved **outside** the PG `FOR SHARE` transaction (`WFL-07`) and why the redundant Redis/PG LangGraph checkpointer should be retired! |
| **LangChain Open Deep Research & ByteDance DeerFlow 2.0** | Clean 3-phase spine (`Scope/Clarify → Parallel Research → Synthesize/Report`), strict context isolation per worker branch, explicit typed `ResearchBrief` flowing into every sub-step, and bounded parallel fan-out. | Aligns with ADRS's `tool_payload()` projection (`tool_handoff.py:35-71`) and reinforces passing a clean typed `ReplanBrief` (with `revision_focus`, `hallucinated_claims`, `conflicts`) into `replan_node` (`WFL-16`) and integrating `ScaleBudgetContract` from `@intent-scale` (`WFL-17`). |
| **CrewAI & AutoGen (→ Microsoft Agent Framework) Production Lessons** | Open-ended conversational loops (legacy AutoGen) and opaque hierarchical delegation (CrewAI) cause infinite ping-pong, state drift, and undebuggable failures; industry converged on **explicit typed state machines + external deterministic governance control plane**. | Confirms ADRS was right to choose an explicit DAG + StateGraph + deterministic control plane rather than autonomous chat swarms — now ADRS must **prune its own accumulated patch complexity** (`compiler.py`, 11 resume endpoints, `openminion_research.py`) to realize that simplicity. |

---

## 4. 1-to-1 Concrete Engineering Solutions (Phase-2 Architecture)

Every solution below maps 1-to-1 to `WFL-01..WFL-21` while strictly respecting ADRS's **minimal-structure** and **ACI product-interface** principles (no new external services, no new agent roles, zero breaking changes to external HTTP paths or security invariants).

### 4.1 Unified Control-Plane Exception & Error Taxonomy (`WFL-01`, `WFL-09`, `WFL-13`, `WFL-18`)

Create a small, zero-dependency module **`app/workflow_errors.py`** (~120 lines) defining clean separation between **Control Signals** (never swallowed by tool/agent `except` handlers) and **Typed Domain/Tool Errors**:

```python
class ExecutionControlSignal(Exception):
    """Base for control-plane aborts; NEVER subclass RuntimeError so generic tool
    `except (OSError, RuntimeError, ...)` blocks cannot swallow cancellation/revocation."""
    def __init__(self, reason: str, *, category: str, resumable: bool = False):
        self.reason = reason
        self.category = category
        self.resumable = resumable
        super().__init__(reason)

class ExecutionCanceled(ExecutionControlSignal): ...        # execution_canceled
class ExecutionSuperseded(ExecutionControlSignal): ...      # execution_superseded
class ExecutionAuthRevoked(ExecutionControlSignal): ...     # execution_authorization_revoked
class ExecutionBudgetExceeded(ExecutionControlSignal): ...  # token/time/cost/tool budget stop
```

- **Backward compatibility**: Alias `TokenBudgetExceeded = ExecutionBudgetExceeded` in `app/llm_budget.py` (so all `except TokenBudgetExceeded:` clauses in `compiler.py`, `reflection.py`, `native_research.py` continue to match **only** budget/model stops, while `ExecutionControl.check()` raises `ExecutionCanceled` / `ExecutionSuperseded` / `ExecutionAuthRevoked` for non-budget stops!).
- **Explicit re-raise rule**: At every broad catch block (`compiler.py` tool nodes, `tool_handoff.py:bound_tool_node`, `browser.py:open_and_browse`, `search.py:execute`, `public_browser.py:route`), add `except ExecutionControlSignal: raise` BEFORE domain error catches.
- **Unified Error Classification Table** (single source of truth replacing scattered sets in `compiler.py:774,853-891`, `research_interruption.py:4-8`, `recovery_policy.py:14-26`):

| Error Class | Categories | Retryable? | Backoff / Next Action |
| :--- | :--- | :--- | :--- |
| `control_abort` | `execution_canceled`, `execution_superseded`, `execution_authorization_revoked` | Never | Immediate clean stop; never mark as `terminal_error` tool failure. |
| `budget_stop` | `token_budget_exhausted`, `wall_clock_limit`, `tool_call_limit`, `cost_limit`, `model_time_reservation_exhausted` | Only via owner budget revision | Pause cleanly at committed boundary; preserve active artifacts. |
| `transient_retryable` | `timeout`, `tool_result_timeout_unknown`, `network`, `upstream_429`, `rate_limited`, `upstream_5xx`, `upstream_error`, `temporary_db`, `provider_connection`, `provider_timeout`, `provider_5xx` | Yes (bounded `max_retries`) | Exponential backoff + jitter, honoring `Retry-After` (cap 60s). |
| `output_repairable` | `analysis_output_incomplete`, `model_output_limit`, `insufficient_context_budget`, `reflection_parse_error` | Yes (bounded, max 2) | Repack context / tighten schema instruction; never trigger full replan on parse failure. |
| `terminal_policy` | `schema_validation`, `permission_denied`, `approval_denied`, `tool_not_allowed`, `domain_blocked`, `source_out_of_scope`, `data_governance`, `tls_validation_failed`, `billing_rejected`, `auth_required`, `not_found`, `empty_content` | Never | Record explicit gap/reason; continue remaining valid branches or surface actionable remediation. |

- **Fixes in `tool_handoff.py` (`WFL-09`)**:
  - Catch `ExecutionControlSignal` first and re-raise immediately (settling receipt as `interrupted`).
  - Catch `(Exception,)` (after `CancelledError` & `ExecutionControlSignal`) so `httpx.HTTPError`, `PlaywrightError`, and `asyncpg.PostgresError` cannot crash `graph.astream`.
  - In `accept_results()`, classify `error` through the unified table: `tool_result_timeout_unknown` and transient network exceptions emit `status='retryable_error'` (respecting `node.max_retries` and `failure_memory`), while lease/binding/permission conflicts emit `status='terminal_error'`.
  - In `prepare_handoffs()`, cap batch size to `min(len(nodes), remaining_calls)` (when `not unlimited` and `remaining_seconds > 0`) so NO node is ever dispatched with `call_allowance == 0`.
  - For 0-network-call cache hits (`backend == 'task-cache'`, `call_count == 0`), charge `0` external calls instead of `max(1, 0)`.
- **Fix in `public_browser.py` (`WFL-18`)**:
  - Replace dual counter (`self.remaining_requests` + `self.budget`) with `self.budget` as sole authority.
  - Distinguish `remaining <= 0` → `ChannelError("timeout")`, `remaining_requests <= 0` → `ChannelError("budget_exceeded")`, `limit <= 0` → `ChannelError("output_limit")`.

---

### 4.2 Canonical ACI Tool Registry & `app/tools/` Repair (`WFL-03`, `WFL-08`, `WFL-19`)

Create **`app/tools/contracts.py`** (~180 lines) as the **single source of truth** for ADRS's ACI across `compiler.py`, `guardrails/policy.py`, `graph/approval.py`, and `app/tools/`:

```python
class ToolResultEnvelope(BaseModel):
    """Canonical ACI output contract distinguishing success, explicit empty, and typed errors."""
    tool_name: str
    status: Literal["success", "empty", "retryable_error", "terminal_error", "awaiting_approval", "skipped"]
    items: list[dict[str, Any]] = Field(default_factory=list)
    result_count: int = 0
    empty_reason: str | None = None          # e.g., "no_in_scope_leads", "no_matching_chunks"
    error_category: str | None = None        # from unified taxonomy
    retryable: bool = False
    recovery_hint: str | None = None         # actionable next step for planner/user
    provenance: dict[str, Any] = Field(default_factory=dict)  # channels, backend, final_url, truncated
    cost: dict[str, Any] = Field(default_factory=dict)        # network_calls, duration_ms, tokens_used
```

1. **Canonical Tool Names & Pydantic v2 Input Models** (eliminating fake `"duckduckgo_search"` and broken `_validate_schema` array ignore):
   - `web_search` (alias `"duckduckgo_search"` preserved for legacy audit/approval rows): `WebSearchInput(query: str [2..2048], channels, limit [1..100], query_variants [1..4])`.
   - `browse_webpage`: `BrowseWebpageInput(url: HttpUrl, max_chars: int [200..160000] = 8000, extraction_level: Literal["snippet","skim","deep"] = "deep")`.
   - `knowledge_base_search`: `KnowledgeBaseSearchInput(query: str [2..2048], top_k: int [1..20] = 10, group: str | None = None, context_mode: Literal[...] = "source_preference", source_ids: list[UUID] | None [max_length=2] = None)`.
   - `mcp_tool`: Add `AgentType.MCP = "mcp"` to `app/graph/state.py` (`WFL-08`), eliminating mislabeling MCP tool audits as `AgentType.BROWSER`.
2. **Canonical `build_approval_payload(node, tool_name, state)`** (`WFL-03`):
   - Used by BOTH `compiler.py` (when issuing approval) AND `app/graph/approval.py:action_payload()` (when verifying resolution).
   - For `knowledge_base_search`, includes `source_ids` iff `node.source_ids` is non-empty — completely fixing the `approval_payload_changed` deadlock!
   - For `browse_webpage`, uses actual configured `max_chars` (not hardcoded `2000`).
3. **Fix `_validate_schema()` in `app/guardrails/policy.py`** (`WFL-08`):
   - Validate via Pydantic v2 models from `app/tools/contracts.py` (or add full `array` / `minItems` / `maxItems` / `items` / `uuid` validation), ensuring `source_ids` and all typed parameters are truly enforced.
4. **Repair `app/tools/` wrappers** (`WFL-08`):
   - `retrieval_tools.py`: Add clear docstring to `scoped_knowledge_base_search`, return JSON-serialized `ToolResultEnvelope`.
   - `browser_tools.py`: Remove `nest_asyncio.apply()` and `asyncio.set_event_loop` mutation (run via `asyncio.run` in worker thread or async `coroutine=` tool); catch `PlaywrightError`/`PlaywrightTimeoutError`; delegate to `BrowserAgent.open_and_browse()` instead of duplicating narrow Playwright CSS selectors; return `ToolResultEnvelope`.
   - `search_tools.py`: Rename primary tool to `web_search` (keep `duckduckgo_search` compatibility alias), validate input via `WebSearchInput`, return `ToolResultEnvelope`.
5. **Fix `app/agents/browser.py` (`WFL-04`, `WFL-15`)**:
   - **Line 164**: `await asyncio.sleep(1000)` → `await asyncio.sleep(1.0)` (respecting remaining deadline!).
   - **Line 223**: `await asyncio.sleep(500)` → `await asyncio.sleep(0.5)`.
   - Remove dead unbudgeted `PageAnalyzer` class (`lines 376-455`) or mark explicitly deprecated and raise if called without `request_budget`.
6. **Fix `app/agents/search.py` (`WFL-19`)**:
   - Route plain-web search through `HttpReader` (pinned DNS/TLS, SSRF-safe) instead of bare `requests.get()`.
   - Replace `time.sleep(0.5)` with `control.event.wait(0.5)` (interruptible on cancellation).
   - Upgrade `_rank_results()` to support CJK bigrams/character tokens alongside whitespace tokens.

---

### 4.3 State Machine, Reducers & Modular Graph Refactor (`WFL-05`, `WFL-07`, `WFL-11`, `WFL-14`, `WFL-16`)

#### Clean Graph Topology (Preserving Exact ADRS Lifecycle, Eliminating Dummy Nodes & Spin-Loops)

```mermaid
flowchart TD
    START(["START"]) -->|"fresh run"| Planner["planner_node"]
    START -->|"unified resume cursor"| Router["resume_router"]
    Router -->|"planner / dag_executor / analyst / reflection / replan / report"| Target["Target Stage Node"]
    Planner -->|"paused"| END(["END"])
    Planner -->|"ready"| Exec["dag_executor_node"]
    Exec -->|"Send() parallel batch (<= max_parallel & remaining_calls)"| Tools["bound_tool_node (search | browser | rag | mcp)"]
    Exec -->|"no runnable batch"| Agg["dag_results_aggregator"]
    Tools --> Agg
    Agg -->|"pending_approvals"| Approval["approval_reviewer_node"] --> END
    Agg -->|"retryable ready / next batch"| Exec
    Agg -->|"all done or hard_stop"| Analyst["analyst_node"]
    Analyst -->|"paused & auto_recoverable"| Recover["automatic_recovery_node"]
    Analyst -->|"paused & not recoverable"| END
    Analyst -->|"public_read / search_r1"| Exec
    Analyst -->|"reused unchanged"| Report["report_node"]
    Analyst -->|"ready"| Reflect["reflection_node"]
    Recover -->|"running"| Analyst
    Recover -->|"discovery"| Exec
    Recover -->|"blocked"| END
    Reflect -->|"replan (with typed ReplanBrief)"| Replan["replan_node"]
    Reflect -->|"generate_report"| Report
    Reflect -->|"paused / budget_stop"| END
    Replan -->|"ready"| Exec
    Replan -->|"provider unavailable"| Report
    Replan -->|"paused"| END
    Report --> END
```

1. **Modularize `app/graph/compiler.py` (4,153 lines → 6 clean cohesive modules, `WFL-11`)**:
   - `app/graph/budget.py` (~320 lines): `_build_budget_state`, `_apply_llm_usage_to_state`, `_stage_model_budget`, `_channel_budget`, `_apply_budget_breaker`, `_model_budget_pause`.
   - `app/graph/failure_memory.py` (~220 lines): `_build_failure_memory`, `_should_retry_node`, `_compute_next_retry_at`, `_format_failure_memory_notes`, backoff policy.
   - `app/graph/tool_nodes.py` (~500 lines): Unified `_execute_tool_node` template + `search_node`, `browser_node`, `rag_node`, `mcp_node` (eliminating ~400 lines of copy-pasted schema/approval/audit boilerplate across the 4 nodes!).
   - `app/graph/synthesis_nodes.py` (~650 lines): `planner_node`, `analyst_node`, `reflection_node`, `replan_node`, `report_node` (extracting report surface/reader/delivery checkpoint helpers into `app/report_checkpoints.py` so `report_node` shrinks from 794 lines to <250 lines and eliminates the `surface_view` late-binding closure hazard at line 3254!).
   - `app/graph/edges.py` (~180 lines): `execute_tool_batch`, `should_continue_dag`, `should_revise`, `route_after_analyst`, `route_after_planner`, `route_after_replan`, `route_resume`.
   - `app/graph/nodes.py`: Re-exports all node callables cleanly for 100% backward import compatibility.
   - `app/graph/compiler.py` (~150 lines): Pure `StateGraph` assembly (`compile_research_graph()`), removing dead `track_tool_call` decorator.

2. **Fix State Reducers & Initialization (`WFL-05`)**:
   - Introduce explicit reducer `merge_by_key(key_field)` / `ReplaceableList` sentinel (`{"__replace__": True, "items": [...]}`) in `app/graph/state.py`:
     - `collected_evidence`: deduplicate/upsert by `evidence_id` (prevents duplicates on replay; preserves all evidence across replan rounds while allowing explicit replacement).
     - `node_outcomes`: support explicit plan-version scoping + `Replace` on `replan_node` (and filter `latest_outcomes` in `dag_executor_node` by `plan_version` / `operation_id`).
     - `pending_approvals`: use **replace semantics** (current pending set for this superstep) or ID-keyed merge with explicit clear, so `approval.py` and `approval_reviewer_node` actually clear resolved approvals!
   - Initialize ALL declared `ResearchState` keys in `create_initial_state()` (`evidence_ledger={}`, `evidence_access_gaps=[]`, `analysis_workflow=None`, `method_workflow=None`, `research_method_status=None`, `model_routing=None`) and delete the duplicated docstring/comment block (`state.py:691-725`).
   - Replace `DAGDefinition.get_executable_order()` body (`state.py:243-284`) with a delegation to `dependency_batches(self.nodes)` (`planning_control.py:65`) so there is **one** cycle-safe, dangling-edge-safe topological sort across the entire codebase (`WFL-14`).

3. **Fix Reflection → Replan Handoff & False-Positive Replan (`WFL-16`)**:
   - In `app/agents/reflection.py`: when reflection encounters a JSON parse or provider error (`_default_result()`), set `needs_revision=False` and `response_status='response_error'` (with an explicit `review_status` caveat that reflection was degraded and final report claim audit remains mandatory) — **NEVER** trigger a costly replan cycle from a reflection parse glitch!
   - In `app/graph/compiler.py` (`replan_node`): construct a concise structured **`ReplanBrief`** from `state.get("verification")`:
     - `revision_focus`
     - top unresolved `hallucinated_claims` (claim + reason + suggested_fix)
     - unresolved `conflicts` (`claim_a` vs `claim_b`)
     - `gap_reasons` from `iteration_control`
     and inject it into `planning_hints` passed to `PlannerAgent.create_dag()` AND record a `replan_diff` (added/changed queries + trigger reasons) in `plan_manifest['adjustments']` and SSE `plan_changed` events (directly satisfying ADRS Transparency Principle #2!).

4. **Eliminate Backoff Spin-Loop & Edge Cases in `dag_executor_node` (`WFL-14`)**:
   - When `not current_batch and deferred_retries`, sleep once up to `min(wait_seconds, remaining_seconds, 60.0)` using `control.event.wait(delay)` (waking immediately on cancellation!) and immediately re-evaluate runnable nodes **inside the same superstep** instead of cycling `dag_executor -> dag_aggregator -> dag_executor` 12 times.
   - Check `remaining_seconds <= 0` alongside `remaining_calls <= 0` when computing `parallel_limit`.
   - In `browser_node`, emit explicit `status='skipped', error_category='browser_node_limit'` `NodeOutcome` for any nodes beyond `max_results` (matching `search_node:1661-1663`).

---

### 4.4 Single-Authority Durable Persistence & Active-Clock Accounting (`WFL-02`, `WFL-06`, `WFL-07`)

1. **Single Authoritative Durable Store (Eliminate Split-Brain, `WFL-07`)**:
   - **PostgreSQL (`research_sessions` + `session_runtime_state` + `research_*_receipts`) is the sole durable state authority** (DBOS co-located ACID pattern).
   - **Retire write-only LangGraph external checkpointer on throwaway `thread_id`s**:
     - Compile the cached/reusable graph in `compile_research_graph(checkpointer=None)` with lightweight in-memory `MemorySaver()` scoped strictly per worker process invocation (only needed to read `snapshot.next` for cooperative pause boundaries and `update_state(..., as_node=...)` on entry) — **zero** redundant Redis/PG checkpoint writes and **zero** unpooled `psycopg.connect()` per superstep!
     - Keep `PostgresCheckpointSaver` in `app/graph/checkpointer.py` refactored to accept a pooled connection factory (`psycopg_pool.ConnectionPool` or shared DSN pool) and catch `psycopg.Error` / `redis.RedisError` ONLY if explicitly opted in via `LANGGRAPH_EXTERNAL_CHECKPOINTER=true` for debugging/time-travel.
     - Replace sync `graph.get_state(config)` on the event loop (`research.py:3664`) with `await graph.aget_state(config)`.
   - **Decouple `HarnessSupervisor` file mirror from PG `FOR SHARE` lock (`WFL-07`)**:
     - In `app/execution_control.py:212-265`, read the authoritative DB row inside a brief read transaction, **close/release the DB connection**, and then perform the best-effort `asyncio.to_thread(harness.upsert_task, ...)` disk write outside any DB lock (with a monotonic `checkpoint_seq` guard inside `upsert_task` so an out-of-order write never overwrites a newer seq).

2. **Active-Execution Wall-Clock vs Idle Pause Clock (`WFL-06`)**:
   - Add two explicit fields to `budget_state`:
     - `active_elapsed_seconds: float` (accumulated strictly during `status == 'running'` execution segments, flushed atomically on pause/completion/failure/checkpoint)
     - `segment_started_at: str | None` (UTC ISO timestamp when the current running worker segment began)
     - `paused_seconds_total: float` (for full UI/audit transparency)
   - Update `effective_research_start()` / `dispatch_clock()` (`app/research_limits.py`) and `_build_budget_state()`:
     - For new/migrated tasks (`budget_policy_version >= 4` or `active_elapsed_seconds` present): compute `elapsed = active_elapsed_seconds + (now - segment_started_at)` while running, and `elapsed = active_elapsed_seconds` while paused/queued!
     - Keep a separate generous session-lifetime TTL (e.g., 7 days) for abandoned paused sessions, completely decoupled from `max_wall_clock_seconds`.
   - Backward compatibility: legacy snapshots lacking `active_elapsed_seconds` fall back safely to existing `elapsed_wall_clock_seconds`.

3. **Fix `diagnose_stop` `KeyError('analysis')` Crash (`WFL-02`)**:
   - In `app/research_diagnostics.py:343-344`, add `'analysis': '继续分析'` and `'budget': '调整额度'` to `action_label` AND use `.get(result['action'], '')` defensively.
   - Add a `continuation` object to `diagnose_stop` output (`{'endpoint': ..., 'action_type': ..., 'resumable': bool}`) so frontend components have a single deterministic continuation pointer.

---

### 4.5 Worker Supervision, Leasing, Receipt Reconciliation & Unified Continuation (`WFL-10`, `WFL-12`, `WFL-13`, `WFL-15`, `WFL-17`, `WFL-20`, `WFL-21`)

1. **Worker Dispatcher & Lease Reliability (`WFL-10`)**:
   - **Configurable concurrency**: Replace hardcoded `active >= 2` (`research_jobs.py:185`) with `settings.research.max_concurrent_workers` (env `RESEARCH_MAX_CONCURRENT_WORKERS`, default `4`, bounded `1..16`).
   - **Immediate dead-child crash detection**: In `ResearchDispatcher._dispatch()`, inspect `exit_code = proc.poll()` on tracked `self.children`. If `exit_code is not None` and DB job is still `status='running'`, immediately expire its lease (`lease_until = NOW() - INTERVAL '1 second'`) and trigger `reconcile(conn)` — cutting crash recovery latency from **120 seconds to ~2 seconds**!
   - **Log retention**: Rotate/prune `outputs/research-workers/*.log` older than 7 days or beyond 200 files during dispatcher housekeeping.
   - **Resilient heartbeat (`research_worker.py:32-38`)**: Wrap DB lease renewal in `try/except`, tolerating up to 3 consecutive transient DB errors (45s grace inside the 120s lease) before canceling the task.
   - **Accurate job terminal status (`research_worker.py:51-58`)**: Track `job_status = 'finished'` vs `'failed'` vs `'timed_out'` vs `'canceled'` + `error_category`; never overwrite a crashed/timed-out job as `status='finished'`; check whether `run_research_workflow` already persisted a terminal failure before calling `persist_workflow_failure` a second time.
   - **Resilient `ExecutionControl.observe()` (`execution_control.py:109-129`)**: Increase poll interval from `0.75s` to `2.0s` (or `LISTEN/NOTIFY` optional fast-path) and require **3 consecutive DB failures** (6s) before raising `execution_authorization_unavailable`, preventing brief PG hiccups from aborting healthy long runs.
   - **Periodic lost-read settlement (`research_jobs.py:62-92, 94-129`)**: Add a bounded sweep in global `reconcile()` for recently `failed` (`worker_lease_expired`) sessions with expired `inflight` tool receipts (`expires_at < NOW()`) so orphaned tool reservations are settled automatically and never permanently block resume.

2. **Unified Continuation Controller & Stage-Agnostic Bounded Retry (`WFL-12`)**:
   - Introduce **`app/continuation_controller.py`** (~250 lines) implementing one unified **`ContinuationRequest` → `CheckpointCursor` → `resume_node`** pipeline:
     - Single graph entry node `resume_router` (replacing the 4 dummy nodes `approval_resume`, `analysis_resume`, `report_resume`, `user_resume`).
     - Keep all 11 existing FastAPI routes in `app/api/research.py` as thin backward-compatible facades delegating to `ContinuationController` + add one unified `POST /{session_id}/continue` endpoint for the UI!
     - Extract the ~450 lines of historical forensic recovery predicates (`research.py:2785-3000+` and `research_interruption.py:137-153`) into a cleanly isolated, optional `app/legacy_checkpoint_migrations.py` module — keeping the primary hot path crisp and readable.
     - Replace `ast.literal_eval` 429 scraping (`research_interruption.py:149-152`) with structured `provider_error_details` (`http_status == 429`, `error_type == 'RateLimitError'`) already captured by `model_provider_errors.py`.
   - **Fix `recovery_policy.py`**:
     - Only include `organization_data` in the `structure` repair directive when `bool(state.get('organization_research'))` is True; use a generic structured-analysis schema directive for general research.
     - Fix `research_interruption.py:63, 198` to recognize any compiled sentinel synthesis node (`node.node_type == 'analyst' and node.node_id.startswith('root_synthesis')`).

3. **Accurate Token Admission & Bounded Transport Retries (`WFL-13`)**:
   - In `app/llm_budget.py:37-47`, replace raw `len(utf8_bytes)` with a fast, conservative dual-script token estimator (`ceil(ascii_chars / 3.2 + non_ascii_chars * 1.15) + framing`, or `tiktoken` if installed, capped below raw UTF-8 byte length) — eliminating the 3x–4x false-positive overestimate while remaining safely conservative against CJK underestimation!
   - In `ModelTokenBudget.settle()` (`llm_budget.py:209-213`): only set `stop_reason = 'provider_usage_exceeded_reservation'` when `self.spent > self.limit` (actual root budget exceeded) OR `total > record['reserved_tokens'] * 1.25` (material estimator anomaly) — never poison an entire run over a 5-token provider variance when 90% of budget remains.
   - Add a **bounded transport retry wrapper** (max 2 retries with jittered backoff `1s`, `3s` respecting `Retry-After` ≤ 15s, checking `control.check()` before every attempt) inside `BudgetedClient.create()` for transient HTTP 429 / 502 / 503 / 504 / `APIConnectionError` / `APITimeoutError` — **strictly excluding** `billing_rejected`, `AuthenticationError`, `BadRequestError`, `tls_validation_failed`, and `stream=True` after first chunk. Move the `deepseek-flash` option mapping into `app/model_routing.py` (where provider quirks belong).

4. **Unified Budget Policy & Scale-Aware General Research Forecasting (`WFL-17`)**:
   - In `app/adaptive_budget.py:remaining_work()`, support **general (non-organization) deep research** directly from DAG/plan size, `query_understanding.scale` (cross-module contract with `@intent-scale`), and `output_length`, rather than returning `analysis_units=0` when `organization_research` is absent.
   - Make `research_model_receipts` + `research_tool_receipts` the single canonical accounting ledger; derive `budget_state.used_total_tokens` / `used_cost_usd` / `used_tool_calls` deterministically from receipts + legacy floor, retiring redundant double-increment paths in `_apply_llm_usage_to_state`.

5. **Isolate Legacy Execution Paths & Unblock `prepare_self_rag` (`WFL-15`)**:
   - Move `_PageText` (`openminion_research.py:76-124`) into a shared `app/html_extract.py` utility imported by `organization_corpus.py`, `source_sync.py`, and `openminion_research.py` — decoupling core ADRS completely from the standalone 713-line OpenMinion CLI module.
   - In `app/native_research.py:prepare_self_rag`: batch checkpoint writes (save once every 4 passages or on completion/pause rather than twice per passage) and allow safe idempotent resumption of an interrupted `pending` passage after checking `operation_dispatch_status` instead of dead-ending on `self_rag_response_recovery_required`.

6. **Eliminate Thread-to-Loop Bridge Duplication & Transport Polling (`WFL-20`, `WFL-21`)**:
   - Extract one shared helper `app/async_bridge.py:run_on_loop(loop, coro, timeout=30.0)` with proper future cancellation cleanup, replacing 3 duplicated inline bridges in `compiler.py` and 1 in `execution_control.py`.
   - Remove dead `BackgroundTasks` parameters on endpoints that exclusively use `research_jobs.enqueue` (preserving FastAPI route signatures/OpenAPI behavior).
   - In `app/channels/execution.py`: replace `done.wait(0.02)` 50 Hz loop with `done.wait(0.1)` + event-driven termination when reader thread exits, and add an optional short-lived pinned-IP connection cache per `HttpReader` instance for multi-page reads on the same host (still re-validating `public_url` and closing on `ExecutionControl.stop()`).

---

## 5. Cross-Module Contracts Required for Phase-2 Swarm Coordination

| Peer Agent | Shared Interface / Contract | Exact Fields & Expectations |
| :--- | :--- | :--- |
| **`@intent-scale`** | `ScaleBudgetContract` in `query_understanding.slots.scale` & `planning_policy` | `@intent-scale` emits explicit normalized `scale` tier (`micro` / `small` / `standard` / `deep` / `exhaustive`) with recommended caps (`max_sources`, `max_search_rounds`, `max_read_docs`, `max_replans`, `max_tool_calls`, `max_total_tokens`, `max_wall_clock_seconds`). `workflow-aci` consumes these directly in `recommend_limits()`, `PlanningPolicy`, `adaptive_budget.remaining_work()`, and `dag_executor_node` so "小范围/小规模" enforces bounded plan nodes, tool calls, and replan caps end-to-end. |
| **`@retrieval-synth`** | `ToolResultEnvelope` + `ReplanBrief` + `merge_evidence_by_id` | Search/browser/RAG executors populate `ToolResultEnvelope` (including `empty_reason` and `provenance`). `reflection_node` populates structured `VerificationResult` (`revision_focus`, `hallucinated_claims`, `conflicts`) and sets `needs_revision=False` on parse errors; `replan_node` feeds `ReplanBrief` to `PlannerAgent`. `collected_evidence` reducer deduplicates by `evidence_id`. |
| **`@perf-throughput`** | Checkpointer retirement, lock-free file mirror, worker concurrency, `browser.py` sleep fix | `workflow-aci` removes write-only LangGraph external checkpointer calls & sync `graph.get_state()`, moves `mirror_runtime` disk write outside PG `FOR SHARE`, fixes `browser.py:164,223` 1000s/500s sleep bug, exposes `RESEARCH_MAX_CONCURRENT_WORKERS`, and relaxes `ExecutionControl.observe()` polling (`0.75s -> 2.0s`). `@perf-throughput` owns `sse_manager.py` backpressure/ring-buffer, `llm_client.py` HTTP pooling, and DB indexes/pragmas — zero file-ownership overlap! |
| **`@security-a2ab`** | `ExecutionControlSignal` hierarchy + canonical `build_approval_payload` + Pydantic ACI validation | Preserves all A2AB controls: `ExecutionAuthRevoked` / `ExecutionCanceled` / `ExecutionSuperseded` cannot be swallowed by tool `except RuntimeError`; `approval.py` verifies `source_ids` + actual `max_chars` without deadlocking; `PublicBrowserGateway` pinned-IP SSRF defense & `McpPolicyProxy` fingerprint binding remain strictly intact; `SearchAgent` plain-web path routed through SSRF-safe `HttpReader`. |
| **`@cindy-ui` / `@card-deck-ui`** | `pause_diagnosis` + `continuation` descriptor + `plan_changed` SSE payload | `diagnose_stop()` never crashes (`action_label` covers `'analysis'` & `'budget'`) and exposes `active_elapsed_seconds`, `paused_seconds_total`, and `continuation: {endpoint, action_type, label, resumable}`. `replan_node` emits `replan_diff` (reason + changed steps) on `plan_changed` SSE events for transparent UI display. |

---

## 6. Phase-2 Implementation Plan (Exact File Ownership & Execution Order)

### File Ownership Map (Disjoint from Peer Agents)
- **New small focused modules (minimal structure, high cohesion)**:
  - `app/workflow_errors.py` — `ExecutionControlSignal` hierarchy + unified error classification table.
  - `app/tools/contracts.py` — Canonical ACI `ToolResultEnvelope`, Pydantic v2 input schemas, `build_approval_payload()`.
  - `app/html_extract.py` — Extracted `_PageText` parser (decoupling core from `openminion_research.py`).
  - `app/graph/budget.py`, `app/graph/failure_memory.py`, `app/graph/tool_nodes.py`, `app/graph/synthesis_nodes.py` — Clean split of 4,153-line `compiler.py`.
  - `app/continuation_controller.py` + `app/legacy_checkpoint_migrations.py` — Unified resume cursor + isolated legacy forensic predicates.
- **Modified existing files (owned by `workflow-aci`)**:
  - `app/execution_control.py`, `app/llm_budget.py`, `app/research_limits.py`, `app/adaptive_budget.py`
  - `app/research_worker.py`, `app/research_jobs.py`, `app/research_recovery.py`, `app/recovery_policy.py`, `app/research_interruption.py`, `app/research_diagnostics.py`
  - `app/tool_handoff.py`, `app/planning_control.py`, `app/db/research_pause.py`, `app/db/execution_control.py`
  - `app/graph/state.py`, `app/graph/compiler.py`, `app/graph/nodes.py`, `app/graph/edges.py`, `app/graph/approval.py`, `app/graph/checkpointer.py`, `app/graph/source_policy.py`
  - `app/tools/search_tools.py`, `app/tools/browser_tools.py`, `app/tools/public_browser.py`, `app/tools/retrieval_tools.py`, `app/tools/__init__.py`
  - `app/agents/browser.py`, `app/agents/search.py`, `app/agents/reflection.py`
  - `app/channels/execution.py`, `app/native_research.py`, `app/openminion_research.py` (import `_PageText` from `app/html_extract.py`)
  - Coordinated surgical edits in `app/guardrails/policy.py` (`_validate_schema` array/UUID support, synced with `@security-a2ab`) and `app/api/research.py` (`run_research_workflow` checkpointer/async `aget_state`, unified continuation delegation, synced with `@intent-scale`/`@perf-throughput`).

### Staged Implementation Sequence
1. **Stage A (P0 Stop-the-Bleed — Zero Risk, Immediate Reliability Win)**:
   - Create `app/workflow_errors.py`; update `app/execution_control.py`, `app/llm_budget.py`, `app/tool_handoff.py`, `app/tools/public_browser.py`, `app/agents/{browser,search}.py` so `ExecutionControlSignal` is never swallowed (`WFL-01`).
   - Fix `app/research_diagnostics.py:343` `KeyError('analysis')` (`WFL-02`).
   - Fix `app/agents/browser.py:164,223` `sleep(1000)`/`sleep(500)` → `sleep(1.0)`/`sleep(0.5)` (`WFL-04`).
   - Fix `app/graph/approval.py` + `app/tools/contracts.py` canonical approval payload with `source_ids` & Pydantic validation (`WFL-03`, `WFL-08`).
2. **Stage B (State Machine, Clock & Persistence Integrity)**:
   - Fix `app/graph/state.py` reducers (`merge_evidence_by_id`, `ReplaceableList`, `AgentType.MCP`, `create_initial_state` completeness, `get_executable_order` delegating to `dependency_batches`) (`WFL-05`, `WFL-14`).
   - Fix `app/research_limits.py` active-execution clock vs pause idle time (`WFL-06`).
   - Retire write-only throwaway LangGraph external checkpointer in `run_research_workflow()`, switch to `await graph.aget_state()`, decouple `mirror_runtime` disk I/O from PG `FOR SHARE` lock, fix `checkpointer.py` exception handling & pooling (`WFL-07`).
   - Fix `reflection.py` `_default_result()` and `replan_node` `ReplanBrief` handoff (`WFL-16`).
3. **Stage C (Worker Supervision, ACI Repair & Compiler Modularization)**:
   - Harden `research_jobs.py` (configurable concurrency, dead-child immediate reaping, log retention, periodic lost-read settlement) and `research_worker.py` (heartbeat retry tolerance, accurate job failure status, no double failure writes) (`WFL-10`).
   - Upgrade `llm_budget.py` token bound estimator + non-poisoning reservation tolerance + bounded transport retry (`WFL-13`).
   - Fix `tool_handoff.py` retryable timeout classification, zero-allowance guard, cache-hit zero-call accounting (`WFL-09`).
   - Modularize `app/graph/compiler.py` into `budget.py`, `failure_memory.py`, `tool_nodes.py`, `synthesis_nodes.py`, `edges.py`, slim `compiler.py`, and repair `app/tools/` (`WFL-08`, `WFL-11`, `WFL-14`).
4. **Stage D (Continuation Consolidation & Legacy Isolation)**:
   - Add `app/continuation_controller.py` + `app/legacy_checkpoint_migrations.py` + unified `POST /{session_id}/continue` + single `resume_router` graph node (`WFL-12`).
   - Generalize `adaptive_budget.py` for non-org deep research (`WFL-17`), extract `app/html_extract.py` from `openminion_research.py`, and optimize `native_research.py` checkpoints (`WFL-15`, `WFL-20`, `WFL-21`).

---

## 7. Non-Regression Verification Plan (Zero `pytest` / Zero `vitest`)

Strictly complying with `AGENTS.md` and `docs/DESIGN_PRINCIPLES.md` (**no `pytest`, no `vitest`, no regression test files added or modified**):

1. **Static Compilation & Lint Gate**:
   - Run `python -m py_compile` on every created and modified `.py` file under `app/`.
   - Run `ruff check --select E9,F63,F7,F82` across all modified/created modules to catch syntax, undefined-name (like `surface_view`), and import errors.
2. **Targeted Live Contract Verification Script (Ephemeral one-shot Python CLI command in scratch, NOT committed as a test file)**:
   - **Contract 1 (`WFL-01`)**: Verify `ExecutionCanceled` raised inside a mock tool call propagates straight out of `bound_tool_node`, `PublicBrowserGateway.route`, `BrowserAgent.open_and_browse`, and `search_node` without being caught by `except RuntimeError`.
   - **Contract 2 (`WFL-02`)**: Call `diagnose_stop()` with `reason='analysis_checkpoint_unavailable'` and exhausted attempts (`attempts=2`); verify structured output returns cleanly with `action='analysis'` and valid `action_label` (zero `KeyError`).
   - **Contract 3 (`WFL-03`, `WFL-08`)**: Instantiate a `PlanNode(node_type='rag', source_ids=[uuid])`, build approval payload, call `resume_approved_state()` for both `approved` and `rejected`, and validate `KnowledgeBaseSearchInput` rejects malformed UUIDs / `len(source_ids) > 2` while `get_retrieval_tools()` builds valid LangChain tools with non-empty docstrings.
   - **Contract 4 (`WFL-05`, `WFL-16`)**: Verify `replan_node` resets `node_outcomes` cleanly across plan revisions, passes `verification.revision_focus` & `hallucinated_claims` into `planning_hints`, and `ReflectionAgent._default_result()` sets `needs_revision=False`.
   - **Contract 5 (`WFL-06`, `WFL-13`)**: Verify `dispatch_clock()` excludes a simulated 30-minute paused gap from `active_elapsed_seconds`; verify `request_token_bound()` on 10k-char English and Chinese inputs stays within `[1.0x, 1.5x]` of real token count rather than `3.5x–4x`; verify `ModelTokenBudget.settle()` does not poison the budget on a +5-token overshoot when remaining limit is ample.
   - **Contract 6 (`WFL-07`, `WFL-11`)**: Compile `compile_research_graph()` cleanly and verify all node/edge mappings, `DAGDefinition.get_executable_order()` cycle rejection, and zero unpooled DB connections opened during graph compilation.
3. **Real-Environment Verification Boundary Disclosure**:
   - Any checks run with in-memory/stubbed LLM, HTTP, or PostgreSQL adapters will be explicitly labeled as contract-level verification (not end-to-end live Postgres/Chromium/paid-provider proof), consistent with `docs/research-runtime-boundaries.md`.
