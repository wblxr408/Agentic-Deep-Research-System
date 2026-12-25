# 07 — Playing-Card Model Config Deck & Interactive Research Controls Spec

> **Specialist**: `card-deck-ui` · **Phase**: 1 (Audit & Design Specification — Zero Production Edits)
> **Governing Principles**: [ADRS 核心思想](../DESIGN_PRINCIPLES.md) · [AGENTS.md](../../AGENTS.md) · Asset Fidelity Gate
> **Hard Rule Compliance**: No regression tests (`pytest`/`vitest`) added, modified, or executed. 100% of existing `/api/v1/config/llm*`, `/api/v1/research/*` contracts, server-side key encryption/masking, multi-stage routing, and `zh`/`en` i18n preserved.

---

## Executive Summary

Auditing ADRS's model configuration and research scoping/planning UI (`LLMConfigPanel.tsx`, `ResearchConfigurationEditor.tsx`, `QueryUnderstandingPanel.tsx`, `ResearchScale.tsx`, `ResearchPlanSummary.tsx`, `ResearchFlow.tsx`, `ResearchBudgetPicker.tsx`, and `app/api/config.py` + `app/model_routing.py`) surfaced **15 concrete defects (`CRD-01`..`CRD-15`)**: **4 P0**, **8 P1**, and **3 P2**.

The sharpest user-facing pain points fall into two complementary areas:
1. **Model Configuration Feels Like a 9-Section Tax Form**: Users confront 7 vertically stacked cards, 3 collapsed `<details>` panels, an empty dropdown crash trap for `anthropic`/`ollama`, missing first-class presets for Gemini/OpenRouter/Custom OpenAI-compatible gateways, and a raw 10-line JSON `<textarea>` for 5-stage routing backed by strict Pydantic `extra='forbid'` validation (`app/model_routing.py`).
2. **Research Scope & Scale ("小范围/小规模" vs Standard vs Deep Panoramic) Are Fragmented and Opaque**: Qualitative research-scope phrases (`小范围`/`先摸底`/`只看几篇`) are either ignored or misclassified as enterprise-size thresholds (`needs_definition`), while paper/source caps (`global_top_k`), replanning rounds (`autonomy`/`maxReplans`), depth (`brief`/`standard`/`deep`), and budget ceilings (`轻量快速`/`标准深度`/`全面长文`) live in 3 disconnected drawers with zero unified visual feedback.

This specification designs:
- **The Playing-Card Draw Model Config Deck ("像打牌一样抽卡出来填写")**: A zero-dependency, 60fps CSS 3D + spring-physics editorial playing-card hand aligned with Cindy.app's calm tactile motion and Web Audio Foley soundscape. Users fan across 9 collectible provider cards, hover-lift with Balatro/Slay-the-Spire neighbor parting, click or drag a card onto the Tabletop Mat, 3D-flip it open to fill credentials & test connectivity with live glow feedback, and snap cards into **Master**, **5 Backend Stage Routing Slots** (`planner`, `analyst`, `reflection`, `report`, `render`), and the **Fallback Shield Slot** — or click **"一键发牌 · 推荐组合" (Deal Recommended Hand)**.
- **Unified Research Scope & Scale Controls + Plan/Flow Clarity**: A 1-click 3-tier Scope Ribbon (`小范围/快速摸底` · `标准研究` · `深度全景`), 5-state interactive `ResearchScale` cards with quick resolution chips, a scannable 3-band `UnderstandingSummary`, and cleaner `ResearchPlanSummary` + `ResearchFlow` (Overview/Layered toggle, edge-collision fix, stage-model telemetry).

---

## 1. Defect Inventory (`CRD-01` .. `CRD-15`)

