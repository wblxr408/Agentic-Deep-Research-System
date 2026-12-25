# 06 · Cindy.app Audio-Visual, Motion Design & Core Frontend Aesthetics Blueprint

> **Specialist**: `cindy-ui` · **Phase**: 1 (Live Research, Audit & Design Specification — Zero Production Edits)  
> **Governing Principles**: [ADRS 核心思想](../DESIGN_PRINCIPLES.md) · [AGENTS.md](../../AGENTS.md) · [前端工作区设计](../FRONTEND_DESIGN.md) · Asset Fidelity Gate  
> **Hard Rule Compliance**: Zero regression tests (`pytest`/`vitest`) added, modified, or executed. 100% of ADRS functional flows, API contracts, `zh`/`en` i18n, and existing high-fidelity media/font/background assets preserved.  
> **Memory Citations**: Checked Basic Memory (`main/decisions/agentic-deep-research-system/adrs-报告正文与研究运行记录分离` — keep report prose free of inline runtime/budget/defensive noise; `main/decisions/adrs/adrs-导入报告模板只提取样式` — preserve layout-only template extraction).

---

## Executive Summary

Live inspection of **`https://cindy.app/`** (production HTML, stylesheets `2p2x-3ifd5ukh.css` & `3xhwqtkypgg10.css`, client motion engine `1ign02l3dn96z.js`, and 1440×900 visual capture) together with Cindy's open-source repository **`github.com/makecindy/cindy`** (`packages/design-tokens`, `apps/desktop/src/shared/agentIsland.ts`, `button.css`, `sidebar-icon-motion.css`, `motionDiscipline.test.ts`) reveals why Cindy feels unmistakably tactile, crisp, and calm at once:

1. **Dual-Register Surface Craft**: Editorial warm-archival cream (`#f3ede2` / `#faf6ee` / `#f2f2ed` / `#fdfdf8`) paired with obsidian ink (`#0f0e15` / `#16151e` / `#181818`), 3.5% SVG `fractalNoise` archival grain, hairline `8%–10%` borders, subtle pointer-tracking spotlight (`[data-spot]`), and disciplined high-contrast accent restraint.
2. **Strict Motion Discipline (`motionDiscipline`)**: Every micro-interaction runs on tokenized durations (`80ms` / `150ms` / `200ms` / `250ms` / `420ms`) and exponential-out curves (`cubic-bezier(0.16, 1, 0.3, 1)`), with pure-DOM rAF variable writes (zero React re-renders on scroll), `IntersectionObserver` `.is-live` pause-when-offscreen, physical `1px` inset button press (`::before`), GPU-only `scaleX` progress bars, and `0.01ms` reduced-motion guards.
3. **Semantic Ambient Soundscape**: Event-driven audio cues (`start`, `attention`, `complete`, `error`, `select`) with volume normalization, non-intrusive acoustic envelopes, and opt-out controls.

By contrast, auditing ADRS's 14 core frontend files uncovered **16 concrete defects (`UI-01`..`UI-16`)**: **5 P0**, **7 P1**, and **4 P2**. Most critically, `editorial-motion.css` (imported after `workspace.css` in `main.tsx:10`) stages a **CSS cascade war** that overrides `paper-moss` and `ink-teal` into Game-Jam neo-brutalism (`Arial Black` report headings, `5px 5px 0` hard offset shadows, periwinkle `#afc1fa` clashes that contradict the moss/teal swatches in `Appearance.tsx`), leaves `warm-ochre`/`mist-indigo` broken in hybrid form, omits `@keyframes fade-enter` and `@keyframes menu-pop` entirely, ships zero auditory feedback, duplicates active-session telemetry across 4–6 stacked boxes, and leaves ADRS's own high-craft local assets (`poppins-*.ttf`, `roboto-mono-400.ttf`, `hero-*-v1.png`) orphaned.

This blueprint defines:
- A complete **Cindy.app Audio-Visual & Motion Teardown** adapted harmoniously to ADRS's 4 themes and scholarly transparency principles (§1).
- A **CHI/UIST 2024–2026 HCI & Mature OSS AI UI Benchmark** grounding progressive disclosure, calm telemetry, and tactile feedback (§2).
- The exact **ADRS Frontend Aesthetic & UX Defect Inventory (`UI-01`..`UI-16`)** with `file:line` evidence (§3).
- The **Shared Frontend Design-Token & Soundscape Contract** (`frontend/src/lib/soundscape.ts` + `frontend/src/cindy-motion.css`) synchronized 1-to-1 with `card-deck-ui` (`07-card-deck-and-controls.md`) so both specialists execute Phase 2 with zero conflicts (§4).
- A **1-to-1 Phase-2 Implementation & Visual Verification Plan** preserving 100% of ADRS features and assets with zero regression tests (§5).

---

## 1. Cindy.app Audio-Visual & Motion Teardown (Primary-Source Evidence)

### 1.1 Exact Palette & Surface Architecture (`cindy.app` Web × `makecindy/cindy` Desktop)

Cindy intentionally bridges two harmonizing visual registers—a bold editorial landing shell (`cindy.app`) and a serene, zero-glare long-session workspace (`cindy-light` & `cindy-dark` in `packages/design-tokens/src/reference/themes.json`):

| Layer / Role | `cindy.app` Editorial Web (`2p2x-3ifd5ukh.css`) | Cindy Desktop Light (`cindy-light`) | Cindy Desktop Dark (`cindy-dark`) | ADRS Harmonized Translation (4 Themes Preserved) |
| :--- | :--- | :--- | :--- | :--- |
| **Canvas / Paper** | `--ink: #0f0e15` (dark sections)<br>`--cream: #f3ede2` (cream sections) | `#f2f2ed` (`hsl(60, 16.1%, 93.9%)`) | `#181818` (`hsl(0, 0%, 9.4%)`) | Keep all 4 authentic palettes (`paper-moss` `#f7f5ef`, `warm-ochre` `#f5f0e7`, `mist-indigo` `#f2f4f9`, `ink-teal` `#0f1115`); restore honest moss/teal/ochre/indigo identities & add subtle archival paper warmth. |
| **Elevated Surface** | `--ink-2: #16151e`, `--ink-3: #201f2a`<br>`--paper: #faf6ee`, `--cream-2: #eae2d2` | `#fdfdf8` (ivory card)<br>`#fafaf5` (soft elevated) | `#1f1f1f` (elevated)<br>`#1d1d1d` (soft elevated) | Multi-step surface ladder (`--cindy-surface`, `--cindy-surface-soft`, `--cindy-surface-elevated`) with crisp `1px` specular top-edge inset (`inset 0 1px rgb(255 255 255 / 0.08)` on dark, `rgb(255 255 255 / 0.7)` on light). |
| **Hairline Border** | `--line-ink: #f3ede224` (14%)<br>`--line-cream: #14131b29` (16%) | `rgba(0, 0, 0, 0.08)` | `rgba(255, 255, 255, 0.10)` | Replace heavy `#191a1c` neo-brutalist `1.5px–2px` borders and `5px 5px 0` hard shadows with translucent `8%–12%` hairline borders (`--cindy-border`) + soft layered ambient elevation (`--cindy-shadow-card`). |
| **Text Hierarchy** | `--fg-ink: #f3ede2`, `--muted-ink: #918f9e`<br>`--fg-cream: #14131b`, `--muted-cream: #5d5b66` | `rgba(0,0,0,0.88)` primary<br>`0.56` secondary · `0.44` tertiary | `rgba(255,255,255,0.82)` primary<br>`0.55` secondary · `0.40` tertiary | High-legibility WCAG AA/AAA ink hierarchy tuned for long academic reports (never harsh `#000` on `#fff`). |
| **Signature Accent** | `--red: #f43d3f` / `--red-deep: #cf2b30`<br>`--blue: #a9c6e8` (cool sky-slate) | `#3c3f43` neutral CTA + `#417cdd` focus/caret/active | `#eeeeee` high-contrast CTA + `#417cdd` ring + `#93c5fd` links | Keep each theme's authentic primary accent (`#2d5a43` moss, `#5ec4b6` teal, `#9c5527` ochre, `#4353c9` indigo) + Cindy signal vermilion (`--cindy-signal: #e5484d` / `#f43d3f`) strictly for live pulse, scroll progress glow, and high-attention alerts. |
| **Atmospheric Texture** | Fixed 3.5% SVG `fractalNoise` film grain (`body:before`); `56px` ink grid & `18px` cream dot matrix with radial fade masks | Clean translucent vibrancy overlays (`rgba(21,21,21,0.80)`) | Subtle translucent overlay (`rgba(21,21,21,0.80)`) | Ultra-subtle `2.2%` archival paper grain (GPU-static, `pointer-events: none`, disabled on print) + masked hairline coordinate grid on Landing hero & Flow viewport. |