| ID | Severity | Location (`file:line`) | Concrete UX / Contract Defect | Root Cause | User / System Impact |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **CRD-01** | **P0** | `frontend/src/components/LLMConfigPanel.tsx:477-490`<br>`app/model_routing.py:13,30-58,99-114,197-209` | Multi-stage model routing is exposed solely as a raw 10-row JSON `<textarea>` (`routingText`) with no schema guidance, validator feedback, or visual stage slots. | Backend `RoutingPolicy` + `RouteCandidate` enforce `ConfigDict(extra='forbid')`, strict stage capabilities (`report` needs `json`+`stream`, min context 70k, tier ≥ 3 on deep/complex), and same-provider matching (`item.provider == config['provider']`), yet frontend dumps raw JSON. | Non-expert users cannot use multi-role routing at all; power users trigger cryptic 422 Pydantic errors or runtime `no_eligible_model_route` failures on a single missing field. |
| **CRD-02** | **P0** | `frontend/src/components/LLMConfigPanel.tsx:332-563`<br>`frontend/src/accounts.css:261-319` | Monolithic 9-section vertical form wall; clicking a provider resets `model`/`apiBase`/`testResult` instead of hydrating that provider's saved profile from `/api/v1/config/llm/profiles`. | `onClick` at `LLMConfigPanel.tsx:393-399` unconditionally resets `setModel(p.models[0]?.id \|\| '')` and `setApiBase(p.api_base_default)` without checking `savedProfiles.data?.profiles`. | Severe scroll/cognitive fatigue; users accidentally clobber their saved proxy URL or custom model ID simply by browsing providers. |
| **CRD-03** | **P0** | `app/api/config.py:748-762`<br>`frontend/src/components/LLMConfigPanel.tsx:395,416-426` | `ollama` and `anthropic` return `models: []`, rendering an empty `<select>` and submitting `model: ""` unless the user notices the "optional" custom input; Gemini, OpenRouter, and Custom OpenAI-Compatible lack first-class presets. | Backend `/llm/providers` leaves `models: []` for `ollama`/`anthropic` and `ProviderName` (`app/config.py:16`) lists 6 IDs (`qwen`, `deepseek`, `openai`, `ollama`, `anthropic`, `agnes`). | Immediate 422 `min_length=1` save failure for Anthropic/Ollama users; Gemini/OpenRouter/vLLM users must guess to pick `OpenAI` and hunt for hidden `API Base URL`. |
| **CRD-04** | **P0** | `frontend/src/components/ResearchScale.tsx:3-41`<br>`frontend/src/components/ResearchComposer.tsx:249-264,327-350`<br>`app/query_scale.py:64,286-293` | Qualitative research-scope intent (`小范围`/`小规模`/`先摸底`/`初步调研`/`只看几篇` vs `标准` vs `深度全景`) is invisible before preview, misclassified as entity-size ambiguity (`needs_definition`), and offers zero 1-click scope/cap controls. | `app/query_scale.py:64` treats `小规模`/`大规模` purely as subject-entity thresholds; `小范围` is unparsed; `global_top_k`, `autonomy`, `depth`, and `budgetLimits` live in 3 separate UI locations. | Users asking for a "小范围调研" either see an unhelpful "员工人数/营收范围？" prompt or accidentally run an unbounded full-depth search. |
| **CRD-05** | **P1** | `frontend/src/components/LLMConfigPanel.tsx:427-475`<br>`app/api/config.py:570-637` | `API Base URL` is hidden inside collapsed `<details>高级设置</details>` despite being primary for Ollama/proxies; `testResult` vanishes on provider switch and ignores structured error `category` recovery hints. | Progressive disclosure hides a required endpoint field for local/proxy providers, and `setTestResult(null)` wipes per-card connectivity status on switch. | Proxy/Ollama/OpenRouter users fail connection tests before discovering `API Base URL`; users cannot see which providers in their deck are verified live. |
| **CRD-06** | **P1** | `frontend/src/components/LLMConfigPanel.tsx:506-546`<br>`app/api/config.py:329-338,751,759` | Fallback model selector has NO custom model ID input (completely broken for `anthropic`/`ollama`), and ignores owner-scoped key reuse from saved profiles when displaying key-present placeholder hints. | `LLMConfigPanel.tsx:531-533` only renders `fallbackProviderInfo?.models` (empty for Anthropic/Ollama) and line 538 only inspects `config?.has_fallback_api_key` rather than matching `savedProfiles`. | Impossible to configure Anthropic or Ollama as fallback; users re-enter API keys that backend `_resolve_owner_fallback_key` already reuses automatically. |
| **CRD-07** | **P1** | `frontend/src/components/ResearchScale.tsx:3-41`<br>`frontend/src/adaptive-research.css:118-145`<br>`app/query_scale.py:299-300` | `ScaleSummary` omits `omitted_count`, `research_metrics`, and `unresolved` from backend contract, styles only `conflict` out of 5 states, lacks `useLocale()`, and forces raw free-text editing in `.scale-editor`. | Type definition stops at `{status, quantities, message}`; CSS only differentiates `[data-state=conflict]`; no quick resolution chips for `needs_definition` / `conflict` / `open`. | Users cannot distinguish an unresolved clarification from a confirmed threshold and must guess magic syntax (`改为...`, `不设门槛`) in a textarea. |
| **CRD-08** | **P1** | `frontend/src/components/ResearchBudgetPicker.tsx:82-123`<br>`frontend/src/components/researchBudget.css:1-18` | Budget presets (`轻量快速`/`标准深度`/`全面长文`) are hidden behind `"调整额度"`, disconnected from depth/source caps, and `"全面长文"` stays silently `disabled` until a ≥5-char query completes async recommendation fetch. | `longForm = currentAdvice?.long_form` has no static fallback; `choose()` updates only `budgetLimits` without coordinating `depth`, `outputLength`, `autonomy`, or `candidateFusion`. | Users clicking `轻量快速` still trigger standard/deep plans; users cannot select `全面长文` before typing a long prompt. |
| **CRD-09** | **P1** | `frontend/src/components/QueryUnderstandingPanel.tsx:154-212,222-398`<br>`frontend/src/configuration.css:22-38` | `UnderstandingSummary` renders a flat monochrome `<dl>` + bullet wall with non-interactive slots and a dead-end `execution_readiness` line; a 176-line legacy `QueryUnderstandingPanel` form with raw JSON inputs diverges from `ResearchOptionsEditor`. | Flat definition list gives equal visual weight to metadata, conflicts, and search queries; `execution_readiness` lacks a button to open Model Settings. | Users struggle to scan what ADRS understood at a glance or adjust a single misread slot without reopening a multi-accordion modal. |
| **CRD-10** | **P1** | `frontend/src/components/ResearchConfigurationEditor.tsx:15-17,22-60`<br>`frontend/src/research-choices.css:66-74` | Re-run panel hides inside `<details>`, silently disables `"创建新研究"` until re-preview without a 2-step cue, and gives no shortcut to Model Deck when `research_method_configuration_required` blocks launch. | `ResearchComposer.tsx:230` disables submit when `!previewCurrent \|\| !ready` without explaining the two-step gate; error handler emits plain text only. | Follow-up users see a greyed-out primary button and wonder why they cannot restart; method-route errors leave users stranded without navigation. |
| **CRD-11** | **P1** | `frontend/src/components/ResearchPlanSummary.tsx:33-119` | Raw snake_case `plan.reason` leaks untranslated (line 51), `plan_version` hash pollutes summary line with `break-all`, `depends_on` prints raw `node_id`s instead of step labels, and hardcoded light Tailwind (`bg-amber-50`, `xmgray-*`) clashes with dark theme. | Line 51 skips `reasons[plan.reason]` lookup (unlike lines 115–116); step list never maps `depends_on` IDs to `plan.steps` titles; component bypasses CSS semantic variables. | Plan transparency — core ADRS principle #2 — degrades into developer log jargon and low-contrast light boxes in `ink-teal` dark mode. |
| **CRD-12** | **P1** | `frontend/src/components/ResearchFlow.tsx:175-328`<br>`frontend/src/components/researchFlowLoops.ts:86-110`<br>`frontend/src/research-flow.css:1-163` | Hardcoded `width = Math.max(2050, ...)` shrinks canvas to ~55% unreadable zoom on 1280px laptops; 4 Host control edges (`200+index*4`) collide with headers; `loops[3]` is fragile index access; `$model` hides actual per-stage routed models. | Fixed absolute coordinates assume ultra-wide monitors; no Overview/Compact density toggle; `$model` ignores per-agent `budget.model_requests` routing breakdown. | Workflow diagram is visually noisy and cramped on typical screens, obscuring which model served each research role. |
| **CRD-13** | **P2** | `frontend/src/main.tsx:5-10`<br>`frontend/src/editorial-motion.css:7-81` vs `workspace.css:3-217` | CSS token collision: `editorial-motion.css` loads after `workspace.css` and overrides radii (`2–8px`) and brutalist hard shadows while `configuration.css`/`research-choices.css`/`research-flow.css` hardcode `14–24px` radii. | Two competing aesthetic layers (brutalist OSGJ vs editorial paper) override the same root tokens without scoping. | Inconsistent visual craft across config panels and composer; must align on unified `cindy-motion.css` tokens in Phase 2. |
| **CRD-14** | **P2** | `frontend/src/locales/modelProfiles.ts:1-9`<br>`LLMConfigPanel.tsx:370,498-499`<br>`ResearchPlanSummary.tsx:51`<br>`ResearchFlow.tsx:198` | i18n gaps: saved profile rows hardcode `agnes` special-case while leaving other provider IDs lowercase; `"Jev API Key"` lacks `t()`; fragmented `t("第"){rev}{t("版：")}` breaks English grammar; `plan.strategy` in `$configuration` is untranslated. | Inline string concatenation and missing locale entries across config/plan/flow modules. | Mixed Chinese/English fragments and raw lowercase slugs in English locale mode. |
| **CRD-15** | **P2** | `LLMConfigPanel.tsx`, `ResearchComposer.tsx`, `ResearchBudgetPicker.tsx`<br>`frontend/src/workspace.css:1620-1627` | Zero tactile Web Audio feedback hooks and blunt `* { animation: none !important; transition: none !important; }` reduced-motion rule without dedicated 2D fallback layout for interactive 3D card states. | No shared `soundscape.ts` integration yet; reduced-motion relies on global override rather than layout-aware fallback. | Interactions feel flat/silent when audio is enabled, and naive CSS 3D flips risk jarring snap states under `prefers-reduced-motion: reduce`. |

---

## 2. Exact API & Data Contract Baseline (Asset Fidelity Gate)

All Phase-2 work **MUST preserve 100% backward compatibility** with these verified backend contracts.

### 2.1 Model Configuration Endpoints (`app/api/config.py`)

| Endpoint | Method | Request / Response Schema (Verified) | Critical Invariants to Preserve |
| :--- | :---: | :--- | :--- |
| `/api/v1/config/llm` | `GET` | `LLMConfigResponse`: `{ provider, model, api_key_masked, api_base, temperature, max_tokens, fallback_provider, fallback_model, has_fallback_api_key, updated_at, routing, decision }` | `api_key_masked` shows at most `first8...last4`; plaintext secrets are NEVER returned. Non-admin unconfigured users default to `qwen / qwen-plus` with `api_key_masked: ""`. |
| `/api/v1/config/llm` | `POST` | `LLMConfigRequest`: `{ provider: ProviderName, model: str(1..100), api_key: str="", api_base: str\|null, temperature: 0..2, max_tokens: 256..32768, fallback_provider: ProviderName\|null, fallback_model: str\|null, fallback_api_key: str\|null, routing: RoutingPolicy, decision: JevDecisionConfig\|null }` | Empty `api_key` reuses owner's saved key for the same provider (`_resolve_owner_saved_key`, A2AB-03); `ollama` needs no key; `fallback_api_key` falls back to saved key for `fallback_provider`; `decision` preserves saved Jev key when blank; DB encrypts via `encrypt_secret`. |
| `/api/v1/config/llm` | `DELETE` | `{ message }` | Deletes personal `llm:{owner_id}` config and clears runtime scoped config. |
| `/api/v1/config/llm/status` | `GET` | `LLMConfigStatus`: `{ is_configured, provider, model, has_api_key, last_updated }` | `is_configured = has_config && (has_key \|\| provider == 'ollama')`. |
| `/api/v1/config/llm/providers` | `GET` | `{ providers: Provider[], default: { provider, model } }` | Authoritative backend list (`agnes`, `qwen`, `deepseek`, `openai`, `ollama`, `anthropic`). UI enriches empty `models` (`ollama`, `anthropic`) and adds OpenAI-compatible preset cards (`gemini`, `openrouter`, `custom_openai`) without breaking this response. |
| `/api/v1/config/llm/profiles` | `GET` | `{ profiles: [{ provider, model, api_base, has_api_key, updated_at }] }` | Keyed per owner & provider (`mp:{owner_id}:{provider}`). |
| `/api/v1/config/llm/profiles/{provider}` | `POST` | Same body as `LLMConfigRequest` (`config.provider === provider`) | Persists full config under `mp:{owner_id}:{provider}` without switching active primary. |
| `/api/v1/config/llm/profiles/{provider}/activate` | `POST` | No body -> `LLMConfigResponse` | Decrypts saved profile and activates it via `update_llm_config`. |
| `/api/v1/config/llm/test` | `POST` | Req: `{ provider, model, api_key, api_base }`<br>Res: `{ ok, latency_ms, status_code, category, message }` | SSRF-guarded (`_validate_llm_test_url`, A2AB-07); probes `/models` then 1-token chat fallback. Categories: `ok`, `api_key_required`, `timeout`, `network_error`, `redirect_blocked`, `auth_failed`, `rate_limited`, `bad_request`, `upstream_error`. |

### 2.2 Multi-Stage Model Routing Contract (`app/model_routing.py`)

- **Allowed `stages`** (`line 13`): `('planner', 'analyst', 'reflection', 'report', 'render')`.
- **Strict validation** (`ConfigDict(extra='forbid')`):
  - `RoutingPolicy`: `{ enabled: bool, candidates: RouteCandidate[0..32], allow_private_fallback: bool, endpoint_data_classes: set, fallback_data_classes: set, max_capability_upgrades: 0..2 }`. If `enabled: true`, `candidates` MUST be non-empty and `route_id`s MUST be distinct.
  - `RouteCandidate`: `{ route_id, provider, model, stages(1..5), capabilities: set('json'|'stream'|'text'), quality_tier: 1..5, data_classes: set('public'|'private'|'confidential'|'regulated'), context_tokens: 2048..2000000, input_usd_per_million?, output_usd_per_million?, cache_read_usd_per_million?, cache_write_usd_per_million?, cache_write_usd_per_million_by_ttl?, price_source?, prompt_cache?, native_protocol? }`.
- **Runtime admission floors (`app/model_routing.py:197-217`)**:
  - `provider` MUST match active primary `config['provider']` (`different_configured_provider` otherwise).
  - Required capabilities: `{'json'}` for all stages, plus `'stream'` for `'report'`.
  - Min `context_tokens`: `planner: 56000`, `analyst: 46000`, `reflection: 24000`, `report: 70000`, `render: 24000`.
  - Quality tier floor: `3` for `analyst`/`reflection`/`report` when `deep || complexity == 'complex'`; `1` for `render` or simple `planner`; `2` otherwise.
  - **Design consequence**: Visual stage slot assignment MUST compile candidates that satisfy these exact floors automatically (e.g., `capabilities: ['json', 'stream', 'text']`, `context_tokens >= 128000`, `quality_tier >= 3` for analyst/reflection/report and `>= 2` for planner/render, `data_classes: ['public', 'private']`) and preserve any extra power-user fields (`prompt_cache`, `native_protocol`, pricing) untouched!

### 2.3 Scale, Preview & Budget Contracts (`app/query_scale.py`, `app/query_understanding.py`, `ResearchBudgetPicker.tsx`)

- `slots.scale` (`app/query_scale.py:299-300`): `{ status: 'specified'|'needs_definition'|'research'|'open'|'conflict', quantities: [...], message: string, omitted_count?: number, research_metrics?: string[], unresolved?: Array<{ raw, candidate_metrics: string[] }> }`.
- `POST /api/v1/research/understanding`: accepts `setupRequest(value)` (`query`, `budget_limits`, `output_length`, `planning_policy`, `query_options`, `delivery`, `organization_research`, `channels`, `enabled_skill_ids`, `disabled_skill_ids`) and returns `UnderstandingSnapshot` (bounded, model-free, ≤15s server / 20s client timeout).
- `POST /api/v1/research/budget/recommendation`: accepts same body minus `budget_limits`, returns `Advice` (`complexity`, `headroom_percent`, `estimated`, `recommended`, `defaults`, `long_form`, `basis`).

---

## 3. HCI Top-Tier Literature & OSS Interaction Reference Survey

To ground the Playing-Card Deck and Interactive Research Controls in peer-reviewed HCI principles (rather than decorative gamification) while honoring ADRS's minimal-structure philosophy:

| Source / System | Venue / Domain | Core Interaction Mechanism | Direct Translation into ADRS Phase-2 Design |
| :--- | :--- | :--- | :--- |
| **Shneiderman (1983)** — *Direct Manipulation: A Step Beyond Programming Languages* | IEEE Computer (Foundational HCI) | Continuous visual representation of domain objects, physical actions instead of complex syntax, rapid incremental reversible operations. | Replace raw `RoutingPolicy` JSON syntax (`CRD-01`) with physical provider/model cards drawn, flipped, tested, and snapped onto visible stage slots; discarding a card is instantly reversible. |
| **Ishii & Ullmer (1997)** — *Tangible Bits: Towards Seamless Interfaces between People, Bits and Atoms* | ACM **CHI 1997** | Coupling digital state with tactile physical affordances and ambient sensory cues (visual + auditory) to reduce cognitive translation cost. | Card materiality (warm cardstock surface, directional specular sheen, crisp hairline edge) paired with Web Audio Foley (`card.hover` riffle, `card.flip` flick, `card.snap` lock) gives every configuration state physical permanence. |
| **Beaudouin-Lafon (2000)** — *Instrumental Interaction: An Interaction Model for Designing Post-WIMP User Interfaces* | ACM **CHI 2000** | *Reification* (turning abstract policies/commands into first-class manipulable objects), *polymorphism*, and *reuse* across targets. | Reifies each LLM provider profile and model variant as a reusable card object that can act polymorphically as Master, Stage Route, or Fallback Shield depending on which tabletop slot receives it. |
| **Agarawala & Balakrishnan (2006)** — *Keepin' It Real: Pushing the Desktop Metaphor with Physics, Piles and the Pen* (**BumpTop**) | ACM **CHI 2006** | Light, predictable physics (mass, friction, fanning/piling, velocity tilt) leverages human spatial memory without forcing strict form hierarchies. | Cards in the dealer hand respond with critically-damped spring interpolation, neighbor repulsion wave on hover/focus, and velocity-proportional drag tilt (`clamp(vx * 0.45, -14°, 14°)`), while sleeping at 0% CPU once settled. |
| **Suh et al. (2023)** — *Sensecape: Enabling Multilevel Exploration and Sensemaking with LLMs* | ACM **UIST 2023** | Multi-level abstraction switching (summary overview ↔ detailed canvas) prevents information overload during complex research workflows. | Drives both the **Playing-Card Front (at-a-glance status/latency/key-mask) ↔ Back (full credential & parameter form)** flip AND `ResearchFlow`'s new **Overview / Compact ↔ Layered Detail** toggle (`CRD-12`). |
| **Suh et al. (2024)** — *Luminate: Structured Generation and Exploration of Design Space with LLMs* | ACM **CHI 2024** | Making task dimensions explicit as structured manipulable cards prevents premature convergence and clarifies scope boundaries. | Drives the **3-Tier Research Scope Ribbon** (`小范围/摸底` · `标准研究` · `深度全景`) and structured `UnderstandingSummary` intent tokens where every inferred dimension is visible and 1-click editable. |
| **Xie et al. (2024)** — *WaitGPT: Monitoring and Steering Conversational LLM Agent with On-the-Fly Visualization* | ACM **UIST 2024** | Translating opaque agent configuration/code into interactive visual widgets lets users detect misconfiguration early and steer cleanly. | Applied to `UnderstandingSummary` + `ResearchScale` clarification chips + live `RoutingPolicy` preview badge (`5/5 阶段已就绪 · 满足上下文与流式约束`). |
| **Feng et al. (2025)** — *Cocoa: Co-Planning and Co-Execution with AI Agents* | ACM **CHI 2025** / arXiv | Shared human-agent plan artifact with explicit scope calibration, partial overrides, and transparent handoff before execution begins. | Applied to `ResearchConfigurationEditor`'s 2-step preview-to-launch bar and `ResearchPlanSummary`'s readable dependency/reason presentation (`CRD-10`, `CRD-11`). |
| **Cindy.app** (OSS AI Agent Workspace) | Production OSS | Warm-minimal tactile control surfaces, calm human-in-the-loop gate chimes, fluid context handoff morphs, zero visual fatigue. | Aligns card palette, hairline typography, muted specular highlights, and non-intrusive Web Audio recipes directly with `cindy-ui`'s `soundscape.ts` & `cindy-motion.css`. |
| **Balatro / Slay the Spire** (Card-Hand Ergonomics) | Interaction Craft Reference | Symmetrical fan arc (`u ∈ [-1, 1]`), upright straighten-on-hover (`θ → 0°`), decaying inverse-distance neighbor parting (`1 / |d|^0.85`), magnetic drop-zone highlight, staggered deal cadence (50ms). | Directly informs `cardDeckPhysics.ts`, calibrated to **editorial restraint** (compact ±18–22° max fan, clean typography, instant 2D grid under `prefers-reduced-motion`). |