### 1.2 Typography & Editorial Hierarchy

- **Cindy.app Web**: `Anton` (condensed uppercase display), `Geist` (UI geometric sans), `Geist Mono` (technical metadata/eyebrows/telemetry), CJK heavy stack (`PingFang SC`, `Microsoft YaHei`, `Noto Sans SC`).
- **Cindy Desktop (`packages/design-tokens/src/reference/foundations.json`)**:
  - `app-font-ui-default`: `Inter Variable, Inter, -apple-system, BlinkMacSystemFont, PingFang SC, Hiragino Sans GB, HarmonyOS Sans SC, Microsoft YaHei UI, Microsoft YaHei, Noto Sans CJK SC, Source Han Sans SC, sans-serif`
  - `app-font-code-default`: `ui-monospace, SFMono-Regular, SF Mono, Menlo, Monaco, Consolas, ..., PingFang SC, monospace`
  - Type scale: `12 / 14 / 16 / 18 / 20 / 24px` with `tabular-nums` on every counter, timestamp, and quota.
- **ADRS Asset-Fidelity Typography Upgrade**:
  - **Self-hosted local fonts ALREADY in `frontend/public/fonts/`** (`poppins-400.ttf`, `poppins-600.ttf`, `poppins-700.ttf`, `roboto-mono-400.ttf`) will be properly wired via `@font-face` (`font-display: swap`) in `cindy-motion.css` — zero external CDN dependency, zero flash of broken fonts!
  - **Three-Voice Hierarchy** (fixing `UI-02`'s accidental `Arial Black` report headings):
    1. `--font-ui` (`--sans`): `"Poppins", "Inter", -apple-system, "PingFang SC", "Microsoft YaHei UI", system-ui, sans-serif` — clean geometric UI controls, landing copy, workspace headers.
    2. `--font-editorial` (`--display-editorial`): `"Iowan Old Style", "Newsreader", "Source Serif 4", "Noto Serif SC", "Songti SC", Georgia, serif` — scholarly **report H1/H2/H3**, callout quotes, and evidence titles for calm long-form reading.
    3. `--font-display` (`--display`): `"Poppins", "PingFang SC", "Microsoft YaHei UI", sans-serif` (weight `700`, tight tracking `-0.035em`) — crisp editorial hero & workspace page headings (completely replacing `"Arial Black"`).
    4. `--font-mono` (`--mono`): `"Roboto Mono", ui-monospace, "SF Mono", Consolas, "Microsoft YaHei UI", monospace` — telemetry metrics, citations `[1]`, model IDs, timestamps, code blocks (`font-variant-numeric: tabular-nums`).

### 1.3 Cindy Motion Choreography & Exact Easing Curves

Extracted directly from `cindy.app` (`2p2x-3ifd5ukh.css`, `3xhwqtkypgg10.css`, `1ign02l3dn96z.js`) and `makecindy/cindy` (`packages/design-tokens/src/reference/foundations.json` + `motionDiscipline.test.ts`):

| Token Name | Exact Value (Cindy Primary Source) | Role in ADRS |
| :--- | :--- | :--- |
| `--cindy-duration-instant` | `80ms` (`motion-instant`) | Physical `1px` button press inset (`::before`), checkbox/toggle detent |
| `--cindy-duration-fast` | `150ms` (`motion-fast`, `motion-exit`) | Hover tints, border emphasis, tooltip/popover exit, dropdown pop |
| `--cindy-duration-base` | `200ms` (`motion-base`) | Tab indicator glide, focus ring bloom, card hover elevation |
| `--cindy-duration-enter` | `250ms` (`motion-enter`) | View cross-fade + 8px rise, drawer slide-in, toast arrival, modal scale-in |
| `--cindy-duration-slow` | `420ms` (`faq-item::details-content`) | Smooth `<details>` accordion height reveal, panel morph, card 3D flip (`460ms`) |
| `--cindy-duration-reveal` | `750ms` (`[data-reveal]`, `.harness-card`) | Landing chapter staggered entrance (`translateY(24px) → 0`), section rule draw (`scaleX(0 → 1)`) |
| `--cindy-ease-out` | `cubic-bezier(0.16, 1, 0.3, 1)` (16× on `cindy.app` + `motion-ease-out`) | **Default primary curve**: explosive initial response with serene, zero-overshoot settle |
| `--cindy-spring-soft` | `cubic-bezier(0.22, 1, 0.36, 1)` (4× on `cindy.app`) | Soft editorial card lifts, 3D card flip (`card-deck-ui`), smooth drawer deceleration |
| `--cindy-ease-move` | `cubic-bezier(0.4, 0, 0.2, 1)` (`motion-ease-move`) | Symmetric layout shifts, segmented pill indicator glide, accordion expand/collapse |
| `--cindy-ease-in` | `cubic-bezier(0.4, 0, 1, 1)` (`motion-ease-in`) | Crisp element exits (dropdowns, dismissed toasts, modals) |
| `--cindy-ease-wipe` | `cubic-bezier(0.77, 0, 0.18, 1)` (`[data-reveal=wipe]`) | Editorial headline clip-path wipe & accent rule sweep |
| `--cindy-ease-magnetic` | `cubic-bezier(0.2, 0.7, 0.2, 1)` (`[data-magnetic]`) | Subtle magnetic CTA hover response (desktop fine-pointer only) |

**Cindy's 6 Engineering Motion Rules (adopted verbatim in ADRS)**:
1. **Zero React Re-renders on Scroll/Pointer** (from `1ign02l3dn96z.js`): A single delegated `pointermove` + `scroll` rAF controller writes CSS custom properties (`--mx`, `--my`, `--tx`, `--ty`, `--p`) directly onto `[data-cindy-spot]` and `.cindy-scroll-progress` (`transform: scaleX(...)`). React state only updates on discrete threshold transitions (e.g., `overHero` boolean).
2. **Off-Screen Pause (`[data-stage]` + `.is-live`)**: Ambient animations (pulse dots, scroll cue, intro video, card sheen) run **only** when their host section has `.is-live` from `IntersectionObserver` AND `!document.hidden`.
3. **Physical `1px` Tactile Press (`button.css`)**: Interactive buttons use a `::before` frame whose `inset` contracts by `1px` on `:active` over `80ms var(--cindy-ease-out)` — crisp mechanical click feel without shifting child text or triggering layout reflow.
4. **Fanned Card-Deck Visual Grammar (`harness-card` on `cindy.app`)**: Cindy.app itself showcases a 5-card fanned agent deck (`--fan-offset`, `--fan-drop`, `--card-tilt`, diagonal specular `cardSheen`, active vermilion `cardLit` border glow, and pointer `[data-spot]` radial highlight). Our shared `cindy-motion.css` directly exposes these surface, spotlight, and sheen tokens for `card-deck-ui`'s 9-card Playing-Card Model Deck!
5. **Smooth Native Disclosures (`::details-content`)**: Progressive enhancement using `::details-content { block-size: 0; transition: block-size 420ms var(--cindy-ease-out), content-visibility 420ms allow-discrete; }` with graceful instant fallback on older engines.
6. **Event-Safe Reduced Motion**: Under `@media (prefers-reduced-motion: reduce)`, use `transition-duration: 0.01ms !important; animation-duration: 0.01ms !important; animation-iteration-count: 1 !important;` (matching `cindy.app`) instead of `transition: none !important`, ensuring `transitionend` listeners never hang while visually eliminating all motion.

### 1.4 Cindy Soundscape Architecture (`agentIsland.ts` → Web Audio Synthesis)

Cindy Desktop defines 5 canonical agent sound events (`start`, `attention`, `complete`, `error`, `select`) with volume normalization (`DEFAULT_AGENT_ISLAND_SOUND_VOLUME = 0.58`) and per-event routing (`done → complete`, `needs-reply → attention`, `error → error`). Rather than shipping heavy MP3 assets into the web bundle, ADRS will implement a **zero-dependency, pure Web Audio API procedural soundscape (`frontend/src/lib/soundscape.ts`)** inspired by Cindy's acoustic identity + Raycast/Linear's tactile micro-transients:
- **Zero network / bundle bloat** (~4 KB gzipped TypeScript, zero `.mp3` files to fetch or decode).
- **Physical-material acoustic palette**: Soft muted marimba/glass harmonic intervals for milestones; filtered noise transients for cardstock & paper interactions; low-Q wooden detent clicks for UI toggles (never harsh square-wave beeps or gamey arcade fanfares).
- **Polite browser & accessibility etiquette**: Lazy `AudioContext` creation/resume on first user gesture; global mute toggle + volume preset (`off` / `subtle` / `standard`) persisted in `AppearanceProvider`; automatically defaults to `off` when `prefers-reduced-motion: reduce` is active unless explicitly enabled by user; hard peak limiter (`DynamicsCompressorNode`) capping output well below discomfort thresholds (`≤ -14 dBFS`).

---

## 2. Top-Tier HCI Literature (CHI/UIST 2024–2026) & Mature OSS AI UI Survey

| Source (Venue / Product) | Core Mechanism / Finding | Concrete Application to ADRS `cindy-ui` |
| :--- | :--- | :--- |
| **Sensecape** (Suh et al., *UIST '23*) & **Selenite** (Liu et al., *CHI '24*) | Multilevel abstraction & overview-first sensemaking prevent cognitive overload in long LLM research sessions. | Consolidate ADRS's 4–6 competing session boxes into a **2-tier Workbench Hierarchy**: Level 1 Calm Command Strip + Unified Progress Card; Level 2 collapsible Flow/Materials/Inspector drawers. |
| **WaitGPT** (Xie et al., *UIST '24*) | Translates opaque multi-step agent execution into scannable, live stage summaries users can monitor and steer without reading raw logs. | Upgrade `ResearchProgress` from a wall of plain `<p>` text into a visual **5-Stage Stepper** (`Plan → Gather → Analyze → Verify → Deliver`) with live sub-step indicators and structured source-coverage pills. |
| **Co-STORM** (Jiang et al., *EMNLP '24*) & **Luminate** (Suh et al., *CHI '24*) | Structured multi-perspective exploration & dimensional overviews help users navigate open-ended knowledge curation without losing provenance. | Elevate `ReportPreview` + `EvidenceRail` with calm editorial typography, viewport-safe inline citation hover previews, smooth GPU reading progress, and seamless side-rail evidence inspection. |
| **Trust Calibration & Direct Manipulation vs. Agentic UI** (*CHI '24–'26* / Shneiderman & Maes discourse) | Transparency must calibrate appropriate reliance (never bury failure/limits, never spam raw internals). | Keep report body strictly scholarly (per Basic Memory decision), while presenting audit claim coverage, pause diagnoses, and A2AB-06 approval gates in crisp, unmistakable semantic banners outside prose. |
| **TickSens** (*CHI '25*) & **SoundWeaver** (*CHI '25*) | Subtle, low-arousal cross-modal (visual + soft auditory) cues improve focus and background-task awareness in office workflows without interrupting flow. | Trigger `research.complete` (warm ascending harmonic triad) and `research.attention` (gentle double bell for A2AB-06 approvals) so users working in other tabs calmly notice completion or human-in-the-loop gates. |
| **Cindy.app / `makecindy/cindy`** | Warm archival cream ↔ obsidian ink alternation, `motionDiscipline` tokens, physical `1px` button inset, pointer `[data-spot]` glow, fanned card deck, Agent Island sounds. | Shared `cindy-motion.css` + `soundscape.ts` foundation unifying both `cindy-ui` and `card-deck-ui`. |
| **Linear & Raycast** | Low-saturation calm chrome, ultra-snappy `150–200ms` spring transitions, `⌘K` command-first navigation, crisp mechanical micro-clicks. | Refine header chrome (remove duplicate desktop drawer clutter), add smooth Command Palette / Drawer enter choreography, wire tactile `ui.click` / `ui.tab` / `ui.drawerOpen` micro-sounds. |
| **Perplexity & Vercel AI Elements** (`<Reasoning />`, `<Tool />`, `<Sources />`) | Answer-first hierarchy with smoothly collapsible reasoning/tool accordions, rich source cards with domain favicons/badges, streaming caret with calm breath. | Smooth `::details-content` accordions across `ResearchDashboard` / `ReportDeliveryView`; elevated `EvidenceCards` with pointer spotlight; refined `ExecutionFeed` role pills & "Jump to latest" floating button. |
| **Open WebUI** | Clean markdown/code presentation with copy confirmation, responsive wide/focus reading comfort, unobtrusive toast feedback. | Enhanced `ReportPreview` editorial reading header, clean horizontal-rule publication tables, syntax-block polish, and gentle sound-coupled toasts. |

---

## 3. ADRS Frontend Aesthetic, Motion & UX Defect Inventory (`UI-01` .. `UI-16`)

| ID | Severity | File & Line (`file:line`) | Concrete Aesthetic / Motion / UX Defect | Root Cause | User / System Impact |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **UI-01** | **P0** | `frontend/src/main.tsx:5-10`<br>`frontend/src/workspace.css:3-217`<br>`frontend/src/editorial-motion.css:7-144`<br>`frontend/src/components/Appearance.tsx:5-10` | **CSS Cascade War & Lying Palette Swatches**: `editorial-motion.css` overwrites `paper-moss` (`#2d5a43` → `#3d5798` indigo) and `ink-teal` (`#5ec4b6` → `#afc1fa` periwinkle), imposes brutalist `2px` sharp corners & hard `5px 5px 0` shadows globally, leaves `warm-ochre`/`mist-indigo` half-styled, and leaves `ink-teal`'s `--accent-600` teal so `.btn-primary:hover` (`index.css:51`) flashes green on a periwinkle theme. | Two mutually incompatible design systems (`workspace.css` Claude/Linear soft paper vs `editorial-motion.css` OSGJ Game Jam brutalism) stacked in `main.tsx` without reconciliation. | Every theme looks broken or dishonest; moss/teal swatches do not match the UI; buttons and cards have jarring cross-theme artifacts. |
| **UI-02** | **P0** | `frontend/src/editorial-motion.css:55`<br>`frontend/src/report-reader.css:97,102,302,343`<br>`frontend/src/research-workspace.css:34,258`<br>`frontend/public/fonts/` | **`Arial Black` Report Headings & Orphaned Local Fonts**: `editorial-motion.css:55` forces `--display: "Arial Black"`, which cascades directly into `.reader-prose h1/h2`, `.adrs-delivery h2`, `.evidence-rail-body h3`, and `.composer-heading h1`. Meanwhile self-hosted `poppins-{400,600,700}.ttf` and `roboto-mono-400.ttf` in `frontend/public/fonts/` have ZERO `@font-face` declarations. | Single overloaded `--display` token shared between poster hero and long-form academic report prose; local fonts were dropped into `public/fonts/` without CSS wiring. | Scholarly deep-research reports look loud, cartoonish, and fatiguing to read; high-craft bundled fonts go completely unused. |
| **UI-03** | **P0** | `frontend/src/components/Appearance.tsx:16-49,128-214`<br>`frontend/src/components/ResearchDashboard.tsx:1045-1053,1293-1307`<br>`frontend/src/components/Toast.tsx:34-43` | **Zero Tactile Soundscape & No Audio Cueing**: No Web Audio engine, no mute/volume control in `AppearanceControls` or `CommandPalette`, no subtle completion chime when long-running research finishes, no attention cue for A2AB-06 approvals, and no shared sound hook for `card-deck-ui`'s card interactions. | Audio feedback layer was never architected in ADRS frontend. | UI feels silent and inert compared to Cindy.app; users miss completed 10-minute research runs or paused approval gates in background tabs. |
| **UI-04** | **P0** | `frontend/src/components/EditorialLanding.tsx:39-239,483-653,784-977`<br>`frontend/src/editorial-motion.css:450-1545` | **Jarring Game-Jam Landing & Scroll/Canvas Performance Jank**: (a) `1.16s` artificial blocking preloader curtain (`di-loader`) delays FCP; (b) 7 pastel rainbow scenes + CRT collapse + laser slash + tilted `-2.2deg` cards clash with calm research authority; (c) scroll listener calls 3 React `setState`s per scroll frame re-rendering all 1084 lines; (d) 60fps `ctx.drawImage` canvas loop copies a hidden `<video>` needlessly. | Literal port of a 2026 Game Jam microsite pattern rather than Cindy.app's disciplined obsidian ↔ warm-cream editorial architecture and pure-DOM rAF motion runtime. | First impression feels gimmicky/sluggish; measurable scroll jank and CPU/GPU burn on laptops. |
| **UI-05** | **P0** | `frontend/src/components/ReportDeliveryView.tsx:56-76,79-249,303-316`<br>`frontend/src/components/ReportLayoutView.tsx:32-53,136`<br>`frontend/src/components/ReportPreview.tsx:438` | **Report Visual Fragmentation & Crude Chart/Table Rendering**: `ReportDeliveryView.tsx:57` injects an inline `<style>` resetting `--paper/--ink/--line/--accent` onto `--accent-500` (which mismatches overridden dark themes), styles bare `<button>`s inconsistently, renders cramped `12px` boxed tables (`padding: 7px`), and draws inline SVG charts with bare `#999` axes and zero polish/hover motion. | Inline `<style>` string written for offline HTML export overrides live workspace styling directly inside `.report-content`. | Structured illustrated reports look noticeably coarser and differently colored than the surrounding workspace; charts feel prototype-grade. |
| **UI-06** | **P1** | `frontend/src/report-reader.css:7-20,91-299`<br>`frontend/src/components/ReportPreview.tsx:61-98,248-275,402-479` | **Report Reading Ergonomics & Popover Clipping**: (a) Reading progress bar animates layout-triggering `width` instead of GPU `scaleX`; (b) `CitationBadge` tooltip uses fixed `width: 280px; left: 50%; translateX(-50%)` with no edge clamping (clips off narrow/side edges) and zero enter transition; (c) `.reader-prose` lacks an editorial metadata banner (reading time, citation/verified-claim badge outside prose) and publication-grade table/H2 rhythm; (d) `EvidenceCards` lack surface polish and spotlight feedback. | Early reader implementation lacked viewport collision handling, GPU progress compositing, and editorial publication polish. | Inline citations clip awkwardly at line edges; long reports lack visual pacing and archival elegance. |
| **UI-07** | **P1** | `frontend/src/components/ResearchDashboard.tsx:1184-1506`<br>`frontend/src/components/ResearchProgress.tsx:46-125`<br>`frontend/src/research-workspace.css:222-335,552-631` | **Active-Session Card Duplication & Plain-Text Wall**: Active research stacks 4–6 cards vertically above/around the workflow while duplicating `currentStage`, `actualModel`, `used_total_tokens`, and `used_tool_calls` 2–3 times (`.session-header-card`, `ResearchProgress`, and bottom `.workspace-summary-row`). `ResearchProgress` and `ResearchMaterials` dump plain `<p>` / `<ul>` blocks and unstyled `<meter>`/`<progress>` elements. | Incremental features were appended as independent `.workspace-summary` blocks without unifying the Level 1 Workbench vs Level 2 Inspector hierarchy. | Severe vertical bloat; users scroll past repeated telemetry walls before seeing live progress or sources; lacks clear 5-stage visual progress at a glance. |
| **UI-08** | **P1** | `frontend/src/components/EditorialLanding.tsx:541,561,618,634,645,664,688,735,750,789,840,858,909,927,943,985,1042`<br>`frontend/src/App.tsx:348`<br>`frontend/src/editorial-motion.css:1673` | **Hardcoded Inline Hex Colors & Slop Tells**: 18+ hardcoded `#afc1fa`/`#3d5798`/`#545b71` inline styles in `EditorialLanding.tsx` ignore theme switches; `App.tsx:348` inline `fontSize: 15` breaks `.di-kpi-val` baseline alignment; `.di-kpi-cell` uses a flat colored left-edge stripe (`border-left: 3px solid`) + hard box shadow. | Inline hex hacks written directly in JSX during landing redesign instead of semantic CSS tokens. | Changing theme breaks visual consistency; KPI strip looks uneven and template-like. |
| **UI-09** | **P1** | `frontend/src/research-workspace.css:6,227`<br>`frontend/src/workspace.css:1333,1010-1082`<br>`frontend/src/App.tsx:880-1078`<br>`frontend/src/editorial-motion.css:347-363` | **Undefined Keyframes & Stiff View/Panel Transitions**: `research-workspace.css:6,227` references `animation: fade-enter ...` and `workspace.css:1333` references `animation: menu-pop ...`, **neither `@keyframes` exists anywhere in `frontend/src/*.css`**! View switches (`home`/`research`/`documents`/`skills`/`settings`) and panel tab switches (`workflow`/`report`/`records`) snap with zero transition; `.di-nav-drawer` hardcodes `#10131a` conflicting with `Drawer.tsx`. | Keyframes were accidentally deleted during CSS split; views/tabs mount/hide without enter choreography. | Composer, Workspace, and Export Dropdown menus pop harshly with zero animation; navigation feels abrupt and fragmented. |
| **UI-10** | **P1** | `frontend/src/components/ResearchDashboard.tsx:1375,1654,1707,1731`<br>`frontend/src/components/ReportDeliveryView.tsx:148,186,253,317,321`<br>`frontend/src/components/ResearchProgress.tsx:78,115,116` | **Unstyled Native `<details>` Disclosures**: Accordion disclosures across workflow, progress, records, and report charts use raw OS disclosure triangles and instant snap-open/close with no spacing or chevron rotation feedback. | Default browser `<details>` styling left untouched outside `.station-history`. | Secondary progressive-disclosure controls feel unfinished and abrupt. |
| **UI-11** | **P1** | `frontend/src/components/ExecutionFeed.tsx:46-135`<br>`frontend/src/research-workspace.css:633-685` | **Flat Execution Telemetry Log**: `ExecutionFeed` renders uniform timestamped rows with no visual differentiation between agent roles (Planner/Search/Browser/Analyst/Reflection/Report), no live item arrival motion, and abrupt `scrollTop` jumps without a floating "Jump to latest" pill when paused from scrolling up. | Minimal list layout built before structured agent telemetry styling. | Hard to scan fast-streaming multi-agent runs when engineering inspector mode is enabled. |
| **UI-12** | **P1** | `frontend/src/components/ResearchComposer.tsx:142-371`<br>`frontend/src/research-workspace.css:2-185` | **Flat Composer Focus & Missing Scope-Ribbon Mount**: `.question-box` lacks calm editorial focal gravity and tactile press craft; preview results (`composer-preview`) snap in without entrance choreography; no dedicated mount slot beneath `.question-box` for `card-deck-ui`'s 1-click `<ResearchScopeRibbon />` (making "小范围/小规模" opaque before preview). | Composer predates unified Cindy motion tokens and 3-tier scope ribbon design. | Starting a study feels form-like rather than like commanding a precision research instrument. |
| **UI-13** | **P2** | `frontend/src/index.css:33-197`<br>`frontend/src/editorial-motion.css:84-144`<br>`frontend/src/workspace.css:382-579` | **Undisciplined Motion Timings Across Controls**: Buttons, chips, tabs, and inputs scatter 9 ad-hoc durations (`0.12s`, `0.14s`, `0.15s`, `0.16s`, `0.18s`, `0.2s`, `0.22s`, `0.24s`, `0.28s`) and conflicting hover/active physics (`scale(0.985)` vs `translate(1px,1px)`). | No central motion token discipline equivalent to Cindy's `motionDiscipline`. | Micro-interactions feel uneven across neighboring buttons and tabs. |
| **UI-14** | **P2** | `frontend/src/App.tsx:95-256,1023-1077`<br>`frontend/src/editorial-motion.css:150,201-202,319-335`<br>`frontend/src/report-reader.css:9` | **Header Height Mismatch, Broken Dark-Hero Selector & Redundant Desktop Drawer**: (a) `workspace.css:302` (`58px`) vs `editorial-motion.css:150` (`64px`) leaves `report-reader.css:9` (`top: 58px`) 6px behind header; (b) `editorial-motion.css:202` targets `.lang-toggle` while `Appearance.tsx:206` renders `.language-switch`, leaving the language button dim gray on dark hero; (c) `.header-drawer-btn` duplicates all top-nav links even on wide desktop screens. | Selector typo (`.lang-toggle` vs `.language-switch`) and uncoordinated header revisions. | Poor contrast for language switcher on landing hero; unnecessary chrome clutter on desktop header; clipped progress track outside `.research-workspace`. |
| **UI-15** | **P2** | `frontend/src/workspace.css:1620-1627`<br>`frontend/src/editorial-motion.css:1779-1796` | **Harsh Reduced-Motion Override**: `workspace.css:1623` uses `animation: none !important; transition: none !important;` (breaking any `transitionend` promises), duplicated by an incomplete subset rule in `editorial-motion.css:1779-1796`. | Copy-pasted reduced-motion blocks across stylesheets. | Risk of stuck JS transition callbacks under OS reduced-motion preference; duplicated CSS maintenance burden. |
| **UI-16** | **P2** | `frontend/public/backgrounds/hero-{paper-moss,ink-teal,warm-ochre,mist-indigo}-v1.png`<br>`frontend/public/media/adrs-intro/`<br>`frontend/src/App.tsx:315-522` | **Orphaned High-Fidelity Theme Textures & Unbalanced Authenticated Home**: ADRS generated 4 bespoke topographic paper-layer hero artworks (`2.1–2.5 MB` PNGs) referenced in `docs/FRONTEND_DESIGN.md:14`, currently completely unused. Meanwhile the authenticated Home Command Center (`App.tsx:315-510`) sits flat with uneven KPI sizing and zero subtle ambient depth. | Editorial landing replaced the earlier hero without carrying the theme-matched topographic artwork into subtle atmospheric header/banner surfaces. | Under Asset Fidelity Gate, existing bespoke visual assets are wasted instead of elevating the authenticated workspace and theme character. |

---

## 4. Shared Frontend Design-Token & Soundscape Contract (`cindy-ui` × `card-deck-ui`)

> **Single Source of Truth**: `cindy-ui` owns and ships **`frontend/src/lib/soundscape.ts`** and **`frontend/src/cindy-motion.css`** in Phase 2 Step 2.1. `card-deck-ui` imports `soundscape` (or its fail-safe adapter) and consumes `--cindy-*` CSS variables verbatim with zero merge conflicts.

### 4.1 Shared Web Audio Soundscape Contract (`frontend/src/lib/soundscape.ts`)

#### A. Public TypeScript API (Strict Contract)

```ts
export type SoundEventId =
  // --- General Cindy-Inspired UI & Research Lifecycle (`cindy-ui`) ---
  | 'ui.click'            // Tactile primary/secondary button press
  | 'ui.hover'            // Ultra-soft tick on key interactive surfaces (throttled)
  | 'ui.tab'              // Segmented pill-tab or nav view switch
  | 'ui.toggle'           // Appearance / switch / filter pill toggle
  | 'ui.drawerOpen'       // History drawer / Evidence rail / Nav drawer open
  | 'ui.drawerClose'      // Drawer / modal dismiss
  | 'ui.modalOpen'        // Dialog / Command Palette (⌘K) open
  | 'ui.copy'             // Code block / citation copied confirmation
  | 'research.start'      // New research launched (Cindy startup-chime spirit)
  | 'research.stage'      // Major stage advance (Plan → Gather → Analyze → Verify)
  | 'research.complete'   // Report completed (warm ascending triad chime)
  | 'research.attention'  // Human approval gate (A2AB-06) or clarification needed
  | 'research.error'      // Soft warm muted low double-tap on failure
  // --- Playing-Card Model Deck & Scope Controls (`card-deck-ui`) ---
  | 'card.deal'           // Staggered card deal onto fanned hand
  | 'card.hover'          // Hovering/focusing card index `i` (supports pitchIndex)
  | 'card.draw'           // Card glides from hand onto Tabletop Mat
  | 'card.flip'           // 3D flip front ↔ config face
  | 'card.snap'           // Magnetic snap into Master / Stage / Fallback slot
  | 'card.discard'        // Card returns smoothly back into hand
  | 'test.ok'             // `/llm/test` connection verified
  | 'test.error'          // `/llm/test` connection failed (soft muted tap)
  | 'scope.select'        // Clicking Small / Standard / Deep Panoramic scope tier

export type SoundMode = 'off' | 'subtle' | 'standard'

export interface PlaySoundOptions {
  /** Optional 0-based index for gentle pitch ladder (e.g., card fan hover `i`, staggered deal) */
  pitchIndex?: number
  /** Per-call relative gain multiplier clamped to [0, 1.25] (default 1.0) */
  gain?: number
}

export interface SoundscapeAPI {
  play(event: SoundEventId, options?: PlaySoundOptions): void
  getMode(): SoundMode
  setMode(mode: SoundMode): void
  isEnabled(): boolean
  /** Subscribe for React controls (AppearanceControls / CommandPalette) */
  subscribe(listener: () => void): () => void
  /** Pre-warm / unlock AudioContext inside a user gesture if needed */
  unlock(): void
}

export const soundscape: SoundscapeAPI
export function playSound(event: SoundEventId, options?: PlaySoundOptions): void
export function useSoundscape(): { mode: SoundMode; enabled: boolean; setMode: (m: SoundMode) => void; play: SoundscapeAPI['play'] }
```

#### B. Persistence, Privacy & Accessibility Guards
- **Storage Key**: Stored inside existing `deepintel.appearance.v2` preference object as `soundMode?: SoundMode` (migrating cleanly with zero data loss, cross-tab synchronized via `storage` event).
- **Default Behavior**:
  - If `window.matchMedia('(prefers-reduced-motion: reduce)').matches` AND user has not explicitly persisted a `soundMode`, defaults to `'off'` (strict reduced-motion & reduced-audio respect!).
  - Otherwise defaults to `'subtle'` (`masterGain = 0.42`, calm whisper-level feedback); `'standard'` sets `masterGain = 0.72`; `'off'` bypasses `AudioContext` entirely (zero CPU/audio wake).
- **User-Gesture Unlock**: `AudioContext` is lazily instantiated ONLY inside a user pointer/key gesture (`pointerdown` / `keydown` capture listener) and resumed automatically if `state === 'suspended'`. Calls before first gesture silently no-op (zero browser console autoplay warnings!).
- **Master Bus Safety**: All voices route through `masterGain -> DynamicsCompressorNode (threshold -16 dB, knee 18, ratio 8, attack 3ms, release 80ms) -> ctx.destination`, guaranteeing zero clipping even during rapid 9-card deal cascades.
- **Per-Event Cooldown / Rate Limiting**:
  - `card.hover` & `ui.hover`: minimum `65ms` debounce + max 1 concurrent hover voice.
  - `card.deal`: minimum `32ms` stagger guard (allows crisp 9-card cascade without mud).
  - All other events: minimum `40ms` duplicate-fire guard; hard cap of `8` active voices simultaneously.

#### C. Complete Web Audio Synthesis Recipes (All 22 Events)

Every recipe uses pure Web Audio API nodes (`OscillatorNode`, cached 0.25s `AudioBuffer` white/pink noise, `BiquadFilterNode`, `GainNode` with exponential ramps starting/ending at `0.0001` to prevent DC click artifacts):

| Event ID | Acoustic Character | Oscillator / Noise Graph | Pitch / Envelope / Gain |
| :--- | :--- | :--- | :--- |
| **`ui.click`** | Crisp tactile ceramic keycap click | Bandpass noise (`2200 Hz`, Q=3.2) + short sine body | Sine `520 → 190 Hz` (18ms, gain `0.055`) + noise burst (14ms, gain `0.035`) |
| **`ui.hover`** | Whisper-soft air tick | Highpass noise (`3800 Hz`, Q=1.4) | 10ms exponential decay, gain `0.018` |
| **`ui.tab`** | Clean mechanical slide detent | Triangle + sine micro-click | `380 → 540 Hz` (28ms, gain `0.05`) + `1200 Hz` 8ms transient (`0.02`) |
| **`ui.toggle`** | Soft wooden switch snap | Sine + bandpass transient | `pitchIndex ? 460→640 Hz : 560→390 Hz` (32ms, gain `0.055`) |
| **`ui.drawerOpen`** | Gentle warm linen air whoosh | Lowpass-swept pink noise (`220 → 980 → 420 Hz`, Q=1.2) | 120ms smooth bell envelope, gain `0.055` |
| **`ui.drawerClose`** | Soft descending settle | Lowpass-swept pink noise (`760 → 180 Hz`, Q=1.1) | 95ms decay, gain `0.045` |
| **`ui.modalOpen`** | Focused airy glass bloom | Sine harmonic pair (`440 Hz` + `659.25 Hz` E5) + soft noise | 90ms soft attack (10ms) + exponential decay, gain `0.05` |
| **`ui.copy`** | Bright crisp double-tick confirmation | Two sine pulses (`880 Hz`, then `1318.5 Hz` +45ms) | 28ms + 45ms decay, gain `0.05` |
| **`research.start`** | Cindy-inspired calm ignition chord | Soft sine + triangle (`C5 523.25 Hz` → `G5 783.99 Hz` +65ms) through lowpass `2400 Hz` | 220ms warm shimmer tail, gain `0.075` |
| **`research.stage`** | Minimal phase milestone ping | Single pure sine (`587.33 Hz` D5, +pitchIndex semitone up to +5) | 110ms soft bell envelope, gain `0.045` |
| **`research.complete`** | Warm resolving triad chime | Staggered pure sines `C5 (523.25)` → `E5 (659.25, +75ms)` → `G5 (783.99, +150ms)` → `C6 (1046.5, +225ms, 0.4×)` | 480ms resonant marimba tail via `1800 Hz` LPF, gain `0.085` |
| **`research.attention`** | Gentle human-in-the-loop double bell | Warm sine fifth `A4 (440 Hz)` → `E5 (659.25 Hz, +110ms)` with soft overtone | 260ms calm attention cue (never startling alarm), gain `0.075` |
| **`research.error`** | Muted wooden low double tap | Warm triangle `196 Hz (G3)` → `146.8 Hz (D3, +75ms)` via `650 Hz` LPF | 95ms muted decay (never harsh buzz), gain `0.065` |
| **`card.deal`** | Crisp cardstock deal sweep | Bandpass white noise (`400 → 1400 Hz`, Q=2.4) | 55ms envelope, slight pitch shift `1 + (pitchIndex % 9) * 0.03`, gain `0.08` |
| **`card.hover`** | Tactile fanned-card edge riffle | Sine (`650 + (pitchIndex ?? 0) * 38 Hz`) + micro noise (`2800 Hz` BPF) | 18ms fast decay, debounced ≥65ms, gain `0.045` |
| **`card.draw`** | Card gliding across tabletop mat | Bandpass white noise sweep (`320 → 1150 Hz`, Q=1.9) + subtle `260 Hz` air body | 95ms sweep envelope, gain `0.10` |
| **`card.flip`** | Crisp dual-transient cardstock flick | Bandpass noise (`900 Hz`, Q=2.6, 80ms) + triangle body (`280 → 120 Hz`, 30ms) | Two-part transient (+22ms offset), gain `0.085` |
| **`card.snap`** | Magnetic lock-in to Master/Stage/Fallback slot | Triangle thud (`310 → 85 Hz`, 45ms) + warm sine ping (`520 Hz`, 60ms, +12ms) | Confident weighted lock, gain `0.09` |
| **`card.discard`** | Calm card return slide to hand | Lowpass white noise sweep (`620 → 220 Hz`, Q=1.5) | 110ms smooth descent, gain `0.07` |
| **`test.ok`** | Verified connection fifth chime | Pure sine `C5 (523.25 Hz)` → `G5 (783.99 Hz, +65ms)` | 160ms clean luminous tail, gain `0.08` |
| **`test.error`** | Muted low connection failure tap | Triangle `190 → 150 Hz` via `550 Hz` LPF | 90ms gentle double tap, gain `0.07` |
| **`scope.select`** | Precision rotary detent tick | Sine `740 → 260 Hz` + tiny `3200 Hz` click | 24ms crisp mechanical detent, gain `0.06` |

---

### 4.2 Shared Design-Token & Motion CSS Contract (`frontend/src/cindy-motion.css`)

Imported cleanly in `main.tsx` right after `workspace.css` (and **replacing** the destructive neo-brutalist global overrides in `editorial-motion.css`). All 4 themes (`paper-moss`, `ink-teal`, `warm-ochre`, `mist-indigo`) share one unified token hierarchy with **zero broken palette overrides**:

```css
/* === 1. Self-Hosted Local Fonts (Asset Fidelity Gate: frontend/public/fonts/) === */
@font-face { font-family: 'Poppins'; src: url('/fonts/poppins-400.ttf') format('truetype'); font-weight: 400; font-display: swap; }
@font-face { font-family: 'Poppins'; src: url('/fonts/poppins-600.ttf') format('truetype'); font-weight: 600; font-display: swap; }
@font-face { font-family: 'Poppins'; src: url('/fonts/poppins-700.ttf') format('truetype'); font-weight: 700; font-display: swap; }
@font-face { font-family: 'Roboto Mono'; src: url('/fonts/roboto-mono-400.ttf') format('truetype'); font-weight: 400; font-display: swap; }

/* === 2. Shared Cindy-Harmonized Core Tokens (Consumed by BOTH cindy-ui & card-deck-ui) === */
:root {
  /* Motion Discipline (exact Cindy packages/design-tokens + cindy.app values) */
  --cindy-duration-instant: 80ms;
  --cindy-duration-fast: 150ms;
  --cindy-duration-base: 200ms;
  --cindy-duration-enter: 250ms;
  --cindy-duration-exit: 150ms;
  --cindy-duration-slow: 420ms;
  --cindy-duration-reveal: 720ms;

  --cindy-ease-out: cubic-bezier(0.16, 1, 0.3, 1);
  --cindy-spring-soft: cubic-bezier(0.22, 1, 0.36, 1);
  --cindy-ease-move: cubic-bezier(0.4, 0, 0.2, 1);
  --cindy-ease-in: cubic-bezier(0.4, 0, 1, 1);
  --cindy-ease-wipe: cubic-bezier(0.77, 0, 0.18, 1);
  --cindy-ease-magnetic: cubic-bezier(0.2, 0.7, 0.2, 1);

  /* Typography Voices (No Arial Black anywhere!) */
  --font-ui: "Poppins", -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif;
  --font-editorial: "Iowan Old Style", "Newsreader", "Source Serif 4", "Noto Serif SC", "Songti SC", Georgia, serif;
  --font-mono: "Roboto Mono", ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "PingFang SC", monospace;
  --sans: var(--font-ui);
  --display: var(--font-editorial);
  --display-ui: var(--font-ui);
  --mono: var(--font-mono);

  /* Cindy Editorial Brand Signal Accents (used sparingly for live pulse / scroll bar / focus) */
  --cindy-signal: #e5484d;
  --cindy-signal-soft: rgb(229 72 77 / 0.12);
  --cindy-sky: #a9c6e8;
  --cindy-obsidian: #0f0e15;
  --cindy-obsidian-2: #16151e;
  --cindy-obsidian-3: #201f2a;
  --cindy-cream: #f3ede2;
  --cindy-paper-ivory: #faf6ee;

  /* Shared Surface, Border, Radius & Elevation Aliases (Exact contract for card-deck-ui!) */
  --cindy-surface: var(--surface);
  --cindy-surface-soft: var(--surface-subtle);
  --cindy-surface-elevated: var(--surface-elevated);
  --cindy-border: var(--line);
  --cindy-border-strong: var(--line-strong);
  --cindy-radius-sm: 8px;
  --cindy-radius-md: 12px;
  --cindy-radius-card: 16px;
  --cindy-radius-xl: 20px;
  --cindy-shadow-xs: 0 1px 2px rgb(15 14 21 / 0.04), inset 0 1px 0 rgb(255 255 255 / 0.65);
  --cindy-shadow-card: 0 10px 28px rgb(15 14 21 / 0.08), 0 2px 6px rgb(15 14 21 / 0.04), inset 0 1px 0 rgb(255 255 255 / 0.72);
  --cindy-shadow-lift: 0 22px 48px rgb(15 14 21 / 0.15), 0 4px 12px rgb(15 14 21 / 0.06), inset 0 1px 0 rgb(255 255 255 / 0.8);
  --cindy-spot-color: color-mix(in srgb, var(--accent) 13%, transparent);
  --cindy-header-height: 60px;
}

[data-theme="ink-teal"] {
  --cindy-shadow-xs: 0 1px 3px rgb(0 0 0 / 0.34), inset 0 1px 0 rgb(255 255 255 / 0.06);
  --cindy-shadow-card: 0 14px 36px rgb(0 0 0 / 0.44), 0 2px 8px rgb(0 0 0 / 0.28), inset 0 1px 0 rgb(255 255 255 / 0.08);
  --cindy-shadow-lift: 0 26px 60px rgb(0 0 0 / 0.58), 0 6px 16px rgb(0 0 0 / 0.36), inset 0 1px 0 rgb(255 255 255 / 0.12);
  --cindy-spot-color: color-mix(in srgb, var(--accent) 20%, transparent);
}
```

#### Shared Motion Primitives & Utility Classes in `cindy-motion.css`
1. **Restored & Standardized Keyframes** (fixing `UI-09`):
   - `@keyframes fade-enter`: `opacity: 0; transform: translateY(8px)` → `opacity: 1; transform: translateY(0)` (`var(--cindy-duration-enter) var(--cindy-ease-out)`).
   - `@keyframes menu-pop`: `opacity: 0; transform: translateY(-4px) scale(0.97)` → `opacity: 1; transform: translateY(0) scale(1)` (`var(--cindy-duration-fast) var(--cindy-ease-out)`).
   - `@keyframes cindy-sheen`: diagonal specular glint (`translate(-130%) skewX(-18deg)` → `translate(330%) skewX(-18deg)`), consumable by `card-deck-ui` active/tested cards and primary hero CTAs.
   - `@keyframes cindy-stagger-in`: staggered card/row reveal controlled via `--stagger-i` (`calc(var(--stagger-i, 0) * 45ms)`).
2. **Delegated Pointer Spotlight (`[data-cindy-spot]`)**:
   - Powered by a tiny 45-line helper `frontend/src/lib/cindyMotion.ts` (mounted once in `App.tsx`, zero React re-renders, disabled on coarse pointers and `prefers-reduced-motion: reduce`). Writes `--mx`, `--my` and sets `data-pointer=""` on the hovered card so `::after` renders Cindy's radial spotlight glow cleanly across BOTH `cindy-ui` cards (`.home-session-card`, `.evidence-card`, `.cindy-feature-card`) and `card-deck-ui` playing cards!
3. **Physical `1px` Tactile Button Press (`.cindy-press` applied onto `.btn-primary`, `.btn-secondary`, `.btn-danger`, `.btn-ghost`)**:
   - Ported directly from Cindy Desktop's `button.css` (`::before` inset press over `80ms var(--cindy-ease-out)`), eliminating erratic `translate(1px, 1px)` layout jitter.
4. **Smooth Disclosure Accordions (`.cindy-details` + global `details` progressive enhancement)**:
   - Uses `@media (prefers-reduced-motion: no-preference) { details::details-content { block-size: 0; transition: block-size var(--cindy-duration-slow) var(--cindy-ease-out), content-visibility var(--cindy-duration-slow) allow-discrete; overflow: clip; } details[open]::details-content { block-size: auto; } }` plus clean custom chevron markers.
5. **GPU-Composited Reading / Scroll Progress (`.cindy-scroll-progress`)**:
   - `transform: scaleX(var(--progress, 0)); transform-origin: 0 50%;` with subtle accent-to-signal gradient glow — zero layout thrashing on scroll.
6. **Event-Safe Reduced Motion (`@media (prefers-reduced-motion: reduce)`)**:
   - Single authoritative rule in `cindy-motion.css` using `0.01ms !important` durations + `animation-iteration-count: 1 !important` + `scroll-behavior: auto !important` (replacing the conflicting rules in `workspace.css` and `editorial-motion.css`).

### 4.3 Coordination Contract with `card-deck-ui` (`ResearchComposer.tsx`)
- `cindy-ui` owns `frontend/src/components/ResearchComposer.tsx` and will expose an explicit, cleanly styled mount slot right below `.question-box` (and above `.research-quick-choices`) for `card-deck-ui`'s `<ResearchScopeRibbon />` (along with callback props for scope-tier sync and scale clarification chips), keeping the boundary 1-line clean so `card-deck-ui` and `cindy-ui` never experience merge conflicts.

---

## 5. 1-to-1 Concrete Phase-2 Implementation Plan

### 5.1 Strictly Disjoint File Ownership Matrix (`cindy-ui` Only)

Every file below is **100% disjoint** from `card-deck-ui`'s Phase-2 ownership list (`07-card-deck-and-controls.md` §6.1), with only the agreed 1-slot handoff in `ResearchComposer.tsx` and read-only consumption of `soundscape.ts` + `cindy-motion.css`:

| Action | File | Defects Resolved | Preserved Contracts & Assets |
| :---: | :--- | :--- | :--- |
| **Create** | `frontend/src/lib/soundscape.ts` | `UI-03` + `card-deck-ui` audio | Zero-dep Web Audio synth for all 22 events (`ui.*`, `research.*`, `card.*`, `test.*`, `scope.select`), mute/subtle/standard mode, reduced-motion default-off, lazy gesture unlock |
| **Create** | `frontend/src/lib/cindyMotion.ts` | `UI-04`, `UI-09`, `UI-13` | Delegated rAF pointer spotlight (`[data-cindy-spot]`), `IntersectionObserver` `[data-reveal]` & `[data-stage]` `.is-live` pause controller (zero React scroll re-renders) |
| **Create** | `frontend/src/cindy-motion.css` | `UI-01`, `UI-02`, `UI-09`, `UI-10`, `UI-13`, `UI-15`, `UI-16` | `@font-face` for local `Poppins` & `Roboto Mono`, unified `--cindy-*` tokens across all 4 themes, `fade-enter` / `menu-pop` / `cindy-sheen` keyframes, `::details-content`, physical `1px` button press, subtle paper grain, `0.01ms` reduced-motion guard |
| **Modify** | `frontend/src/main.tsx` | `UI-01` | Import `./cindy-motion.css` in deterministic order; keep credential fetch wrapper untouched |
| **Modify** | `frontend/src/index.css` | `UI-01`, `UI-13` | Align `.btn-*`, `.card`, `.input-field`, `.tag`, `.status-dot` onto `--cindy-duration-*` & `--cindy-ease-out` + tactile inset press; preserve all legacy `--xm-*` aliases |
| **Modify** | `frontend/src/workspace.css` | `UI-01`, `UI-09`, `UI-14`, `UI-15`, `UI-16` | Restore honest 4-theme palettes (`paper-moss`, `ink-teal`, `warm-ochre`, `mist-indigo`), unify `60px` sticky header, refine `.home-shell`, `.drawer-panel`, `.cmdk-dialog`, `.toast-item`, remove harsh `animation: none` in favor of `cindy-motion.css` |
| **Modify** | `frontend/src/editorial-motion.css` | `UI-01`, `UI-02`, `UI-04`, `UI-08`, `UI-14` | **Strip** all destructive global `:root` / `Arial Black` / neo-brutalist `.btn-primary`/`.card` overrides; refactor `.di-*` landing styles into Cindy's calm **Obsidian Ink ↔ Warm Archival Cream** alternating cadence with crisp hairlines, masked grids, ambient theme texture layer, and tokenized colors; fix `.language-switch` dark-hero contrast |
| **Modify** | `frontend/src/research-workspace.css` | `UI-07`, `UI-09`, `UI-11`, `UI-12` | Calm unified session command card, 5-stage visual progress stepper, elevated source-coverage pills, refined `ExecutionFeed` role rails + floating "Jump to latest" pill, focused composer styling |
| **Modify** | `frontend/src/report-reader.css` | `UI-02`, `UI-05`, `UI-06`, `UI-10` | Scholarly `--font-editorial` prose typography, GPU `scaleX` reading progress bar (`top: var(--cindy-header-height)`), edge-clamped smooth `CitationBadge` popover, publication-grade horizontal-rule tables, editorial report header strip, elevated `EvidenceCards` with `[data-cindy-spot]` |
| **Modify** | `frontend/src/components/Appearance.tsx` | `UI-01`, `UI-03` | Add `soundMode` (`off` / `subtle` / `standard`) state & cross-tab persistence to `AppearanceProvider` + crisp Soundscape segmented row in `AppearanceControls` menu (plus quick mute icon button in header) |
| **Modify** | `frontend/src/App.tsx` | `UI-03`, `UI-08`, `UI-09`, `UI-14`, `UI-16` | Mount `startCindyMotion()` once; hide redundant `.header-drawer-btn` on wide desktop (`≥ 961px`) while preserving mobile drawer styled with theme tokens; wire subtle soundscape triggers on nav/drawer/command palette; elevate authenticated Home Command Center with subtle theme-matched `/backgrounds/hero-*-v1.png` ambient banner texture & aligned KPI strip; wire `view` enter transition |
| **Modify** | `frontend/src/components/EditorialLanding.tsx` | `UI-04`, `UI-08`, `UI-16` | Remove blocking `1.16s` `di-loader` preloader curtain; replace 60fps `canvas.drawImage` loop with hardware-accelerated `<video>` (preserving `/media/adrs-intro/adrs-intro-30s-v2.{webm,mp4}` & `poster.png` + `IntersectionObserver` pause); replace per-frame scroll `setState` with pure-DOM CSS var updates; refactor 7 scenes into Cindy-grade obsidian ↔ warm-cream alternation with zero hardcoded hex inline styles; preserve 100% of ADRS bilingual copy, manifesto dialog, capability details, and navigation targets |
| **Modify** | `frontend/src/components/ResearchDashboard.tsx` | `UI-03`, `UI-07`, `UI-09`, `UI-10` | Wire `soundscape.play('research.start' | 'research.complete' | 'research.attention' | 'research.error' | 'ui.tab')`; eliminate duplicate 3× telemetry cards by consolidating live metrics into Session Command Header + unified `ResearchProgress`; smooth tab panel entrance; preserve 100% of polling, SSE, approval, budget, recovery, and developerMode logic |
| **Modify** | `frontend/src/components/ResearchComposer.tsx` | `UI-03`, `UI-12` | Calm Cindy focal composer surface, smooth staggered preview reveal, `ui.click`/`research.start` audio cues, and clean mount slot for `card-deck-ui`'s `<ResearchScopeRibbon />` |
| **Modify** | `frontend/src/components/ResearchProgress.tsx` | `UI-07`, `UI-10` | Upgrade plain `<p>` wall into a calm **5-Stage Visual Stepper** (`规划 → 取证 → 深读 → 核验 → 交付`) + compact telemetry chips + clean custom progress bar + structured `ResearchMaterials` source pills (preserving 100% of `useIngestion`, `RetainedEvidenceDownload`, `longReport`, and `searchFeedback` data) |
| **Modify** | `frontend/src/components/ExecutionFeed.tsx` | `UI-11` | Semantic agent-role badges & subtle rail tinting, crisp new-event fade-in, smooth scroll + floating "回到最新 / Jump to latest" pill when scrolled up |
| **Modify** | `frontend/src/components/ReportPreview.tsx` | `UI-02`, `UI-03`, `UI-05`, `UI-06` | GPU `scaleX` progress bar, viewport-edge-clamped `CitationBadge` tooltip (flips left/right automatically near prose edges), calm non-prose editorial metadata bar (word/reading-time estimate, citation count, verified-claim pill — honoring Basic Memory separation rule!), `ui.copy` / `ui.drawerOpen` sounds |
| **Modify** | `frontend/src/components/ReportDeliveryView.tsx` & `ReportLayoutView.tsx` | `UI-05`, `UI-10` | Harmonize `deliveryStyles` & `layoutStyles` onto live theme tokens (while retaining standalone offline HTML fallback vars!), elevate SVG chart typography/axes/hover feedback & publication-grade tables, style `.adrs-delivery` controls consistently, preserve 100% of CSV/SVG/PNG/PDF downloads, fullscreen, and print styles |
| **Modify** | `frontend/src/components/Toast.tsx`, `CommandPalette.tsx`, `Drawer.tsx`, `locales/workspaceV2.ts` | `UI-03`, `UI-09` | Connect Toast tones & Drawer/CommandPalette open/close to `soundscape.play(...)`; add sound toggle command to `CommandPalette`; add `zh`/`en` strings for Soundscape controls & 5-stage progress labels in `workspaceV2.ts` |

### 5.2 Ordered Phase-2 Execution Sequence

1. **Step 2.1 — Shared Foundation First (Unblocks `card-deck-ui` Immediately)**:
   - Implement `frontend/src/lib/soundscape.ts`, `frontend/src/lib/cindyMotion.ts`, `frontend/src/cindy-motion.css`, and wire `soundMode` into `Appearance.tsx` + `main.tsx`. Post an unaddressed board note when these shared primitives land so `card-deck-ui` can consume them directly.
2. **Step 2.2 — Theme Unification & Global Chrome Cleanup**:
   - Reconcile `workspace.css`, `index.css`, and `editorial-motion.css` (zero cascade war, honest 4 themes, local `Poppins`/`Roboto Mono` fonts active, unified `60px` header, dark-hero `.language-switch` contrast fix, desktop redundant drawer hidden).
3. **Step 2.3 — Cindy-Grade Editorial Landing & Authenticated Command Center**:
   - Upgrade `EditorialLanding.tsx` (zero blocking preloader, native hardware `<video>`, zero-rerender scroll engine, obsidian ↔ warm-cream cadence, zero inline hex colors) and `App.tsx` Home Command Center (ambient theme-matched `/backgrounds/hero-*-v1.png` banner, aligned KPI strip, sound cues).
4. **Step 2.4 — Calm Research Workspace, Composer Slot, 5-Stage Progress & ExecutionFeed**:
   - Upgrade `ResearchDashboard.tsx`, `ResearchComposer.tsx` (with `<ResearchScopeRibbon />` slot), `ResearchProgress.tsx`, `ExecutionFeed.tsx`, and `research-workspace.css`.
5. **Step 2.5 — Publication-Grade Report Presentation & Audio-Visual Polish**:
   - Upgrade `ReportPreview.tsx`, `ReportDeliveryView.tsx`, `ReportLayoutView.tsx`, `report-reader.css`, `Toast.tsx`, `CommandPalette.tsx`, `Drawer.tsx`, and `locales/workspaceV2.ts`.
6. **Step 2.6 — Static Build & Live Visual Screenshot Verification** (see §5.3).

### 5.3 Non-Regression Verification Plan (Strict Zero `pytest` / `vitest`)

Per `AGENTS.md` and `docs/DESIGN_PRINCIPLES.md`, **no `pytest` or `vitest` regression tests will be added, modified, or executed**. Phase-2 verification executes strictly:

1. **TypeScript & Production Bundle Gate**:
   - `npx tsc --noEmit` in `frontend/` — verify zero type errors across all modified/new modules (including `soundscape.ts` & `cindyMotion.ts`).
   - `npm run build` in `frontend/` — verify clean Vite production bundle, check CSS/JS bundle sizes remain lean, confirm `/fonts/poppins-*.ttf`, `/fonts/roboto-mono-400.ttf`, `/media/adrs-intro/*`, and `/backgrounds/hero-*-v1.png` resolve cleanly.
2. **Live Visual & Interactive Screenshot Audit (Headless Edge / CDP, Side-by-Side Asset Fidelity Check)**:
   - Launch `vite preview` (or running local stack) and capture + visually inspect screenshots via `read_file` across:
     - **Landing (`?view=home` unauthenticated)**: Desktop `1440×900` Hero (verifying intro video poster/playback, crisp `.language-switch` contrast, zero blocking preloader), Obsidian ↔ Warm Cream section transitions, and Mobile `390×844`.
     - **Authenticated Home & Research Composer (`?view=home`, `?view=research`)**: All 4 themes (`paper-moss`, `ink-teal`, `warm-ochre`, `mist-indigo`) confirming honest swatch-to-surface alignment, no `Arial Black` headings, subtle theme texture fidelity, and Soundscape toggle in `AppearanceControls`.
     - **Active Research Workspace & Report Reader**: 5-stage `ResearchProgress` stepper, deduplicated telemetry bar, `ReportPreview` scholarly editorial headings, publication tables, viewport-clamped `CitationBadge` popover, `EvidenceCards` + `EvidenceRail`, and `ReportDeliveryView` / `ReportLayoutView` charts & offline styles.
     - **Accessibility & Reduced Motion**: Emulated `prefers-reduced-motion: reduce` confirming instant clean layouts, `soundMode` defaulting to `'off'`, and keyboard focus rings intact; both `zh` and `en` locales verified with zero untranslated keys.
3. **Web Audio Soundscape Smoke Verification**:
   - Verify in live browser console/CDP that zero `AudioContext` autoplay warnings occur on initial load, user gesture unlocks cleanly, `soundscape.play(...)` executes every event ID without throwing, and toggling `off` / `subtle` / `standard` persists across reload in `deepintel.appearance.v2`.