> **ADRS Minimal-Structure Justification (`DESIGN_PRINCIPLES.md` §1)**: `frontend/package.json` intentionally has **no** `framer-motion` or `react-spring` dependency. Rather than adding ~50KB+ gzipped runtime bloat, we implement a self-contained ~140-line TypeScript spring & arc module (`cardDeckPhysics.ts`) using pure `requestAnimationFrame` + CSS 3D `transform` (compositor-only, zero layout thrash, auto-sleeping when idle).

---

## 4. Signature Feature Architecture: Playing-Card Draw Model Config Deck

### 4.1 Spatial Tabletop Layout ("像打牌一样抽卡出来填写")

```
┌──────────────────────────────────────────────────────────────────────────────┐
│  MY MODEL DECK · 我的模型牌组        [✦ 一键发牌 · 推荐组合]  [重置]  [静音]  │
├──────────────────────────────────────────────────────────────────────────────┤
│  ┌──────────────────────────── TABLETOP MAT ──────────────────────────────┐  │
│  │  [1] ACTIVE ROLE SLOTS (Magnetic Drop Targets)                         │  │
│  │  ┌──────────────────┐   ┌──────────────────────┐   ┌────────────────┐  │  │
│  │  │ ★ MASTER 主模型  │   │ 🛡 FALLBACK 故障备用 │   │ ⚖ JEV 语义比较 │  │  │
│  │  │ Qwen · qwen-plus │   │ DeepSeek · chat      │   │ (可选 · 已关闭) │  │  │
│  │  │ ● 142ms · sk-9a… │   │ ● 已存密钥           │   │ [翻开配置]     │  │  │
│  │  └──────────────────┘   └──────────────────────┘   └────────────────┘  │  │
│  │                                                                        │  │
│  │  [2] RESEARCH STAGE SLOTS (Same-Provider Routing · 5 Backend Stages)   │  │
│  │  ┌─────────┐ ┌─────────┐ ┌───────────┐ ┌─────────┐ ┌─────────┐         │  │
│  │  │ Planner │ │ Analyst │ │ Reflection│ │ Report  │ │ Render  │ [Embed] │  │
│  │  │ 规划    │ │ 深读分析│ │ 来源核对  │ │ 撰写综合│ │ 图表交付│ (只读)  │  │
│  │  │ turbo   │ │ max     │ │ plus      │ │ max     │ │ turbo   │ bge-zh  │  │
│  │  └─────────┘ └─────────┘ └───────────┘ └─────────┘ └─────────┘         │  │
│  │                                                                        │  │
│  │  [3] DRAWN CARD INSPECTION & 3D FLIP CONFIGURATION STAGE               │  │
│  │      ┌──────────────────────────────────────────────────────────┐      │  │
│  │      │  [3D Card — Flipped to Config Face (rotateY 180°)]       │      │  │
│  │      │  ♦ 通义千问 (Qwen)   [模型芯片: plus | turbo | max | long]│      │  │
│  │      │  Model ID [ qwen-plus          ]  Base URL [ https://… ] │      │  │
│  │      │  API Key  [ •••••••• (沿用已存) ] [👁]  Temp [0.7] Max[8K]│      │  │
│  │      │  [⚡ 测试连接 · ✓ 142ms]  [放入手牌]  [设为备用]  [★ 设为主模型]│      │  │
│  │      └──────────────────────────────────────────────────────────┘      │  │
│  └────────────────────────────────────────────────────────────────────────┘  │
│                                                                              │
│                      DEALER HAND · 模型牌堆 (9张扇形手牌)                     │
│             ╭───╮  ╭───╮  ╭───╮  ╭───────╮  ╭───╮  ╭───╮  ╭───╮              │
│            ╱  ♦  ╲╱  ♠  ╲╱  ♣  ╲ │ ♥ CLD │ ╱  ♦  ╲╱  ♠  ╲╱  ♣  ╲  ...       │
│           │ Qwen ││ DSk ││ OAI │ │Anthro ││Gemin││OpRtr││Ollam│             │
│           │  ●   ││  ●  ││  ○  │ │ (↑↑)  ││  ○  ││  ○  ││ LOC │             │
│           ╰──────┴──────┴──────┴─┴───────┴─┴─────┴──────┴──────╯             │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 4.2 Component Tree

```
LLMConfigPanel.tsx                       (Owns React Query hooks & /api/v1/config/llm* mutations)
├── ModelDeckHeader                      (Status LED pill, "Deal Recommended Hand" menu, Reset button)
├── RoleSlotMat.tsx                      (Tabletop mat: drop targets + stage routing compiler)
│   ├── MasterSlot                       (Primary provider/model/masked key/latency badge)
│   ├── FallbackShieldSlot               (Cross-provider failover slot; supports custom model ID!)
│   ├── StageRoutingRail                 (5 stage cards: planner / analyst / reflection / report / render)
│   │   ├── StageModelChipSelector       (Click/drop model variant from active provider onto any stage)
│   │   └── ReadOnlyEmbeddingSlot        (Honest server-managed RAG Embedding/Reranker badge)
│   ├── JevAuxiliaryCard                 (Flippable optional Jev semantic comparison card)
│   └── AdvancedRoutingJsonDrawer        (Power-user 2-way synced JSON drawer for prompt_cache/native_protocol/pricing)
├── DrawnCardStage                       (Active drawn card centered on the mat; 3D flip front ↔ config back)
│   └── ModelPlayingCard.tsx (mode="mat")
│       ├── CardFrontFace                (Suit, emblem, provider title, active model, key mask, latency glow, quick actions)
│       └── CardConfigBackFace           (Model chips + custom ID, API Key + reveal, Base URL, Temp/MaxTokens sliders, Test Connection, Save/Snap/Discard)
└── FannedCardHand                       (Interactive 9-card fanned arc on desktop; scroll-snap carousel on ≤720px)
    └── ModelPlayingCard.tsx (mode="hand") × 9
```

### 4.3 Nine-Card Provider Deck Catalog & Wire Contract Mapping (`cardDeckCatalog.ts`)

Every backend provider in `app/api/config.py` is preserved (100% Asset Fidelity), `anthropic` & `ollama` receive curated starter model chips (fixing `CRD-03`), and `gemini`, `openrouter`, and `custom_openai` appear as first-class cards mapped cleanly onto `wireProvider: 'openai'` + preset `api_base`:

| Card ID | Display Name (`zh` / `en`) | Suit / Accent Token | `wireProvider` | Default `api_base` | Curated Model Chips (Fallback when backend `models: []`) | Auth Requirement |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `qwen` | 通义千问 / Qwen | `♦` Amber-Jade | `qwen` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | Backend list (`qwen-plus`, `qwen-turbo`, `qwen-max`, `qwen-long`) | Key required |
| `deepseek` | DeepSeek | `♠` Cobalt | `deepseek` | `https://api.deepseek.com/v1` | Backend list (`deepseek-flash`, `deepseek-v4-pro`, `deepseek-chat`, `deepseek-coder`, `deepseek-reasoner`) | Key required |
| `openai` | OpenAI | `♣` Emerald | `openai` | `https://api.openai.com/v1` | Backend list + `gpt-4.1`, `gpt-4.1-mini` suggestion chips | Key required |
| `anthropic` | Anthropic Claude | `♥` Terracotta | `anthropic` | `https://api.anthropic.com` | `claude-sonnet-4-5`, `claude-opus-4-1`, `claude-haiku-4-5`, `claude-3-7-sonnet-latest` | Key required |
| `gemini` | Google Gemini | `♦` Sapphire | `openai` *(OpenAI-compat)* | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-pro`, `gemini-2.5-flash`, `gemini-2.5-flash-lite` | Key required |
| `openrouter` | OpenRouter | `♠` Violet | `openai` *(OpenAI-compat)* | `https://openrouter.ai/api/v1` | `anthropic/claude-sonnet-4.5`, `google/gemini-2.5-pro`, `openai/gpt-4.1`, `deepseek/deepseek-r1` | Key required |
| `ollama` | Ollama / 本机模型 | `♣` Sage | `ollama` | `http://localhost:11434/v1` | `qwen2.5:14b`, `llama3.3:70b`, `deepseek-r1:14b`, `gemma3:12b` | No key needed |
| `agnes` | Agnes | `♥` Rose | `agnes` | `https://api.agnes-ai.cn/v1` | Backend list (`agnes-3.0-flash`, `agnes-2.5-flash`, `agnes-2.5-pro`) | Key required |
| `custom_openai` | 自定义网关 / Custom OAI | `★` Slate-Gold | `openai` *(OpenAI-compat)* | `""` (user-filled HTTPS) | Custom model ID input focused automatically | Key required |

**Contract & Profile Hydrating Rules**:
1. **Hydrating Active Card from `GET /api/v1/config/llm`**:
   - If `config.provider === 'openai'`: inspect `config.api_base` hostname → `generativelanguage.googleapis.com` resolves to `gemini`; `openrouter.ai` resolves to `openrouter`; any other non-empty custom host (not `api.openai.com`) resolves to `custom_openai`; else `openai`.
   - For all other providers (`qwen`, `deepseek`, `anthropic`, `ollama`, `agnes`), `cardId = config.provider`.
2. **Hydrating Saved Profile on Card Draw (`CRD-02` fix)**:
   - Drawing a card looks up `savedProfiles.find(p => p.provider === card.wireProvider)` (and for `openai`-backed presets, only hydrates if the saved `api_base` matches that preset's host, otherwise loads preset defaults!).
   - **Shared `openai` Profile Slot Disclosure**: Because `app/api/config.py:461` keys profiles by `mp:{owner_id}:{provider}`, `openai`, `gemini`, `openrouter`, and `custom_openai` share the single `mp:{owner_id}:openai` saved-profile slot until an optional additive backend update adds `gemini`/`openrouter` to `ProviderName` & `DEFAULT_BASE_URLS`. When a user saves a profile for a second `openai`-compat preset, the UI shows a non-blocking transparent hint (`"OpenAI 兼容预设共用 OpenAI 可选配置槽位"`).
3. **100% Secret & Masking Fidelity**:
   - Plaintext API keys live ONLY in transient React component state during editing, cleared immediately on successful `POST` (`setApiKey('')`, `setFallbackApiKey('')`, `setJevKey('')`), NEVER written to `localStorage`, `sessionStorage`, `dataset`, or DOM `aria-label`.
   - Cards display `config.api_key_masked` (for active provider) or a `"已存密钥 · Key Saved"` shield badge (for `savedProfiles` where `has_api_key === true`).

### 4.4 Bidirectional Stage Routing Compiler & "Deal Recommended Hand"

To eliminate `CRD-01` while remaining 100% faithful to `app/model_routing.py`:
- **Visual Stage Map**: Each of the 5 real backend stages displays its role, minimum requirements, and currently bound model:
  - `planner` (**研究规划 · Planner**) — needs `json`, ≥56k ctx
  - `analyst` (**深读分析 · Analyst**) — needs `json`, ≥46k ctx, tier ≥3 on deep
  - `reflection` (**来源核对 · Verifier/Judge**) — needs `json`, ≥24k ctx, tier ≥3 on deep
  - `report` (**撰写综合 · Writer/Synthesizer**) — needs `json`+`stream`, ≥70k ctx, tier ≥3 on deep
  - `render` (**图表交付 · Renderer**) — needs `json`, ≥24k ctx, tier ≥1
- **Compile Visual Assignments → Valid `RoutingPolicy`**:
  - When all 5 stages use `"跟随主模型"` (default) and no advanced fields exist → emits `{}` (routing disabled, identical to today!).
  - When ≥1 stage selects a distinct model from the active provider's deck → compiles `enabled: true`, groups stages sharing a model into clean `RouteCandidate` entries with deterministic `route_id: "deck-${provider}-${slug(model)}"`, `capabilities: ['json', 'stream', 'text']`, `quality_tier` (4 for flagship/reasoner/pro/max, 3 for standard/plus/sonnet/4o, 2 for fast/turbo/mini/flash/haiku — automatically promoted to ≥3 if assigned to `analyst`/`reflection`/`report` so deep/complex studies never hit `configured_quality_tier_too_low`!), `context_tokens: 128000` (or model-known context up to `1000000`), `data_classes: ['public', 'private']`, while **preserving** any existing `prompt_cache`, `native_protocol`, `price_source`, `input/output_usd_per_million`, `endpoint_data_classes`, `fallback_data_classes`, `allow_private_fallback`, and `max_capability_upgrades` from the incoming `config.routing`!
- **Decompile `config.routing` → Visual Stage Slots**:
  - Reads existing `config.routing.candidates` matching `config.provider` and maps each stage (`planner..render`) to its winning candidate model; preserves any unmapped/native candidates (e.g., `Self-RAG` / `Search-R1` `native_protocol` routes) in a subtle badge + the Advanced JSON Drawer so nothing is ever lost on save!
- **"一键发牌 · 推荐组合" (Deal Recommended Hand) Presets**:
  - **Balanced Research Hand (`均衡研究牌组`)**: Fast model (`qwen-turbo` / `deepseek-flash` / `gpt-4o-mini` / `claude-haiku-4-5` / `gemini-2.5-flash`) → `planner` + `render`; Flagship (`qwen-max` / `deepseek-v4-pro` / `gpt-4o` / `claude-sonnet-4-5` / `gemini-2.5-pro`) → `analyst` + `report`; Balanced (`qwen-plus` / `deepseek-reasoner` / `gpt-4o` / `claude-sonnet-4-5` / `gemini-2.5-pro`) → `reflection`.
  - **Speed / Small-Scale Hand (`极速摸底牌组`)**: Fast/low-latency model across all 5 stages.
  - **Single Master Hand (`统一主模型`)**: Resets routing to `{}` so primary handles all stages cleanly.

### 4.5 Interaction State Machine

```mermaid
stateDiagram-v2
    [*] --> DEALING_HAND: Panel mount / "Deal Hand" click
    DEALING_HAND --> IDLE_HAND: Staggered deal settled (50ms × N)
    IDLE_HAND --> HOVER_FAN: Pointer hover or Keyboard Arrow focus
    HOVER_FAN --> IDLE_HAND: Pointer leave / blur
    HOVER_FAN --> DRAGGING_CARD: PointerDown + move > 6px
    HOVER_FAN --> MAT_CONFIGURE: Click / Enter / Space (draws & flips 180deg)
    DRAGGING_CARD --> IDLE_HAND: Drop outside targets (discard spring-back)
    DRAGGING_CARD --> MAT_CONFIGURE: Drop on Tabletop Mat
    DRAGGING_CARD --> SNAPPED_TO_SLOT: Drop on Master / Stage / Fallback Slot
    MAT_CONFIGURE --> MAT_FRONT_PREVIEW: Flip toggle (F key or Flip button)
    MAT_FRONT_PREVIEW --> MAT_CONFIGURE: Flip toggle
    MAT_CONFIGURE --> TESTING_CONN: Click "测试连接" (T key)
    TESTING_CONN --> TEST_OK: ok === true (emerald glow + latency badge)
    TESTING_CONN --> TEST_ERR: ok === false (micro-shake + category fix hint)
    TEST_OK --> MAT_CONFIGURE: Edit field
    TEST_ERR --> MAT_CONFIGURE: Edit field
    MAT_CONFIGURE --> SNAPPED_TO_SLOT: Click "设为主模型" / "设为备用" / Stage chip
    MAT_CONFIGURE --> IDLE_HAND: Esc / "放回手牌" (card.discard)
    SNAPPED_TO_SLOT --> IDLE_HAND: Persist success -> hand badge updates
```

### 4.6 Mathematical Specification of Card-Hand Physics (`cardDeckPhysics.ts`)

#### A. Resting Fan Arc Geometry ($N$ cards, index $i \in \{0, \dots, N-1\}$)
Let container width be $W_c$, card width $w = 156\text{px}$ (desktop) / $136\text{px}$ (tablet), card height $h = 216\text{px}$.
$$u_i = \begin{cases} 0 & N = 1 \\ \frac{2i}{N - 1} - 1 & N > 1 \end{cases} \in [-1, 1]$$
$$\theta_{\max} = \min\!\big(20^\circ,\; 3.0^\circ \cdot (N - 1)\big), \qquad \theta_i^{\text{base}} = u_i \cdot \theta_{\max}$$
$$W_{\text{spread}} = \min\!\big(\max(220,\; W_c - w - 48),\; (N - 1) \cdot 88\big)$$
$$x_i^{\text{base}} = u_i \cdot \frac{W_{\text{spread}}}{2}, \qquad y_i^{\text{base}} = 26 \cdot u_i^2$$

#### B. Hover-Lift & Neighbor Repulsion Wave (Index $h$ hovered or keyboard-focused)
For each card $i$ when no card is being dragged:
- **Focused card ($i = h$)**:
  $$x_h^* = x_h^{\text{base}}, \quad y_h^* = y_h^{\text{base}} - 36, \quad \theta_h^* = 0^\circ, \quad s_h^* = 1.09, \quad z_h = 60$$
  Local normalized pointer position $(p_x, p_y) \in [-1, 1]^2$ inside card bounding box drives subtle 3D tilt + specular highlight:
  $$\text{tiltX} = -p_y \cdot 6.5^\circ, \quad \text{tiltY} = p_x \cdot 7.5^\circ, \quad \text{--card-mx} = (p_x + 1)\cdot 50\%, \quad \text{--card-my} = (p_y + 1)\cdot 50\%$$
- **Neighbor cards ($i \neq h$, $d = i - h$)**:
  $$x_i^* = x_i^{\text{base}} + \operatorname{sign}(d) \cdot \frac{44}{|d|^{0.85}}, \quad y_i^* = y_i^{\text{base}} + 5, \quad \theta_i^* = \theta_i^{\text{base}} + \operatorname{sign}(d) \cdot \frac{3.4^\circ}{|d|}, \quad s_i^* = 0.985, \quad z_i = 10 + i$$

#### C. Zero-Dependency Semi-Implicit Euler Spring Integrator
Each animated DOF $q \in \{x, y, \theta, s\}$ maintains state $(q, v)$ and advances per frame ($\Delta t = \min(\text{elapsed}, 0.032)\text{s}$):
$$a = -k \cdot (q - q^*) - c \cdot v, \qquad v \leftarrow v + a \cdot \Delta t, \qquad q \leftarrow q + v \cdot \Delta t$$
Auto-sleep condition: loop terminates `requestAnimationFrame` as soon as $\max |q - q^*| < 0.08$ and $\max |v| < 0.08$ across all cards (snapping exact target values → **0% idle CPU/GPU drain**).

| Motion Phase | Stiffness $k$ | Damping $c$ | Damping Ratio $\zeta = c / (2\sqrt{k})$ | Tactile Feel |
| :--- | :---: | :---: | :---: | :--- |
| Hover Lift & Fan Wave | `280` | `24` | `0.72` | Crisp editorial lift with subtle airy settle |
| Deal / Draw to Tabletop | `220` | `23` | `0.78` | Smooth cardstock glide across mat |
| Snap to Role Slot | `360` | `26` | `0.68` | Confident magnetic lock-in |
| Discard Back to Hand | `250` | `25` | `0.79` | Calm, unhurried return |

#### D. Drag Velocity Tilt & 3D Flip-to-Configure
- During pointer drag (`setPointerCapture`), card tracks pointer delta `(dx, dy)` directly with low-pass horizontal velocity $v_x$:
  $$\theta_{\text{drag}} = \operatorname{clamp}(v_x \cdot 0.42,\; -14^\circ,\; 14^\circ), \qquad s_{\text{drag}} = 1.06$$
- **3D Flip**: Outer `.deck-flip-scene` has `perspective: 1200px`; inner `.deck-flip-card` has `transform-style: preserve-3d` and toggles `transform: rotateY(180deg)` with `transition: transform 460ms var(--cindy-spring-soft, cubic-bezier(0.22, 1, 0.36, 1))`; both `.deck-card-front` and `.deck-card-back` use `backface-visibility: hidden` (back face pre-rotated `rotateY(180deg)`). Inactive face receives `inert` / `aria-hidden="true"` so Tab never focuses hidden inputs!

### 4.7 Shared Soundscape & CSS Token Contract (Coordination with `cindy-ui`)

`card-deck-ui` consumes `cindy-ui`'s shared `frontend/src/lib/soundscape.ts` and `frontend/src/cindy-motion.css` through a tiny fail-safe adapter so both modules evolve independently without build breaks:

| Sound Event ID | Trigger | Recommended Web Audio Synthesis Recipe (for `cindy-ui`'s `soundscape.ts`) | Throttle / Guard |
| :--- | :--- | :--- | :--- |
| `card.deal` | Staggered card deal onto hand | Bandpass filtered white noise (`400 → 1400 Hz`, Q=2.4, 55ms, gain 0.08) | Respects global mute & user-gesture unlock |
| `card.hover` | Hovering/focusing a new card `i` | Soft paper-edge micro-tick (`650 + i * 38 Hz` sine/noise 18ms, gain 0.045) | Debounced ≥65ms; subtle pitch ladder across fan |
| `card.draw` | Card glides from hand to mat | Ascending filtered noise sweep (`320 → 1150 Hz`, 95ms, gain 0.10) | Single fire per draw |
| `card.flip` | 3D flip front ↔ config face | Crisp dual-transient cardstock flick (80ms bandpass 900Hz + 30ms triangle 280→120Hz) | Single fire per flip |
| `card.snap` | Snapping card into Master/Stage/Fallback slot | Mechanical low-mid thud (`310 → 85 Hz` triangle 45ms) + warm 520Hz subtle ping (60ms) | Single fire per snap |
| `card.discard` | Returning card to hand | Descending lowpass paper slide (`620 → 220 Hz`, 110ms, gain 0.07) | Single fire per discard |
| `test.ok` | `/llm/test` returns `ok: true` | Calm two-note ascending fifth chime (`C5 → G5` soft sine, 160ms, gain 0.08) | — |
| `test.error` | `/llm/test` returns `ok: false` | Muted warm double low tap (`190Hz → 150Hz`, 90ms, gain 0.07; never harsh beep) | — |
| `scope.select` | Clicking Small/Standard/Panoramic scope tier | Subtle mechanical detent tick (`740 → 260 Hz` sine, 24ms, gain 0.06) | — |

**Shared CSS Custom Properties Consumed from `cindy-motion.css` (with safe `workspace.css` fallbacks)**:
- Surfaces & hairlines: `var(--cindy-surface, var(--surface))`, `var(--cindy-surface-elevated, var(--surface-elevated))`, `var(--cindy-border, var(--line))`, `var(--cindy-border-strong, var(--line-strong))`
- Radii & shadows: `var(--cindy-radius-card, 16px)`, `var(--cindy-shadow-card, 0 12px 32px rgb(15 23 42 / 0.10))`, `var(--cindy-shadow-lift, 0 22px 48px rgb(15 23 42 / 0.18))`
- Curves: `var(--cindy-ease-out, cubic-bezier(0.16, 1, 0.3, 1))`, `var(--cindy-spring-soft, cubic-bezier(0.22, 1, 0.36, 1))`
- All 4 ADRS themes (`paper-moss`, `ink-teal`, `warm-ochre`, `mist-indigo`) supported cleanly via `color-mix(in srgb, ...)` — zero hardcoded light-only Tailwind colors!

### 4.8 Accessibility, Keyboard Navigation & Reduced-Motion Contract

- **Keyboard Parity (100% Drag-Free Completeness)**:
  - Hand container: `role="listbox"`, `aria-label={t('模型提供商牌堆')}`, roving `tabIndex`.
  - `ArrowLeft` / `ArrowRight` / `Home` / `End` sweeps across cards (triggering hover-lift + neighbor spread + subtle `card.hover` pitch tick).
  - `Enter` / `Space` draws focused card onto Tabletop Mat, flips to config face, and moves focus into the first relevant input (Model ID or API Key).
  - Inside Tabletop Mat: `Alt+F` flips front/back, `Alt+T` tests connection, `Escape` returns card to hand and restores focus to that card button.
  - Every drop target (`Master`, `Fallback`, `Planner..Render`) has an explicit button/menu inside the drawn card AND on each slot (`"分配模型"`), so pointer-drag is an effortless shortcut, never a barrier.
- **`prefers-reduced-motion: reduce` Fallback**:
  - Detected in JS (`window.matchMedia('(prefers-reduced-motion: reduce)')`) AND CSS `@media (prefers-reduced-motion: reduce)`.
  - Disables rAF spring loop, fan arc angles (`θ = 0°`), hover tilt, and 3D `rotateY` flip; renders hand as a clean flat horizontal card shelf and toggles front/config faces via conditional/instant display with zero overlap or hidden backface glitches.
- **Responsive Narrow Viewports (`≤ 720px`)**:
  - Hand switches from fanned arc to a sleek horizontal `scroll-snap-type: x mandatory` tactile card ribbon; Tabletop Mat stacks cleanly above with full-width single-column config fields.

---

## 5. Crystal-Clear Intent, Scale, Budget & Plan/Flow Controls

### 5.1 Unified 3-Tier Visual Scope & Scale Ribbon (`ResearchScopeRibbon.tsx`)

Placed directly beneath the question input in `ResearchComposer.tsx` (replacing opaque `"围绕问题"` ambiguity while keeping `ResearchOptionsEditor` 1 click away):

| Scope Tier | Chinese / English Label | Mapped `depth` & `outputLength` | Source Cap (`candidateFusion`) | Search Rounds (`planningPolicy`) | Budget Preset (`budgetLimits`) | Auto-Hint Query Triggers |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`small`** | **小范围 · 快速摸底**<br>Focused / Small-Scale | `depth: 'brief'`<br>`outputLength: 'short'` | `per_route_top_k: 12`<br>`global_top_k: 10` (≈5–10 篇核心) | `autonomy: 'single_pass'`<br>`maxReplans: 0` | `30,000 tok · 12 calls · 5 min` | `小范围`, `小规模`, `先摸底`, `初步调研`, `精简版`, `只看几篇`, `quick scan`, `small-scale`, `brief overview` |
| **`standard`** | **标准研究**<br>Standard Research | `depth: 'standard'`<br>`outputLength: 'medium'` | `per_route_top_k: 40`<br>`global_top_k: 30` (≈15–30 份来源) | `autonomy: 'bounded'`<br>`maxReplans: 1` | `80,000 tok · 32 calls · 15 min` (or server recommended) | Default balanced mode |
| **`deep`** | **深度全景**<br>Deep Panoramic | `depth: 'deep'`<br>`outputLength: 'long'` | `per_route_top_k: 80`<br>`global_top_k: 60` (≈40–60+ 份来源) | `autonomy: 'bounded'`<br>`maxReplans: 2` | `currentAdvice?.long_form` or fallback `240,000 tok · 96 calls · 45 min` | `深度全景`, `大规模`, `全量`, `系统综述`, `全面深入`, `exhaustive`, `comprehensive survey` |

- **Live Auto-Hint Banner (Non-Destructive)**: As the user types a prompt containing small-scale or panoramic cues while another tier is active, a calm 1-line pill appears (`"检测到「小范围/摸底」意图 — [一键切换为小范围 · ≤10篇 · 5分钟]"`). Clicking applies all 4 synchronized knobs in 1 click (never silently mutates user-edited settings!).
- **Live Effective-Bounds Strip**: Always shows exact active numbers in tabular monospace: `范围: 小范围摸底 · 来源上限 ≤10 · 单轮取证 · 简短报告 · 30k Token / 5分` + `[自定义细调]` button opening `ResearchOptionsEditor`.
- **Sync with `ResearchBudgetPicker.tsx` (`CRD-08` fix)**: Selecting a Scope Tier updates `budgetLimits` cleanly, and `"全面长文"` uses a deterministic static fallback (`240k / 96 / 45m`) before `/budget/recommendation` resolves — never mysteriously disabled!

### 5.2 Upgraded `ResearchScale.tsx` & `intent-scale` Forward Contract

1. **Distinct 5-State Visual Cards**:
   - `specified` → Emerald left accent + check icon (`已明确数值口径`)
   - `needs_definition` → Warm amber accent + target icon (`待明确口径 · 可一键选择`)
   - `research` → Info indigo accent + search icon (`规模为待查结论`)
   - `open` → Neutral slate accent (`不设数值门槛`)
   - `conflict` → Danger coral accent + alert icon (`口径冲突 · 需统一`)
2. **Full Existing + Additive Schema Support** (Coordinated with `intent-scale`):
   ```ts
   export interface ResearchScale {
     status: 'specified' | 'needs_definition' | 'research' | 'open' | 'conflict'
     quantities: Array<{
       metric: string; unit: string; lower: number | null; upper: number | null
       lower_inclusive: boolean; upper_inclusive: boolean; approximate: boolean
       raw: string; source: 'query' | 'additional_constraints'
     }>
     message: string
     omitted_count?: number
     research_metrics?: string[]
     unresolved?: Array<{ raw: string; candidate_metrics: string[] }>
     // Optional forward-compatible fields coordinated with `intent-scale`:
     scope_tier?: 'small' | 'standard' | 'deep' | null
     target_source_cap?: number | null
     recommended_rounds?: number | null
     inferred_signals?: string[]
     confidence?: number | null
   }
   ```
3. **1-Click Clarification & Resolution Chips** (replaces awkward raw `.scale-editor` guesswork):
   - When `status === 'needs_definition'`: renders 1-click chips (`按小范围摸底 (≤10篇)` / `不设数值门槛（按来源口径）` / `补充自定义数值…`) that append the exact backend-recognized phrase or switch scope tier and trigger immediate re-preview!
   - When `unresolved?.length`: renders 1-click metric disambiguation buttons for each `candidate_metrics` item (e.g., `按员工人数` / `按用户数`).
   - Calls `useLocale()` cleanly so live language toggle updates all labels immediately.

### 5.3 Scannable Plan Preview, Re-Run Controls & Workflow Clarity

- **`QueryUnderstandingPanel.tsx` (`UnderstandingSummary`, `CRD-09`)**:
  - **Band 1 (Header)**: Status pill + inferred Scope Tier chip + 1-click quick action links (`调整范围`, `调整交付`).
  - **Band 2 (Intent Grid)**: 2-column visual token cards for Subjects/Topic, Intent Type, Time Window, Modules (pills), Delivery (Format/Length/Kind with provenance tag `本次要求`/`手动选择`/`偏好`/`默认`), and upgraded `<ScaleSummary />`.
  - **Band 3 (Execution Preview & Model Readiness)**: Collapsible clean grid for Source Kinds/URLs, Initial Queries, Planned Questions, Verification Rule, plus an interactive **Model Readiness Bar** displaying active Master model & cost status with a direct `"去牌组配置模型"` button when unconfigured or clicked.
- **`ResearchConfigurationEditor.tsx` (`CRD-10`)**:
  - Adds a crisp 2-step indicator pill inside restart mode (`① 预览更新计划 → ② 创建新研究`) so the preview gate is obvious before launching.
  - Enhances `research_method_configuration_required` error state with an actionable link/callback to open Model Settings directly to the Routing stage rail.
- **`ResearchPlanSummary.tsx` (`CRD-11`)**:
  - Translates `plan.reason` through `reasons[plan.reason] || plan.reason`; uses parameterized `t('第 {0} 版：{1}', plan.revision, translatedReason)`.
  - Moves raw `plan.plan_version` into a secondary muted monospace chip (`v` + short 8-char prefix with full title tooltip).
  - Resolves `step.depends_on` node IDs to human-readable `step.purpose` labels via a `Map<string, string>`.
  - Replaces all hardcoded Tailwind `bg-amber-50`, `bg-xmgray-50`, `border-xmgray-100`, `text-xmgray-500` with semantic workspace CSS classes using `var(--warning-soft)`, `var(--surface-subtle)`, `var(--line)`, `var(--muted)`.
- **`ResearchFlow.tsx` & `researchFlowLoops.ts` (`CRD-12`, `CRD-14`)**:
  - Adds a **Compact Overview (`紧凑视图`) / Full Layered (`完整分层`)** segmented toggle in `.canvas-toolbar`: Compact mode tightens station spacing (`276px` stride, hides Host/Record boxes until toggled) so 1280px laptops read at `~85–95%` zoom instead of `55%`.
  - Fixes `systemNodes` control-edge track collision by routing vertical control lines along a clean dedicated channel (`y = 198 + index * 7` with rounded SVG elbow paths above the Runtime header).
  - Replaces fragile `loops[3]` indexing (`ResearchFlow.tsx:291`) with `const recoveryLoop = loops.find(l => l.id === 'recovery')`.
  - Localizes `p.plan.strategy` in `$configuration` (`hybrid → 混合`, `fixed → 固定`, `dynamic → 动态`).
  - Enriches `$model` Host node (`researchFlowLoops.ts:103`) to list per-stage routed models extracted from `context.budget?.model_requests` (`planner: qwen-turbo · analyst: qwen-max · report: qwen-max`).

---

## 6. Phase-2 Implementation Plan & Cross-Agent Coordination

### 6.1 Strictly Disjoint File Ownership Matrix

| Owner | Action | Files | Purpose |
| :--- | :---: | :--- | :--- |
| **`card-deck-ui`** | **Create** | `frontend/src/components/model-deck/cardDeckCatalog.ts` | 9-card provider catalog, curated starter models, "Deal Recommended Hand" presets, bidirectional `RoutingPolicy` compiler/decompiler |
| **`card-deck-ui`** | **Create** | `frontend/src/components/model-deck/cardDeckPhysics.ts` | Zero-dep fan arc geometry, hover neighbor-parting wave, semi-implicit Euler spring integrator, pointer drag/tilt math |
| **`card-deck-ui`** | **Create** | `frontend/src/components/model-deck/ModelPlayingCard.tsx` | Tactile 3D flippable playing card (front collectible face + back credential/parameter form + test glow + ARIA/keyboard) |
| **`card-deck-ui`** | **Create** | `frontend/src/components/model-deck/RoleSlotMat.tsx` | Tabletop Mat: Master Slot, 5 Stage Routing Slots, Fallback Shield Slot, Jev Auxiliary Card, Read-only Embedding badge, JSON Escape Hatch |
| **`card-deck-ui`** | **Create** | `frontend/src/components/model-deck/model-deck.css` | Card 3D surfaces, pointer specular sheen, magnetic slot glows, 4-theme compatibility, mobile carousel, reduced-motion flat grid |
| **`card-deck-ui`** | **Create** | `frontend/src/components/ResearchScopeRibbon.tsx` | 3-tier 1-click Scope & Scale selector (`小范围/快速摸底` · `标准研究` · `深度全景`) + auto-hint banner + live bounds strip |
| **`card-deck-ui`** | **Modify** | `frontend/src/components/LLMConfigPanel.tsx` | Wire Playing-Card Deck + Tabletop Mat onto existing `/api/v1/config/llm*` queries/mutations with 100% API/masking preservation |
| **`card-deck-ui`** | **Modify** | `frontend/src/components/ResearchScale.tsx` | 5-state semantic cards, `omitted_count`/`research_metrics`/`unresolved` + `intent-scale` optional fields + 1-click resolution chips |
| **`card-deck-ui`** | **Modify** | `frontend/src/components/ResearchBudgetPicker.tsx` + `researchBudget.css` | Non-blocking `全面长文` fallback preset, synced with Scope Ribbon, cohesive styling |
| **`card-deck-ui`** | **Modify** | `frontend/src/components/QueryUnderstandingPanel.tsx` + `configuration.css` | 3-band scannable `UnderstandingSummary`, interactive scope/delivery/model actions |
| **`card-deck-ui`** | **Modify** | `frontend/src/components/ResearchConfigurationEditor.tsx` | 2-step preview indicator + actionable jump to Model Deck on route-missing error |
| **`card-deck-ui`** | **Modify** | `frontend/src/components/ResearchPlanSummary.tsx` | Translated `plan.reason`, readable step dependency names, dark-theme token compliance |
| **`card-deck-ui`** | **Modify** | `frontend/src/components/ResearchFlow.tsx` + `researchFlowLoops.ts` + `research-flow.css` | Compact/Layered toggle, edge collision fix, safe recovery loop lookup, localized strategy, stage-model telemetry |
| **`card-deck-ui`** | **Modify** | `frontend/src/locales/modelProfiles.ts` + `frontend/src/locales/researchFlow.ts` | Complete `zh`/`en` localization for all new card-deck, stage-slot, scope-ribbon, and flow strings (zero edit to `i18n.ts` needed) |
| **Coordinate w/ `cindy-ui`** | **Consume** | `frontend/src/lib/soundscape.ts` & `frontend/src/cindy-motion.css` | Owned by `cindy-ui`; `card-deck-ui` calls the agreed `card.*` / `test.*` / `scope.select` sound events via an optional adapter and consumes `--cindy-*` CSS variables |
| **Coordinate w/ `cindy-ui`** | **Minimal Hook** | `frontend/src/components/ResearchComposer.tsx` | Single clean mount slot for `<ResearchScopeRibbon />` and interactive scale resolution callbacks (coordinated so `cindy-ui` and `card-deck-ui` never conflict on `ResearchComposer.tsx`) |
| **Coordinate w/ `intent-scale`** | **Schema Sync** | `UnderstandingSnapshot.slots.scale` (additive optional fields) | `ResearchScale.tsx` renders rich scope-tier/source-cap badges whenever `intent-scale` populates them, and falls back gracefully otherwise |

### 6.2 Ordered Phase-2 Implementation Steps

1. **Step 2.1 — Deck Core (`cardDeckCatalog.ts`, `cardDeckPhysics.ts`, `model-deck.css`)**: Implement 9-card metadata, bidirectional `RoutingPolicy` compiler/decompiler, zero-dep spring & arc geometry, and 4-theme + reduced-motion CSS.
2. **Step 2.2 — Tactile Card & Tabletop Mat (`ModelPlayingCard.tsx`, `RoleSlotMat.tsx`, `LLMConfigPanel.tsx`)**: Wire full draw/hover/drag/flip/test/snap/discard flows, "Deal Recommended Hand", saved-profile hydration, Fallback custom model support, and Jev auxiliary card against existing `/api/v1/config/llm*` endpoints.
3. **Step 2.3 — Scope Ribbon, Scale & Budget (`ResearchScopeRibbon.tsx`, `ResearchScale.tsx`, `ResearchBudgetPicker.tsx`)**: Build 1-click Small/Standard/Deep Panoramic controls synced with budget & source caps, 5-state scale cards, and 1-click clarification chips.
4. **Step 2.4 — Plan, Re-Run & Flow Polish (`QueryUnderstandingPanel.tsx`, `ResearchConfigurationEditor.tsx`, `ResearchPlanSummary.tsx`, `ResearchFlow.tsx`, locales)**: Deliver 3-band preview summary, readable plan dependencies/reasons, dark-mode fixes, Compact/Layered flow toggle, and full `zh`/`en` copy.
5. **Step 2.5 — Build & Live Visual Verification** (see §6.3).

### 6.3 Non-Regression Verification Plan (Zero `pytest` / `vitest`)

Per `AGENTS.md`, **no `pytest` or `vitest` regression tests will be added, modified, or executed**. Verification in Phase 2 consists strictly of:
1. **Static Type & Production Bundle Gate**:
   - `npx tsc --noEmit` (zero TypeScript errors)
   - `npm run build` inside `frontend/` (clean Vite production bundle, check chunk size stays lean)
2. **Live Interactive Visual & Accessibility Verification (Browser / CDP Screenshots)**:
   - Capture & visually inspect screenshots across:
     - **Model Deck (`?view=settings`)**: Fanned 9-card hand at rest, hover-lift with neighbor parting, card drawn & 3D-flipped to config face, live Test Connection feedback badge, "Deal Recommended Hand" populating all 5 stage slots, Fallback slot filled, mobile `390px` carousel, `ink-teal` dark theme + `paper-moss` light theme, `zh` + `en` locales, and `prefers-reduced-motion: reduce` flat shelf.
     - **Research Composer & Scale (`?view=research`)**: 3-tier Scope Ribbon (`小范围/快速摸底` auto-hint triggered by typing `"小范围调研近两年 Agent 评测基准"`), 5-state `ScaleSummary` with 1-click resolution chips, 3-band `UnderstandingSummary`, and synchronized `ResearchBudgetPicker`.
     - **Plan & Flow (`ResearchPlanSummary` + `ResearchFlow`)**: Clean translated `plan.reason`, readable step dependency badges, Compact vs Layered flow toggle at `1280×800` viewport, zero overlapping edges.
   - Verify keyboard-only traversal (`Tab`, `ArrowLeft`/`ArrowRight`, `Enter`, `Alt+F`, `Alt+T`, `Escape`) and verify DevTools network tab confirms exact `/api/v1/config/llm*` payload compatibility and zero plaintext key storage in `localStorage`.
