# ADRS 全链路审计与设计报告 — 01：意图理解、规模/范围语义与规划交接

> **专项负责**：`intent-scale`（Intent Understanding & Scale/Scope Semantics）  
> **审计范围**：`app/query_understanding.py`、`app/query_scale.py`、`app/query_targets.py`、`app/query_rewriting.py`、`app/delivery_intent.py`、`app/question_quality.py`、`app/research_scope.py`、`app/planning_control.py`、`app/research_perspectives.py`、`app/agents/planner.py`、`app/api/research.py`，以及直接消费意图/规模契约的下游模块（`app/guardrails/policy.py`、`app/research_limits.py`、`app/research_judgments.py`、`app/discovery_handoff.py`、`app/research_learning.py`、`app/report_planning.py`、`app/adaptive_budget.py`、`app/graph/compiler.py`、前端 `QueryUnderstandingPanel.tsx` / `ResearchScale.tsx` / `ResearchComposer.tsx` / `researchSetup.ts`）。  
> **设计依据**：[ADRS 核心思想](../DESIGN_PRINCIPLES.md)（最小结构、透明计划、ACI 产品接口、禁止新增/执行回归测试 `pytest`/`vitest`）。  
> **阶段边界**：Phase 1 仅做代码审计、文献/开源调研与可落地工程方案设计；不修改生产代码。

---

## 1. 核心发现摘要

对 ADRS 意图理解与规模语义链路的源码级审计及实测探针（对 25 条中英文真实查询直接调用纯函数）暴露出一个**系统性架构断层**：

1. **“小范围/小规模/先摸底/初步调研/精简版/只看几篇”在全链路几乎完全失效或被反向误判**：
   - `app/query_scale.py` 将**研究执行规模**（Task Execution Scale，如“小范围摸底”“大规模全量梳理”）、**样本/篇数上限**（Sample/Source Cap，如“只看 3-5 篇代表论文”“5 papers max”）与**研究对象属性规模**（Subject Entity Metric，如“500 人以上科技公司”“中大规模 GPU 集群”）三者混为一谈。实测中，输入 `先小规模摸底一下清华大学的LLM推理研究，只看3-5篇代表论文`，系统向用户反问 **“规模按什么指标和范围衡量？可以补充人数或营收范围”**，同时实体抽取被贪婪正则污染为 **`"先小规模摸底一下清华大学"`**，而下游预算却反向膨胀为 **`complex`（340,000 tokens / 79 次工具调用 / 60 分钟 / 12 篇源读取）**。
   - `slots.scale` 在整个下游执行图中几乎是**只写不读的死字段**：`research_limits.py`、`research_judgments.py`、`discovery_handoff.py`、`planning_control.py`、`adaptive_budget.py`、`report_planning.py`、`PlannerAgent`、`ReportAgent` **无一读取 `slots.scale`**。
2. **脆弱规则导致高发误阻断与静默降级（多个 P0 缺陷）**：
   - **普通中英文查询遭 HTTP 409 硬阻断**：`app/query_understanding.py:300-311` 对句内指代词（`"it"`、`"they"`、`"它们"`）做无上下文强校验，导致 `"How does FlashAttention work and why is it faster than standard attention?"` 和 `"比较Transformer和Mamba架构，分析它们在长上下文中的表现"` **直接返回 `ready=False`（HTTP 409）无法启动研究**。
   - **短中文查询静默丢失 `browser` 工具权限**：`app/guardrails/policy.py:232-265` 未收录“调研/梳理/摸底/综述”等高频动词，且仅在 `len(text) > 30` 时回退 `ANALYSIS`，导致 `≤30` 字的常见中文调研请求被判为 `TaskIntent.UNKNOWN` 并**静默剥夺 `browser` 工具**，连带使 `discovery_handoff.extend_reads` 全文深读失效。
   - **交付意图与中文量词大面积漏检/误检**：`"用Markdown和PDF格式输出"`（因 `以/用` 要求紧邻后缀）、`"输出一份精简版PDF报告"`、`"写一份关于RAG的精简报告"`、`"output as markdown"` 均被 `delivery_intent.py` 全部漏判；同时 `"写一份报告"` 中的量词 `"一份"` 被 `query_scale.py` 误解析为 `样本量 = 1`；`"什么是..."` 因正则只写了 `是什么` 而被判为 `exploration`；`"2025年至今"` 因缺少 `"至今"` 被截断到 `2025-12-31`。
3. **规划器交接断裂与前后端契约不一致**：
   - `query_understanding.py:384` 在 `options.depth == 'auto'` 时**永远不会输出 `deep`**（即便用户输入 `"深度调研..."`），导致 `query_understanding.complexity='simple'` 与 `research_limits.complexity='complex'` 自相矛盾。
   - `PlannerAgent` 未在提示词中接收明确的规模/节点数/源数包络，且 `SYSTEM_PROMPT:140` 示例自身违规写了自然语言 `browser` query；`discovery_handoff.anchor_plan` 对任何含 `"公司"` 的商业查询强行覆盖为学术三联检索（`论文 学术成果`、`研究团队 作者主页`）。
   - `freeze_data_policy`（`query_understanding.py:461`）在 `scale_terms` 写入（`463-465`）之前执行，导致非公开上下文下系统自身的规模重写查询被网络准入拒绝。

---

## 2. 端到端实测追踪矩阵：“小范围/小规模/精简版/深度全景”到底发生了什么？

下表基于项目 `.venv` 实测调用 `interpret_query`、`interpret_scale`、`requested_delivery`、`build_guardrail_decision`、`university_subject`、`recommend_limits`（基准日期 `2026-04-15`，默认表单状态 `options.depth='auto'`, `output_length='medium'`, `budget_limits=None`）：

| 用户表达样例 | 期望范围/规模语义 | 实际 `slots.scale` | 实际 `depth` / `output_length` | 实际源数/篇数上限 (`max_sources` / `target_works`) | 实际检索轮次/变体 (`max_replans` / `variants`) | 实际预算与工具权限 (`recommend_limits` / `guardrail`) | 实际 UI 展示结果 |
|---|---|---|---|---|---|---|---|
| **小范围**：`帮我小范围调研一下大模型推理优化的最新进展` | `pilot`；浅度快扫、3-5 源、单轮、简报 | `None`（完全忽略“小范围”） | `standard` / `medium` | `max_sources=12`；无 `target_works` | `max_replans=1(默认)` / `max_revision=3` / `variants=2` | `rec=140k tok / 12 calls / 8m`；默认 `unlimited=True`；**`guardrail=UNKNOWN`，`browser` 被静默移除！** | 无规模提示；篇幅“标准”；预算“无上限”；用户不知 `browser` 已丢 |
| **小规模 + 只看几篇**：`先小规模摸底一下清华大学的LLM推理研究，只看3-5篇代表论文` | `pilot`；实体=`清华大学`，目标 `3-5` 篇论文，简报 | `needs_definition` + `论文数=3..5`；**反问“人数或营收范围”** | `standard` / `medium` | `max_sources=12`（`3-5篇`零下游生效） | 强制 3 路学术搜索 + `max_revision=3` | **`rec=340k tok / 79 calls / 60m`**（`complex`+`workload`）；**实体误抽为 `"先小规模摸底一下清华大学"`** | `ready=True` 显示“研究设置已确认”，下方却矛盾地要求补充“人数或营收范围” |
| **初步调研 + 精简版**：`初步调研量子计算在药物发现中的应用，给个精简版就行` | `pilot`；初扫 + `short` 简报 | `None`（“初步调研”未识别） | `standard` / `medium`（“精简版”未命中 `delivery_intent`） | `max_sources=12` | `variants=2` / `max_revision=3` | `rec=140k tok / 12 calls`；**`guardrail=UNKNOWN`，`browser` 被静默移除！** | 篇幅仍为“标准”，形式仍为“完整报告” |
| **只看几篇 + 近半年**：`梳理近6个月Agent安全领域的最新论文，小范围先看5篇代表作` | `pilot`；近 6 个月窗口 + `≤5` 篇 | `specified: 论文数=5..5`；`window=None`（“近6个月”丢失） | `standard` / `medium` | `max_sources=12`（`5篇`零下游生效） | `variants=2` / `max_revision=3` | `rec=140k tok / 12 calls`；`unlimited=True` | 显示 `论文数 5 篇`，但执行仍抓 12 源写中篇完整报告 |
| **商业小范围摸底**：`帮我小范围摸底国内头部大模型公司近半年的推理降本方案` | `pilot`；行业方案快扫 + 近 6 个月 | `None`；`window=None` | `standard` / `medium` | `max_sources=12`；**被 `公司` 误判为 `organization_and_work` 学术流程！** | `anchor_plan` 强塞 `论文 学术成果`/`作者主页` 搜索 | `rec=340k tok / 79 calls / 60m`（`organization_work` 误触发 `deep=True`） | `research_preview` 要求按学术论文和作者单位核对商业降本方案 |
| **英文 small-scale + max**：`Do a small-scale quick survey of RAG rerankers, 5 papers max, brief summary in PDF` | `pilot`；`≤5` 篇 + `short` + `PDF` | `specified: 论文数=5..5`（**`max` 丢失，误为精确等于 5**） | `standard` / `medium`；**`formats=['markdown']`（PDF 和 brief 均漏检！）** | `max_sources=12` | `variants=2` / `max_revision=3` | `rec=140k tok / 12 calls` | 格式未切 PDF，篇幅未切简短，规模未切小范围 |
| **深度全景**：`深度全景调研AI Agent框架：LangGraph vs CrewAI vs AutoGen` | `comprehensive`；深研 + 对比 + 24 源 + 长文 | `None` | **`standard` / `medium`**（`auto` 永不升 `deep`） | `max_sources=12`（未升 24） | `variants=2` | `rec=140k tok / 12 calls / 8m`（`_LONG_RESEARCH` 因“全景”隔开“深度”与“调研”而失配！） | 复杂度仅 `moderate`，未进入深度研究策略 |
| **大规模全量**：`大规模全量梳理2024-2025年具身智能领域的关键论文和开源框架` | `comprehensive`；2024-2025 全景深研 | `needs_definition`：**反问“人数或营收范围”** | `standard` / `medium` | `max_sources=12`（未升 24） | `variants=2` | `rec=140k tok / 12 calls / 8m`（未触发 `_LONG_RESEARCH`） | 向文献综述用户索要“人数或营收范围”，深度与篇幅全未提升 |

---

## 3. 缺陷清单（Defect Inventory Table）

共识别 **18 项独立结构性缺陷**（**P0: 6 项，P1: 8 项，P2: 4 项**）：

| ID | 级别 | 精确位置 (`file:line`) | 典型失败案例（已实测复现） | 根因分析 | 下游影响 |
|---|---|---|---|---|---|
| **INT-01** | **P0** | `app/query_scale.py:64, 272-288`<br>`app/query_understanding.py:319-321` | 1. `先小规模摸底一下清华大学的LLM推理研究，只看3-5篇代表论文` → 提示“可以补充人数或营收范围”<br>2. `大规模全量梳理2024-2025年具身智能关键论文` → 同上<br>3. `调研中大规模GPU集群的互联架构演进` → 向 GPU 集群索要人数/营收<br>4. `不要用小规模数据，请深度调研...` → 否定词无效，仍触发 `needs_definition` | `_QUALITATIVE` 用粗暴子串匹配 `大规模\|中等规模\|小规模\|...`，既不区分**任务执行规模**与**研究对象属性规模**，也不检查前置否定词；且第 272 行 `dimensions = {row['metric']...} - _SAMPLE_METRICS` 刻意减去了 `论文数`/`样本量`，导致含“小规模+3-5篇论文”必落入人数/营收追问分支。 | 用户看到荒谬的企业人头/营收澄清提示；研究规模意图彻底丢失；UI 误导用户去填企业人数阈值。 |
| **INT-02** | **P0** | `app/query_scale.py:212-300`<br>`app/query_understanding.py:383-390`<br>`app/research_limits.py:78-127`<br>`app/research_judgments.py:90-100`<br>`app/discovery_handoff.py:207, 327`<br>`app/planning_control.py:213-239`<br>`app/adaptive_budget.py:293-309` | 1. `帮我小范围调研一下大模型推理优化的最新进展` → `scale=None, depth='standard', max_sources=12`<br>2. `只看3-5篇代表论文` → `max_sources=12, source_read_capacity=12, rec=340k tok/79 calls/60m`<br>3. `深度调研2026年Q1全球算力芯片格局` → `slots.depth='standard'` | 1. 无统一的**执行规模契约（Scope Tier）**，未覆盖“小范围/先摸底/初步调研/快速概览/只看几篇/深度全景/大规模全量/small-scale/quick/exhaustive”等中英表达。<br>2. `query_understanding.py:384` 逻辑 `depth = 'brief' if query_type == 'fact' and level == 'simple' else 'standard'` **永远无法自动推导出 `deep` 或探索类 `brief`**。<br>3. `slots.scale` 在整个执行图中没有消费者，源上限、搜索变体、视角数、补证轮次、报告篇幅、预算建议全部硬编码或脱离规模运行。 | “小范围摸底”跑出 1 小时 79 次工具调用的重型长程任务；“深度全景”反而停留在标准浅层模式（`max_sources=12`、`deep=False`）。 |
| **INT-03** | **P0** | `app/query_targets.py:6-51`<br>`app/query_understanding.py:265-275`<br>`app/discovery_handoff.py:74-105` | 1. `先小规模摸底一下清华大学的LLM推理研究` → `names=['先小规模摸底一下清华大学']`<br>2. `对比MIT和Stanford在AI安全方面的最新论文` → `names=[], org_q=False`<br>3. `调研OpenAI和Anthropic...` → `names=[], org_q=False`<br>4. `...请深度调研北京大学大模型推理` → 句中大学漏检 `names=[]`<br>5. `摸底国内头部大模型公司近半年的推理降本方案` → 泛词 `"公司"` 误触发 `organization_and_work` 学术流程 | 1. `_REQUEST` 仅剥离有限句首动词，`_NAME = r'[\u3400-\u9fff]{2,14}?大学'` 贪婪吞并前置修饰语成为实体名。<br>2. 仅支持句首中文 `XX大学`，不支持英文高校、中外研究院/实验室/企业及句中实体。<br>3. `organization_question()` 仅凭子串 `"公司"` 即判定学术机构研究流程，混淆行业研究与机构画像。 | 冻结实体名被污染导致搜索词彻底失效；英文与非大学机构无法自动识别；普通商业调研被强行塞入学术论文+作者主页三联检索与 60 分钟重预算。 |
| **INT-04** | **P0** | `app/guardrails/policy.py:232-278`<br>`app/api/research.py:704-730, 925, 1110`<br>`app/agents/planner.py:283-287`<br>`app/discovery_handoff.py:284` | 1. `帮我小范围调研一下大模型推理优化的最新进展` (20字) → `intent=UNKNOWN`, `tools=['search','rag']`（**无 `browser`**）<br>2. `初步调研量子计算在药物发现中的应用，给个精简版就行` (24字) → **无 `browser`**<br>3. `调研中大规模GPU集群的互联架构演进` (17字) → **无 `browser`** | `build_guardrail_decision` 关键词列表仅含 `("对比","比较","分析","研究","market","market analysis")`，漏掉 `"调研"/"梳理"/"摸底"/"综述"/"考察"/"评估"` 及全部英文研究词；且 `<30` 字符时落入 `UNKNOWN`，第 263 行仅对 `SEARCH_COMPARE/ANALYSIS/DOC_ANSWER` 开放 `browser`。此外，系统同时存在两套割裂分类器（`query_classification` vs `build_guardrail_decision`），且 `PlannerAgent:283` 未拼接 `additional_constraints`。 | 大量正常短中英文查询**静默丧失 `browser` 正文与 PDF 深读能力**，`extend_reads` 直接空返回，报告只能靠搜索摘要拼凑。 |
| **INT-05** | **P0** | `app/query_understanding.py:300-311, 449, 476`<br>`app/api/research.py:1144-1145` | 1. `How does FlashAttention work and why is it faster than standard attention?` → **`ready=False` (HTTP 409)**：`“it”指向不明确`<br>2. `比较Transformer和Mamba架构，分析它们在长上下文中的表现` → **`ready=False` (HTTP 409)**：`“它们”指向不明确` | 第 300 行正则对任意出现的 `it / they / former / latter / 它们 / 它` 强行在 `pool` 中查找显式登记实体；只要先行词是句内技术概念、产品、公司或英文机构，`pool` 为空即触发阻断式 `unresolved_reference`。 | 大量完全清晰的中英文自然查询直接 409 拒绝启动，严重破坏核心可用性。 |
| **INT-06** | **P0** | `app/delivery_intent.py:13-41, 66-103`<br>`app/research_learning.py:284-386`<br>`app/api/research.py:420-424`<br>`frontend/src/components/researchSetup.ts:140` | 1. `用Markdown和PDF格式输出，不要太长` → `fmts=[], lens=[]`<br>2. `输出一份精简版PDF报告` → `fmts=[], lens=[]`<br>3. `写一份关于RAG的精简报告，不要太长` → `lens=[]`<br>4. `output as markdown` / `brief summary in PDF` → `fmts=[], lens=[]`<br>5. API 客户端或 UI “重新安排研究”(`researchSetup.ts:140`) 发送默认 `output_length='medium'` 时，query 内的篇幅/格式指令全部失效 | 1. `delivery_intent.py:93` `verb in ('以','用') and not postfix` 跳过并列前项 `Markdown`，继而破坏后项 `PDF` 的 `join`。<br>2. `_COMMAND` 要求动词紧贴 token 结尾（中间插入 `精简版`/`关于RAG的` 即失配），且漏掉 `精简版`、`不要太长`、`brief summary`、`output`。<br>3. `resolve_research_delivery:293` 在 `delivery_explicit_fields is None` 时将 `model_fields_set` 中的默认值误判为 `manual`，屏蔽自然语言解析。 | 用户在问题中明确要求的格式（PDF/Markdown）与篇幅（精简版/简短/长文）大面积被静默丢弃。 |
| **INT-07** | **P1** | `app/query_scale.py:14-54, 122-161` | 1. `写一份关于RAG的精简报告` / `输出一份精简版PDF报告` → 误抽 `样本量 = 1 (raw='一份')`<br>2. `5 papers max` → 误解析为精确 `lower=5, upper=5` 而非 `≤5`<br>3. `at most 5 sources` / `1000字以内` / `只看几篇` → 全部 `scale=None` | 1. `_UNIT_METRIC['份'] = '样本量'` 未排除汉语报告/分析量词（`一份报告/一篇综述/一个方案`）。<br>2. `_MEASURE` 后置边界 `tail` 仅含中文，缺英文 `max / or fewer / or less / or more / plus`。<br>3. 指标与单位表缺 `sources / articles / 来源 / 报告 / 字 / 页`，且第 123 行丢弃模糊数量词 `几` 而无近似范围映射。 | 错误的 `样本量=1` 出现在 UI 规模卡片并传入综合上下文；英文上限变成死板等式；常见来源数和字数约束完全失灵。 |
| **INT-08** | **P1** | `app/query_understanding.py:32-39` | 1. `什么是Speculative Decoding？请用1000字以内简明说明` → `query_type='exploration'`, `writing_plan='report'`（而非 `fact`/`answer`）<br>2. `统计比较A和B公司2024年研发投入` → 仅保留 `comparison`，丢弃 `aggregate` | `fact` 正则只写了 `是什么`，遗漏最常见的中文句首 `什么是` 以及 `介绍一下/解释一下/how does ... work`；多意图查询仅取 `next(iter(matched))`，丢弃次要意图信号。 | 简单概念查询绕过直答/简报策略，走完整长报告流程；复合统计对比任务丢失数据分析写作指导。 |
| **INT-09** | **P1** | `app/query_understanding.py:195-228, 322-369` | 1. `调研2025年至今的开源多模态大模型进展` (ref `2026-04-15`) → `window=2025-01-01..2025-12-31, as_of=2025-12-31`（**丢弃 2026 全年！**）<br>2. `近6个月` / `近半年` → `window=None`<br>3. `2026年Q1` → 扩为全年 `2026-01-01..2026-12-31` | `_window` 仅支持 `近N年`、`今年`、`去年` 与四位年份，不支持月/周/半年/季度（`Q1-Q4`/`上半年`/`下半年`）；`since` 正则第 326 行遗漏 `"至今"`/`"到目前为止"`/`"to date"`/`"to present"`；多于 1 个年份时跳过 `before/since/through` 边界解析。 | “2025 年至今”被错当 2025 历史快照导致 2026 最新资料被时间口径排除；近期（月/季度）窗口全部丢失。 |
| **INT-10** | **P1** | `app/query_understanding.py:383-384, 446-448`<br>`app/research_limits.py:16-31, 63-134`<br>`app/api/research.py:674-678, 777-780` | 1. `深度调研2026年Q1全球算力芯片格局` → `understanding.complexity='simple', depth='standard'`，同时 `budget_advice.complexity='complex'`<br>2. `深度全景调研AI Agent框架` → `research_limits` 因“全景”隔断 `"深度"` 与 `"调研"` 而漏判为 `moderate` | `_prepare_query_understanding` 先独立调用 `recommend_limits`（第 676 行），再调用 `interpret_query`（第 778 行）；两处各自用不同正则判断深度和复杂度，缺乏单一事实源（Single Source of Truth）。 | 前端同一页面出现自相矛盾的复杂度、深度和预算建议；模型路由 `deep` 标志与预算阶段分配脱节。 |
| **INT-11** | **P1** | `app/query_understanding.py:461-465`<br>`app/query_scale.py:303-319`<br>`app/query_rewriting.py:35-38`<br>`app/data_governance.py:153-175` | 含 `500人以上科技公司` 且启用内部文档/非公开来源时：`scale_terms` 拼出 `"人数500人以上"` 并在运行期生成新搜索变体，但该变体不在 `approved_search_query_ids` 中 | 1. `freeze_data_policy`（461 行）先于 `result['query_rewriting']['scale_terms']` 赋值（463-465 行）执行，导致 `scale_terms` 变体未被哈希纳入批准白名单。<br>2. `scale_search_terms` 将合成词 `"人数500人以上"` 直接拼接进外部检索串，降低搜索引擎召回率。 | 混合内外资料检索时触发 `private_context_network_query_not_authorized` 误拦截；公网检索因字面拼接噪声词召回下降。 |
| **INT-12** | **P1** | `app/agents/planner.py:139-140, 158-159, 283-318, 531-536`<br>`app/planning_control.py:213-239`<br>`app/discovery_handoff.py:179-261`<br>`app/graph/compiler.py:1148-1160` | 1. Planner 产出非 URL 的 `browser` 节点（受 `SYSTEM_PROMPT:140` 示例诱导），靠 `compile_plan:139` 事后降级<br>2. 无论 `brief`/`standard`/`deep`，Planner 提示词无任何节点数、源数、视角数边界<br>3. `anchor_plan` 将 LLM 精心规划的商业搜索节点全部覆盖为 3 条固定学术查询 | 1. `SYSTEM_PROMPT:140` 示例 `"query": "工信部新能源汽车年度报告"` 与 `USER_TEMPLATE:158` 规则自相矛盾；`_fallback_dag:532` 同样生成非法 `browser` 节点。<br>2. `create_dag` 接收了 `analysis_depth` 却从未注入 prompt；`tool_query_context` 过滤掉了 `scale`/`depth`。<br>3. `anchor_plan:207-261` 条件过宽，不区分商业调研与学术机构调研，也不尊重小范围 `initial_search_limit`。 | Planner 无法按规模产出紧凑（2-3 节点）或全面（8-14 节点）的 DAG；小范围/商业研究被强行改写成重型学术检索。 |
| **INT-13** | **P1** | `app/query_understanding.py:319-321, 449, 476`<br>`app/api/research.py:799-828, 1144-1145`<br>`app/question_quality.py:164-252`<br>`frontend/src/components/QueryUnderstandingPanel.tsx:174-197`<br>`frontend/src/components/ResearchComposer.tsx:249-264` | 1. `scale.status='needs_definition'` 时 UI 同时展示“研究设置已确认”与“规模按什么指标衡量？”<br>2. 所有 `clarifications` 缺结构化选项与 `blocking` 分级，用户无法一键消歧<br>3. 通用任务（无 `organization_research`）调用 `question_quality(state)` 忽略 `slots.modules` 与 `perspectives`，且第 237 行硬编码 `citations: []` | 1. 澄清模型没有 `blocking: bool`、`suggested_options`、`default_option` 契约，将硬冲突与软建议混同。<br>2. `question_quality.py` 仅有事后严格字符串全行匹配（第 195/205 行对 `report_prose` 转义文本精确比对极易脱钩，且通用任务丢弃引文编号），完全缺少事前问题清晰度/歧义评估。 | 澄清体验割裂：该拦的不拦、不该拦的 409 死锁；通用任务的问答质量面板缺失模块映射和引文锚点。 |
| **INT-14** | **P1** | `app/research_perspectives.py:13, 42, 99, 136-137, 144-157, 252-286`<br>`app/api/research_methods.py:1-38` | 1. 小范围快扫仍提示 Planner 最多建 6 个视角、每轮最多 3 个追问<br>2. `apply_user_guidance` 写入的用户引导从未传入 `perspective_replan_hints` 且无 API 入口<br>3. 断点恢复若源对象附加元数据，`identity(sources[key])` 变更导致策展卡片静默失效 | `FOLLOWUP_LIMIT = 3` 与 `maximum six` 静态写死未绑定规模契约；`perspective_replan_hints:144` 未读取 `method_workflow['perspective_guidance']`（违背 `PLANNER_INSTRUCTIONS:283` 承诺）；卡片校验哈希整条可变 dict 而非稳定内容版本 ID。 | 小规模任务视角过载；Co-STORM 人机协同引导机制处于“半断路”状态；恢复后策展摘要易静默丢失。 |
| **INT-15** | **P2** | `app/query_understanding.py:1, 450-453`<br>`app/discovery_handoff.py:61-65` | 中文跨领域学术问题（如 `量子计算药物发现`、`具身智能`、`RAG 重排器`）生成 `work` 检索词时仍为中文 + `论文 学术成果`，漏检 arXiv/OpenAlex 英文文献 | `query_understanding` 教条式排斥一切轻量 LLM 语义解析；`discovery_handoff._PAPER_TERMS` 仅硬编码了 7 个大模型/RL 词条，泛化能力为零。 | 非大模型推理领域的中文深度研究严重漏检核心英文原始论文；隐含范围/复杂多跳/跨语言实体无法校准。 |
| **INT-16** | **P2** | `app/research_scope.py:11, 47-61, 181-196` | 无法将 `Google DeepMind` / `华为诺亚方舟实验室` 建模为企业下属 `department`；预览校验对 1000 条成果与 2000 条关系执行列表线性查找 `key not in output_ids`；组织范围缺抽样上限字段 | `validate_unit` 限制 `department` 仅属 `university`；`OrganizationType` 仅 3 类；未把 `output_ids` 转为 `set`；缺少 `sample_cap` / `scope_tier`。 | 企业下属研发部门建模受限；大规模组织范围无法声明“小范围代表样本”模式。 |
| **INT-17** | **P2** | `app/query_rewriting.py:23-97` | 小范围任务每个搜索节点仍跑 `max_variants=2..4`、`top_k=10..20`；多于 2 个对比实体时第 42 行 `names[:2]` 截断其余对象 | `search_route` 不消费 `scope_contract`，仅按固定 `remaining_calls // 3` 与默认 `max_variants` 截断。 | 小范围任务检索调用浪费且候选过多；3+ 对象对比查询上下文补全偏科。 |
| **INT-18** | **P2** | `app/api/research.py:542-551, 674-838, 891-971`<br>`frontend/src/components/QueryUnderstandingPanel.tsx:65-90`<br>`frontend/src/components/ResearchScale.tsx:1-41` | `/budget/recommendation` 与 `/understanding` 建议不一致；`ResearchResponse` 不返回已冻结的规模/意图摘要；UI 无法展示 `scope_tier`、源数上限、轮次上限与解析来源/置信度 | 两端点调用链不同步；API 响应契约缺少 `scope_contract` 与 `parser_meta`，前端无法让用户一眼看懂“系统如何理解我的小范围/深度需求”并一键微调。 | 违背 ADRS 核心思想第 2 条（透明度：让用户看懂研究计划与范围依据），也阻塞前端卡片式/一键规模控件体验。 |

---

## 4. 顶会论文与成熟开源框架调研

### 4.1 顶会前沿研究（ACL / EMNLP / NAACL / SIGIR / ICLR / NeurIPS / COLM 2024–2026）

| 研究工作与出处 | 核心机制 | 解决的关键痛点 | 对 ADRS 最小结构原则的适配方案 |
|---|---|---|---|
| **CLAMBER** — Zhang et al., *ACL 2024* (arXiv:2405.12063) | 构建约 12K 样本的歧义分类体系：**语言歧义（Linguistic）**、**认知错位（Epistemic Misalignment）**、**输出随机性（Aleatoric Output）**；证明裸 LLM 与 CoT 在歧义识别上普遍过度自信。 | 揭示单纯靠 LLM 自由提示或粗放正则无法区分“真正阻断执行的歧义”与“可合理默认推进的欠规格”。 | 在 ADRS 中建立显式 `ClarificationCategory` 与 `blocking: bool` 分级：硬冲突/缺关键授权才阻断（`blocking=True`），规模/视角欠规格给**可采纳默认值 + 1-click 改写选项**（`blocking=False`），杜绝“过度阻断”与“盲目猜测”两极。 |
| **Clarify When Necessary (IntentSim)** — Michael J.Q. Zhang & Eunsol Choi, *Findings of NAACL 2025* (arXiv:2311.09469) | 提出任务无关的 **IntentSim** 意图熵估计框架：仅当候选用户意图分布熵高于阈值（提问的期望收益 > 打扰成本）时才发起澄清。 | 避免对清晰问题反复追问（如 ADRS 当前对 `"it"`/`"它们"`/`"小规模摸底"` 的误报追问），降低用户交互摩擦。 | 采用**确定性置信度 + 歧义触发器门控**：明确查询（置信度 ≥ 0.75 且无冲突）直接零额外模型调用放行；仅低置信度/高熵冲突触发轻量语义消歧，且最多输出 2 个高区分度选项。 |
| **Tell Me More! (IN3)** — Qian et al., *2024* (arXiv:2402.09205) & **Ask-before-Plan (CEP)** — Zhang et al., *Findings of EMNLP 2024* | IN3 定义“**虚假成功（Fake Success）**”——Agent 忠实执行了未澄清的字面指令却背离用户真实目标；Ask-before-Plan 将 **Clarification** 与 **Execution / Planning** 解耦，在冻结计划前完成缺失约束补全。 | 直击 ADRS 当前缺陷：用户说“小范围摸底 3-5 篇”，系统跑出 12 源 1 小时重型报告即典型“虚假成功”。 | 保持 ADRS **单阶段冻结契约**（不引入额外常驻 Agent）：在 `interpret_query` → `PlannerAgent` 之间冻结单一 `ExecutionScopeContract`，把规模、篇数、轮次、时长和输出形态在规划前一次性对齐并向用户透明展示。 |
| **ClarifyMT-Bench / ClarifyBench / SAGE-Agent** — *ICLR / ACL / OpenReview 2025–2026* | 将**规格不确定性（Specification Uncertainty）**与**模型不确定性（Model Uncertainty）**解耦，在类型化工具参数域上用 **EVPI / Counterfactual Information Gain (CIG)** 决定问什么问题。 | 消除无意义的泛化追问（如给 GPU 集群问“员工人数或营收”），确保每个澄清项都直接映射到具体可执行参数槽位。 | 每个澄清项绑定目标字段 `target_field`（如 `scope_contract.tier`、`slots.time_window`、`subject_scale`），仅针对当前领域有效参数发问并提供类型化候选值。 |
| **PARSE** — *EMNLP Industry Track* & **STRuCT-LLM** — *ICLR* | 通过**严格 Schema 约束的结构化语义解析（Schema-Guided Semantic Parsing）**替代自由文本抽取与脆弱正则，显著降低解析幻觉。 | 解决纯正则对中文口语（`先小规模摸底一下...精简版`）与跨语种（`5 papers max, brief summary in PDF`）的组合爆炸问题。 | 引入单个无状态函数 `refine_intent_with_llm` + 严格 Pydantic `extra='forbid'` 输出契约；仅作用于低置信/跨语种样本，失败或离线时无损回退确定性解析。 |
| **STORM** — Shao et al., *NAACL 2024* (arXiv:2402.14207) & **Co-STORM** — Jiang et al., *EMNLP 2024* (arXiv:2408.15232) | 通过多视角提问树与人机协同主持人（Moderator）控制探索广度与未覆盖空白。 | ADRS 已有 `research_perspectives.py`，但视角上限固定为 6 且 `apply_user_guidance` 未接入重规划闭环。 | 按 `scope_contract.tier` 动态缩放 `max_perspectives`（`2 / 4 / 6`）与 `followup_limit`（`1 / 2 / 3`），并将 `perspective_guidance` 接入 `perspective_replan_hints` 与重规划提示。 |
| **BATS: Budget-Aware Tool Use** — Liu et al., *COLM 2025* (arXiv:2511.17006) & **AgentTTS** — *NeurIPS 2025* | 证明仅靠外部硬切预算会导致 Agent “过度探索”或“仓促收尾”；向规划/执行层显式注入 **Budget Tracker & Scope Envelope**（剩余步数/工具次数/阶段分配），Agent 才能动态决定“深挖 vs 收敛”。 | 解释了为何 ADRS 的 `PlannerAgent` 在无规模/预算提示时，对“小范围”与“全景”生成几乎同构的 DAG。 | 在 `PlannerAgent` 提示词中显式注入冻结的 `ExecutionScopeContract` 包络（目标节点数、源数上限、目标篇数、允许补证轮次、视角上限），同时由 `compile_plan` / `extend_reads` / `iteration_decision` 做服务端确定性硬兜底。 |

### 4.2 成熟开源深度研究框架对比与借鉴

| 开源系统 | 意图/范围/规模控制机制 | 优势 | 局限与教训 | ADRS 借鉴与取舍（遵循最小结构原则） |
|---|---|---|---|---|
| **LangGraph Open Deep Research** (`langchain-ai/open_deep_research`) | 显式两节点前置阶段：`clarify_with_user` → `write_research_brief`，再交给 `research_supervisor`；配置含 `max_researcher_iterations`、`max_concurrent_research_units`。 | 在消耗搜索与多 Agent 算力前冻结结构化研究简报，大幅减少跑偏。 | 每次请求默认多花 1-2 次强制 LLM 调用，简单查询延迟高；缺少确定性权限与预算边界校验。 | 借鉴“前置结构化 Brief”，但采用**确定性快路径优先 + 按需单次轻量 LLM 消歧**，简单/显式请求 0 额外 LLM 延迟，且所有权限/来源/预算由服务端确定性锁定。 |
| **ByteDance DeerFlow** (`bytedance/deer-flow`) | `Coordinator` 负责意图分流与交互式计划确认；`Planner` 受硬参数 `max_step_num`（默认 3）与 `max_plan_iterations`（默认 1）严格约束，防止上下文与 token 爆炸。 | 明确把“单轮步数上限”与“重规划轮次上限”作为一等公民暴露给用户与 API，小规模任务立竿见影地提速降本。 | 缺乏学术/企业指标口径区分与来源级证据核验。 | 直接借鉴 `max_step_num` / `max_plan_iterations` 思路，将其映射为 `scope_contract` 的 `target_plan_nodes`、`max_sources`、`max_replans`，贯穿 `PlannerAgent`、`discovery_handoff`、`planning_control` 与 UI。 |
| **Stanford STORM / Co-STORM** (`stanford-oval/storm`) | 预热（warm-start）主题梳理 → 动态视角树 → 主持人汇总未解追问 + 人类中途插话引导。 | 视角驱动的探索可解释性强，避免盲目堆叠搜索词。 | 固定轮次较重，不适合快速摸底；无确定性安全与预算门控。 | 保留 ADRS 已有的 `research_perspectives.py`，补齐**按规模档位缩放视角/追问上限**与**打通 `perspective_guidance` 到 `replan_node`**。 |
| **GPT-Researcher** (`assafelovic/gpt-researcher`) | 通过 `report_type`（`research_report` / `detailed_report` / `subtopic_report`）、`max_subtopics`（默认 5）、`max_search_results_per_query`、`MAX_ITERATIONS` 阶梯控制广度与深度。 | 报告形态与检索广度强联动，参数直观。 | 依赖开发者手动选配置，不解析自然语言中的“只看 3-5 篇”“精简版”等约束。 | 在 ADRS 中建立**自然语言 + UI 显式控件双入口**映射到统一的 `pilot / standard / comprehensive` 阶梯与 `target_works` 区间。 |
| **Perplexica (Vane)** | 暴露正交二维旋钮：`optimizationMode`（`speed` / `balanced` / `quality`）控制检索与综合开销，`focusMode`（`web` / `academic` / ...）控制来源域。 | 心智模型极简（3 档速度/深度 + 独立来源域），用户 1 秒即可理解并一键切换。 | 偏单轮问答，长文与多跳规划较浅。 | 借鉴其**正交二维心智模型**：`scope_tier`（`pilot` 快速摸底 / `standard` 标准研究 / `comprehensive` 深度全景）独立于 `investigation`（通用问答 / 机构学术 / 行业对比）与 `channels`，彻底终结当前“提及公司就被拖进学术深度重流程”的耦合灾难。 |

---

## 5. 一对一可落地工程方案（Concrete Engineering Solutions）

遵循 [ADRS 核心思想](../DESIGN_PRINCIPLES.md)：**不新增常驻 Agent、不引入重型外部 NLP 框架依赖、保留全部现有权限/来源/预算安全边界**，用普通函数、冻结 Pydantic 契约、确定性优先 + 可选单次受控 LLM 语义解析解决全部 18 项缺陷。

### 5.1 架构总览：确定性优先 + 校准混合语义解析与三轴规模契约

```mermaid
flowchart TD
    Q["用户输入 (Query + Options + Delivery + Org)"] --> D1["Stage 1: 确定性快路径 (0 LLM, <5ms)"]
    D1 --> S3["三轴规模解析 (query_scale.py):<br/>A. 执行规模档位 scope_tier<br/>B. 样本/源/字数上限 sample_constraints<br/>C. 对象属性口径 subject_scale"]
    D1 --> T1["增强实体与领域解析 (query_targets.py):<br/>剥离口语前缀 + 中英机构/概念提示 + 区分学术vs商业"]
    D1 --> DL1["鲁棒交付意图解析 (delivery_intent.py):<br/>并列格式 + 中置修饰 + 完整中英词表"]
    D1 --> TM1["完整时间解析 (query_understanding.py):<br/>至今/近N月/半年/Q1-Q4 + 安全指代消歧"]
    S3 & T1 & DL1 & TM1 --> CONF{"确定性置信度 >= 0.75<br/>且无高熵歧义/跨语种缺口?"}
    CONF -- "是 / 离线 / 禁止外传" --> MERGE["确定性合并与契约冻结 (权威护栏不可突破)"]
    CONF -- "否 (允许且已配模型, <=4s)" --> LLM["Stage 2: 单次受控语义解析 (semantic_intent.py)<br/>Schema-Constrained JSON, advisory-only, 失败回退"]
    LLM --> MERGE
    MERGE --> SC["冻结 ExecutionScopeContract (scope_contract)"]
    SC --> LIM["research_limits.py (统一预算建议)"]
    SC --> STR["research_judgments.py + discovery_handoff.py<br/>(max_sources / target_works / initial_search_limit)"]
    SC --> RW["query_rewriting.py (variants / top_k)"]
    SC --> PLN["PlannerAgent + planning_control.py + research_perspectives.py<br/>(DAG 节点包络 / max_replans / max_perspectives)"]
    SC --> RPT["report_planning.py + ReportAgent (depth / length / kind)"]
    SC --> UI["API /understanding & /budget & UI 卡片 (透明展示 + 一键切换)"]
```

### 5.2 核心数据契约设计（精确 Pydantic Schema）

#### (1) 三轴规模与执行范围契约（新增于 `app/query_scale.py`，嵌套于 `QueryUnderstandingSnapshot`）

```python
ScopeTier = Literal['pilot', 'standard', 'comprehensive']
ScopeTierSource = Literal['explicit_option', 'query_deterministic', 'query_llm_parser', 'preference', 'default']
InvestigationKind = Literal['question_and_evidence', 'academic_organization', 'industry_comparison']

class WorkCountRange(ScopeRecord):
    min_works: int | None = Field(default=None, ge=1, le=50)
    max_works: int | None = Field(default=None, ge=1, le=50)
    approximate: bool = False
    raw: str = Field(default='', max_length=120)

    @model_validator(mode='after')
    def valid_bounds(self):
        if self.min_works and self.max_works and self.min_works > self.max_works:
            raise ValueError('work_count_bounds_reversed')
        return self

class ExecutionScopeContract(ScopeRecord):
    schema_version: Literal['adrs-scope-contract-v1'] = 'adrs-scope-contract-v1'
    tier: ScopeTier = 'standard'
    tier_source: ScopeTierSource = 'default'
    tier_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    tier_signals: tuple[str, ...] = Field(default=(), max_length=8)
    # 明确推导的执行旋钮（均严格受服务端权限与用户显式上限约束）
    effective_depth: Literal['brief', 'standard', 'deep'] = 'standard'
    effective_output_length: Literal['short', 'medium', 'long'] = 'medium'
    max_sources: int = Field(default=12, ge=1, le=24)
    target_works: WorkCountRange | None = None
    initial_search_limit: int = Field(default=3, ge=1, le=4)
    max_query_variants: int = Field(default=2, ge=1, le=4)
    search_top_k: int = Field(default=10, ge=1, le=20)
    max_discovery_depth: int = Field(default=3, ge=1, le=3)
    target_plan_nodes: tuple[int, int] = (4, 8)   # Planner 引导范围 [min, max]，硬上界 <= policy.max_plan_nodes
    max_replans_cap: int = Field(default=2, ge=0, le=5)
    recommended_autonomy: Literal['single_pass', 'bounded'] = 'bounded'
    max_perspectives: int = Field(default=4, ge=0, le=6)
    followup_limit: int = Field(default=2, ge=0, le=3)
    word_budget_hint: int | None = Field(default=None, ge=100, le=50000)  # 如 "1000字以内"
    english_academic_query: str | None = Field(default=None, max_length=300)
    authority: Literal['bounded_by_server_permissions_and_root_budget'] = 'bounded_by_server_permissions_and_root_budget'
```

**规模档位默认映射矩阵（确定性基线，显式用户设置或 `target_works` 优先收敛）**：

| 字段 | `pilot`（小范围/小规模/先摸底/初步/精简/只看几篇） | `standard`（标准研究） | `comprehensive`（深度全景/大规模全量/系统梳理） | 显式 `target_works`（如 `3-5篇`）联动 |
|---|---|---|---|---|
| `effective_depth` (`auto` 时) | `'brief'` | `'standard'` | `'deep'` | 若 `max_works <= 5` 且未设 `deep`，收敛到 `'brief'` |
| `effective_output_length` (非手动时) | `'short'` | `'medium'` | `'long'` | 若 `max_works <= 5` 且未手动指定篇幅，收敛到 `'short'` |
| `max_sources` | `5` | `12` | `24` | `clamp(max_works + 1, 2, tier_max_sources)`（如 `3-5篇` → `max_sources=5`，留足主文献位且不超刷 12 源） |
| `initial_search_limit` | `2` | `3` | `4` | 保持 `≤2`（`pilot`） |
| `max_query_variants` | `1` | `2` | `3` | `min(options.max_query_variants, tier_variants)`（非手动时） |
| `search_top_k` | `5` | `10` | `15` | — |
| `max_discovery_depth` | `2` | `3` | `3` | — |
| `target_plan_nodes` | `(2, 4)` | `(4, 8)` | `(6, 14)` | 写入 Planner 提示词包络 |
| `max_replans_cap` / `recommended_autonomy` | `0` / `'single_pass'` | `1` / `'bounded'` | `3` / `'bounded'` | 若用户未手动覆盖 `planning_policy`，`pilot` 自动切 `single_pass` |
| `max_perspectives` / `followup_limit` | `2` / `1` | `4` / `2` | `6` / `3` | `fact` 查询均为 `0 / 0` |
| 建议预算基线 (`research_limits`) | `36k tok / 10 calls / 5 min` | `120k tok / 18 calls / 10 min` | `320k tok / 48 calls / 35 min` | 按 `max_sources` 线性缩放 `workload` |

#### (2) `QueryOptions` 新增可选显式字段（`app/query_understanding.py`，完全向后兼容）

```python
class QueryOptions(ScopeRecord):
    # ... 保留全部现有字段 ...
    scope_tier: Literal['auto', 'pilot', 'standard', 'comprehensive'] = 'auto'
    target_source_cap: int | None = Field(default=None, ge=1, le=24)
    target_work_count: int | None = Field(default=None, ge=1, le=30)
    use_semantic_parser: bool = False  # 仅在 /understanding 或高歧义时允许单次受控语义解析
```

#### (3) 结构化澄清项契约（解决 INT-05 / INT-13）

```python
class ClarificationOption(ScopeRecord):
    option_id: Identifier
    label: Label
    patch: dict[str, Any] = Field(default_factory=dict)  # 前端一键回填到 query_options / delivery / constraints

class ClarificationItem(ScopeRecord):
    id: Identifier
    message: str = Field(min_length=1, max_length=500)
    blocking: bool = True  # 仅 True 导致 ready=False / HTTP 409；False 为可带默认直接启动的软建议
    category: Literal['conflict', 'scope_ambiguity', 'reference_ambiguity', 'permission_limit', 'delivery_conflict', 'subject_scale'] = 'conflict'
    target_field: str | None = None
    candidate_ids: list[str] | None = None
    suggested_options: list[ClarificationOption] = Field(default_factory=list, max_length=4)
    default_option_id: str | None = None
```

**关键行为变更**：
- `result['ready'] = not any(item.get('blocking', True) for item in result['clarifications'])`。
- 所有**软性欠规格**（如对象属性规模 `subject_scale` 的 `needs_definition`、交付冲突自动回退、低置信度领域提示）一律 `blocking=False`，附带默认推进口径与 1-click `suggested_options`，**绝不再让用户卡死或看到“已确认 vs 请补充”自相矛盾**。
- 所有**硬冲突与安全边界**（日期倒置/冲突、实体范围越权、技能冲突、无可用取证工具、单位冲突、无主语的跨轮裸指代）保持 `blocking=True`。

#### (4) 混合语义解析器契约（新增轻模块 `app/semantic_intent.py`，解决 INT-15）

```python
class SemanticIntentRefinement(ScopeRecord):
    query_type: QueryType | None = None
    secondary_query_types: tuple[QueryType, ...] = Field(default=(), max_length=3)
    scope_tier: ScopeTier | None = None
    target_source_cap: int | None = Field(default=None, ge=1, le=24)
    target_work_min: int | None = Field(default=None, ge=1, le=30)
    target_work_max: int | None = Field(default=None, ge=1, le=30)
    delivery_length: Literal['short', 'medium', 'long'] | None = None
    delivery_formats: tuple[Literal['markdown', 'html', 'json', 'pdf', 'pptx', 'tex', 'tex_pdf'], ...] = ()
    output_kind: Literal['answer', 'summary', 'comparison', 'report', 'data_analysis'] | None = None
    investigation_kind: InvestigationKind | None = None
    entity_hints: tuple[str, ...] = Field(default=(), max_length=8)
    english_academic_query: str | None = Field(default=None, max_length=260)
    clarification_needed: bool = False
    clarification_question: str | None = Field(default=None, max_length=300)
    clarification_options: tuple[str, ...] = Field(default=(), max_length=4)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(default='', max_length=300)
```

**触发与安全防线（严格遵循 ADRS 简洁性与 A2ABreak v2.0 边界）**：
1. **默认零额外开销**：确定性解析器计算 `confidence`（0–1）与 `ambiguity_triggers`（例如：`scope_conflict_cues`、`non_english_academic_topic_missing_translation`、`unresolved_mid_sentence_entities`、`complex_multi_clause_delivery`）。
2. **按需触发**：仅当 `(use_semantic_parser or confidence < 0.75 or bool(ambiguity_triggers))` 且个人模型已配置、且 `data_policy` 允许将输入类别外传给该模型时，执行**最多 1 次** `max_tokens=500, temperature=0.0, timeout=4.0s` 的 JSON 调用。输入包裹在 `untrusted_context('user_research_intent', ...)`。
3. **只读顾问与优雅降级**：解析结果通过 `SemanticIntentRefinement.model_validate` 严格校验；**绝对不可覆盖用户显式字段，不可放宽 `effective_tool_allowlist`、`source_scope`、`data_class` 或 `budget_limits`**；任何超时/限流/解析错误立即静默降级到确定性结果，并在 `parser_meta` 如实标注 `mode='deterministic_fallback'`。

---

### 5.3 逐缺陷（1-to-1）具体代码修改方案

| 覆盖缺陷 | 目标文件 | 具体代码改动设计 |
|---|---|---|
| **INT-01, INT-02, INT-07** | `app/query_scale.py` | 1. 拆分三轴解析函数：`parse_execution_scope(query, extra)`（识别 `pilot`：`小范围/小规模/先摸底/摸底/初步/快速概览/简单了解/精简/只看几篇/先看几份/轻度/small-scale/quick survey/pilot/lightweight/brief scan`；`comprehensive`：`深度全景/大规模全量/全量/全景/全面梳理/系统梳理/深入调研/详尽/exhaustive/comprehensive/in-depth/panoramic`；支持否定词守卫如 `不要小规模/非初步`）、`parse_sample_constraints(query, extra)`（识别 `3-5篇论文`、`5 papers max`、`at most 5 sources`、`只看几篇`→近似 `3..5`、`1000字以内`；新增中文量词排除表 `_CLASSIFIER_EXCLUSION` 屏蔽 `写一份报告/做一个分析/调研一家公司` 误报 `样本量=1`）、`interpret_subject_scale(query, extra)`（仅在定性词修饰对象名词如 `企业/公司/团队/集群/数据集` 且未被否定时触发；按名词领域生成精准建议文案，`GPU集群` 不再问员工人数/营收）。<br>2. 新增 `build_scope_contract(...) -> ExecutionScopeContract` 供全链路共享；保留原 `interpret_scale()` 签名返回向后兼容的 `scale` 字典（增加 `kind='subject_scale'|'sample_cap'|'execution_scope'` 字段）。<br>3. 清理 `scale_search_terms`：不再拼接合成死词 `"人数500人以上"`，仅返回自然可读检索词（如 `"500人以上"` + 主题实体）。 |
| **INT-03** | `app/query_targets.py` | 1. 扩充 `_REQUEST` 与前缀剥离器：递归剥离礼貌/副词/范围/动词短语（`先`、`请`、`帮我`、`小范围`、`小规模`、`摸底`、`初步`、`深度`、`全景`、`全面`、`系统`、`一下`、`关于`、`针对`），并在实体匹配前按动词/介词边界切分，确保 `"先小规模摸底一下清华大学的LLM推理研究"` 严格抽得 **`['清华大学']`**。<br>2. 新增 `extract_query_entities(masked)`：支持句首与句中中文大学/学院/研究院/研究所/实验室（`清华大学`、`中科院计算所`、`麻省理工学院`、`智源研究院`）及英文知名机构/高校正则（`[A-Z][A-Za-z&.\-]+(?:\s+[A-Z][A-Za-z&.\-]+){0,4}\s+(?:University|Institute|Lab(?:oratory)?|College|Research)` + 常见实体提示如 `MIT|CMU|ETH Zurich|OpenAI|Anthropic|DeepMind|NVIDIA`），统一标记 `origin='query', verified_identity=False`。<br>3. 拆分 `organization_question(query)` 为 `classify_investigation(query, organization, entities, purpose)`：返回 `academic_organization`（显式组织研究配置、或包含明确高校/科研院所实体+学术工作词）vs `industry_comparison` / `question_and_evidence`（普通含 `"公司"` 的商业调研不再误入学术三联检索）。 |
| **INT-04** | `app/guardrails/policy.py` | 1. 扩充 `build_guardrail_decision` 研究意图词表：加入 `"调研"`, `"梳理"`, `"摸底"`, `"综述"`, `"考察"`, `"评估"`, `"总结"`, `"进展"`, `"趋势"`, `"架构"`, `"survey"`, `"research"`, `"review"`, `"investigate"`, `"compare"`, `"overview"`, `"analyze"`, `"explain"`, `"benchmark"`；修正 `"是什么"` 同时包含 `"什么是"`。<br>2. 调整 `browser` 工具授权条件：只要不是显式禁用浏览器且风险非阻断，任何 `SEARCH_COMPARE / ANALYSIS / DOC_ANSWER / UNKNOWN`（实质上所有非纯极简 `FACT_LOOKUP`）默认保留 `browser`（即 `if intent != TaskIntent.FACT_LOOKUP: enabled_tools.append("browser")`），彻底杜绝 `<30` 字中文查询静默丢失 `browser`！<br>3. 统一在 `PlannerAgent.create_dag` 传入已冻结的 `decision` 或拼接 `additional_constraints`，消除分类不一致。 |
| **INT-05, INT-08, INT-09, INT-11, INT-13** | `app/query_understanding.py` | 1. **修复 `query_classification`**（第 32-39 行）：`fact` 增加 `什么是|介绍一下|解释一下|含义|\b(?:how does|why is|explain)\b`；保留 `matched_rules` 作为 `secondary_intents`。<br>2. **修复时间解析 `_window` 与边界逻辑**（第 195-228, 322-369 行）：<br>   - `since` 增加 `至今|到现在|到目前为止|截至目前|\b(?:to date|to present|until now|since)\b`；<br>   - 新增 `近\s*([1-9]\d?|[一二两三四五六七八九十]+)\s*个?月`、`近半年`/`最近半年`（减 180 天）、`近\s*([1-9]\d?)\s*周`、`past\s+(\d+)\s+(?:months?|weeks?|days?)`；<br>   - 新增季度与半年解析：`((?:19|20)\d{2})\s*年?\s*(?:Q([1-4])|第([一二三四1-4])季度|(上|下)半年)`（如 `2026年Q1` → `2026-01-01..2026-03-31`）。<br>3. **修复指代消歧阻断（INT-05）**（第 300-311 行）：仅当**句内不存在任何候选主题词/实体**且句首/独立出现跨轮指代（如 `"分析它们的营收"`、`context_session_id` 未填且无对比/主题实体）时发 `blocking=True`；当句内存在主题实体/技术概念（如 `"How does FlashAttention work and why is it faster"`、`"比较Transformer和Mamba，分析它们..."`），判定为**句内回指（intra-sentential anaphora）**，记录 `resolution='intra_sentential'` 且**不发阻断澄清**！<br>4. **统一 `depth`、`complexity` 与 `scope_contract`**：调用 `build_scope_contract` 生成 `result['scope_contract']`，令 `slots['depth'] = scope_contract.effective_depth`，`complexity['level']` 与 `research_limits` 共用同一判定。<br>5. **修复 `freeze_data_policy` 顺序（INT-11）**：先填充 `query_rewriting['scale_terms']`（当 `options.data_policy.input_class == 'public'`），再调用 `freeze_data_policy`，确保 `approved_search_query_ids` 包含全部已批准变体。<br>6. **结构化澄清与 `ready` 计算**：所有澄清采用 `ClarificationItem` 格式，`ready = not any(c.get('blocking', True) for c in result['clarifications'])`；对象属性规模 `needs_definition` 写入 `blocking=False` 澄清项带一键选项（`"按来源披露口径直接研究"` 等）。 |
| **INT-06** | `app/delivery_intent.py`<br>`app/research_learning.py` | 1. **重构 `delivery_intent.py` 子句级解析**：<br>   - 扩充 `_TOKEN`：`short` 增加 `精简版|简化版|简要版|极简版|摘要版|一页纸|不要太长|简明(?:说明|版)?|brief(?:\s+summary|\s+overview)?|concise(?:\s+summary|\s+report)?|quick\s+(?:summary|overview|brief)|executive\s+summary`；`long` 增加 `详尽版|完整版|深度长文|detailed\s+report|comprehensive\s+report|in[- ]depth\s+report`。<br>   - 扩充 `_COMMAND` 英文动词增加 `output|return|format|render|produce|create|make`；允许动词与目标 token 之间存在最多 18 字符的非标点修饰语（如 `写一份关于RAG的精简报告`、`输出一份精简版PDF报告`）。<br>   - 修复 `以/用 + 并列格式 + 格式输出`（INT-06 核心 bug）：对同一子句内由 `和/与/及/、/,/and/+` 连接的格式序列做**整组后缀前瞻（lookahead）**，只要组尾命中 `_POSTFIX`（`格式输出/导出/交付`），整组 `['markdown', 'pdf']` 全部采纳！<br>2. **修复 `resolve_research_delivery` 默认值覆盖陷阱**（`app/research_learning.py:293`）：当 `delivery_explicit_fields is None` 时，仅把**值不等于模型默认值**的字段计入 `manual`（例如 API 传 `output_length='medium'` 默认值时不锁死，仍允许 query 中的 `"精简版"` 生效；传 `output_length='short'` 或 `formats=['pdf']` 则视为显式手动优先）。同时在 `researchSetup.ts:140` 保留 restart 场景的显式字段追踪。 |
| **INT-10, INT-18** | `app/research_limits.py`<br>`app/api/research.py` | 1. `recommend_limits(payload, *, scope_contract=None)`：接受已冻结 `scope_contract`（若未传则内部调用 `build_scope_contract` 单一事实源），修复 `_LONG_RESEARCH`（覆盖 `深度全景/大规模全量/系统梳理/exhaustive`），并依据 `scope_contract.tier`、`max_sources`、`target_works` 精确估算预算：`pilot` 档不触发 12/24 源重型 `workload` 膨胀，建议值稳定在 `36k–60k tok / 8–12 calls / 5 min`。<br>2. 在 `app/api/research.py`：调整 `_prepare_query_understanding` 执行顺序——先做 `interpret_query`（含 `scope_contract` 与可选 `refine_intent_with_llm`），再将冻结 `scope_contract` 传给 `recommend_limits`，彻底消除 `/understanding` 与 `/budget/recommendation` 自相矛盾。<br>3. `ResearchResponse` 新增可选向后兼容字段 `scope_contract: dict[str, Any] | None = None` 与 `parser_meta: dict[str, Any] | None = None`。 |
| **INT-12, INT-17** | `app/research_judgments.py`<br>`app/discovery_handoff.py`<br>`app/query_rewriting.py`<br>`app/planning_control.py`<br>`app/agents/planner.py`<br>`app/graph/compiler.py` | 1. `research_judgments.freeze_strategy`：接收 `scope_contract`，直接设置 `source_followup.max_sources = scope_contract['max_sources']`、`initial_search_limit = scope_contract['initial_search_limit']`、`max_depth = scope_contract['max_discovery_depth']`、`target_works = scope_contract['target_works']`、`investigation` 使用修正后的 `classify_investigation`。<br>2. `discovery_handoff.py`：`extend_reads` 尊重 `policy['max_sources']`（不再写死下限 12，支持 `pilot` 的 3-6 源上限！）及 `target_works` 早停；`anchor_plan` 仅对 `investigation == 'academic_organization'` 注入学术三联检索，且遵守 `initial_search_limit`（`pilot` 最多 2 条）；`discovery_queries` 优先使用 `scope_contract['english_academic_query']` 补足 7 词词典 `_PAPER_TERMS` 的跨领域短板。<br>3. `query_rewriting.search_route`：读取 `scope_contract` 收敛 `variant_limit`（`pilot=1`）与 `top_k`（`pilot=5`）；对比实体超 2 个时轮转纳入关键实体而非固定丢弃 `names[2:]`。<br>4. `planning_control.py`：`tool_query_context` 透传 `scope_contract` 只读摘要；`iteration_decision` 在用户未显式覆盖 `max_replans` 时以 `min(limit, scope_contract['max_replans_cap'])` 收敛补证轮次。<br>5. `agents/planner.py`：修正 `SYSTEM_PROMPT:140` 违规 `browser` 示例（改为真实 URL 或 `search`）及 `_fallback_dag:532`；在 `USER_TEMPLATE` 中显式注入 `Execution Scope Envelope`（档位、目标节点数区间、源数上限、目标篇数、视角上限、是否单轮）。 |
| **INT-13, INT-14** | `app/question_quality.py`<br>`app/research_perspectives.py`<br>`app/api/research_methods.py` | 1. `question_quality.py`：新增轻量事前评估 `assess_question_quality(query, understanding)`（返回清晰度分 `0..1`、已覆盖维度、缺失关键维度，供 UI 提示而非强阻断）；修复事后 `question_quality(state)` 通用任务读取 `slots.modules`/`perspectives`、采用规范化段落匹配、保留实际 `citations` 整数数组。<br>2. `research_perspectives.py`：新增 `perspective_limits(state)` 从 `scope_contract` 读取 `(max_perspectives, followup_limit)`；修改 `perspective_replan_hints` 纳入 `method_workflow['perspective_guidance']`；卡片校验改为按 `retained_version_id` / 内容摘要比对而非易变整字典 `identity(sources[key])`；在 `app/api/research_methods.py` 暴露 `POST /{session_id}/perspectives/guidance` 闭环端点。 |
| **INT-15** | `app/semantic_intent.py` *(新增)* | 实现轻量化混合语义解析器（≤180 行）：确定性置信度评估 + 歧义触发器检测 + 单次 Schema-Constrained JSON LLM 消歧 + 权限/数据分级守卫 + 无损确定性回退。 |
| **INT-16** | `app/research_scope.py` | 放宽 `unit_kind='department'` 允许归属 `company` 与 `laboratory`；`OrganizationType` 扩展支持 `institute`（向后兼容默认集合）；将 `validate_references` 中 `output_ids` 改为 `set` 消除 O(N·M)；`OrganizationResearchScope` 增加可选 `sample_cap: int | None = Field(default=None, ge=1, le=500)`。 |

---

### 5.4 前端 API / UI Payload 契约（面向 `card-deck-ui` 与 `cindy-ui` 协作接口）

为支持 `card-deck-ui` 在 Phase 2 实现**清晰的一键规模/范围控制卡片**与**可交互澄清提示**，同时保证 100% 向后兼容现有前端组件，后端 API 契约扩展如下：

#### (1) `POST /api/v1/research/understanding` 响应新增字段

除顶层新增 `scope_contract`、`parser_meta` 外，为与 `card-deck-ui` 的 `ResearchScale.tsx` / `ResearchScopeRibbon` 保持 100% 前向兼容与零适配成本，同时在 `slots.scale` 上镜像以下 5 个可选只读投影字段（当检测到执行规模或样本约束时始终输出 `slots.scale`，即使无对象指标）：

```typescript
// slots.scale 向后兼容扩展字段（同步自 scope_contract，对齐 card-deck-ui #9）
export interface ResearchScaleExtension {
  scope_tier?: 'pilot' | 'standard' | 'comprehensive'
  target_source_cap?: number        // 等同 scope_contract.max_sources
  recommended_rounds?: number       // 等同 scope_contract.max_replans_cap + 1
  inferred_signals?: string[]       // 等同 scope_contract.tier_signals
  confidence?: number               // 等同 scope_contract.tier_confidence
}
```

```typescript
export interface ExecutionScopeContract {
  schema_version: 'adrs-scope-contract-v1'
  tier: 'pilot' | 'standard' | 'comprehensive'
  tier_source: 'explicit_option' | 'query_deterministic' | 'query_llm_parser' | 'preference' | 'default'
  tier_confidence: number // 0.0 - 1.0
  tier_signals: string[]  // 如 ["小范围", "只看3-5篇代表论文"]
  effective_depth: 'brief' | 'standard' | 'deep'
  effective_output_length: 'short' | 'medium' | 'long'
  max_sources: number     // 如 pilot=5, standard=12, comprehensive=24
  target_works: {
    min_works: number | null
    max_works: number | null
    approximate: boolean
    raw: string
  } | null
  initial_search_limit: number
  max_query_variants: number
  search_top_k: number
  max_discovery_depth: number
  target_plan_nodes: [number, number]
  max_replans_cap: number
  recommended_autonomy: 'single_pass' | 'bounded'
  max_perspectives: number
  followup_limit: number
  word_budget_hint: number | null
  english_academic_query: string | null
}

export interface ClarificationItem {
  id: string
  message: string
  blocking: boolean
  category: 'conflict' | 'scope_ambiguity' | 'reference_ambiguity' | 'permission_limit' | 'delivery_conflict' | 'subject_scale'
  target_field?: string | null
  candidate_ids?: string[]
  suggested_options?: Array<{
    option_id: string
    label: string
    patch: Record<string, unknown> // 如 { "query_options": { "scope_tier": "pilot", "target_source_cap": 5 } }
  }>
  default_option_id?: string | null
}

export interface ParserMeta {
  mode: 'deterministic' | 'hybrid_llm' | 'deterministic_fallback'
  confidence: number
  ambiguity_triggers: string[]
  llm_calls: number
  latency_ms: number
}
```

#### (2) `POST /api/v1/research` 请求与响应新增字段

- **请求 (`ResearchRequest.query_options`)**：可选 `scope_tier?: 'auto' | 'pilot' | 'standard' | 'comprehensive'`、`target_source_cap?: number`、`target_work_count?: number`、`use_semantic_parser?: boolean`。
- **响应 (`ResearchResponse`)**：新增可选 `scope_contract?: ExecutionScopeContract` 与 `parser_meta?: ParserMeta`，便于前端在任务刚创建即渲染范围徽章（如 `小范围摸底 · 上限 5 源 / 3-5 篇 · 单轮 · 简短报告`）。

#### (3) 与其他专项 Agent 的跨模块契约对接点

- **`@card-deck-ui`**：消费 `understanding.scope_contract`、`understanding.clarifications[].suggested_options`、`understanding.parser_meta`；前端一键切换 `小范围摸底 (pilot)` / `标准研究 (standard)` / `深度全景 (comprehensive)` 只需更新 `query_options.scope_tier`（并可选填 `target_source_cap`），即可触发 `/understanding` 与 `/budget/recommendation` 联动刷新。
- **`@workflow-aci`**：`planning_control.iteration_decision` 与 `graph/compiler.py` 尊重 `scope_contract.max_replans_cap` / `recommended_autonomy` 与 `budget` 一致性；`guardrails/policy.py` 的 `browser` 授权修复与 A2AB 审批/工具白名单完全兼容。
- **`@retrieval-synth`**：`discovery_handoff.extend_reads`、`query_rewriting.search_route` 与 `report_planning.build_writing_plan` 消费 `scope_contract` 的 `max_sources`、`target_works`、`search_top_k`、`english_academic_query` 与 `word_budget_hint`。
- **`@security-a2ab`**：`semantic_intent.py` 的 LLM 路径严格受 `data_governance.provider_request` 数据分级上限管控，输入包裹 `untrusted_context`，输出 Pydantic `extra='forbid'`，严格只读顾问（不触碰权限、允许工具、来源域白名单或预算硬顶）；同时修复 `INT-11` 的 `freeze_data_policy` 顺序漏洞。

---

## 6. Phase-2 实施计划与非回归验证方案

### 6.1 Phase-2 实施步骤（按依赖拓扑分 4 批落地）

1. **Batch 1 — 核心解析基座（纯函数层）**：
   - 修改 `app/query_scale.py`（三轴规模解析 + `ExecutionScopeContract` + 量词过滤 + 英文后置界限）。
   - 修改 `app/query_targets.py`（剥离口语/规模前缀 + 中英机构/概念实体提示 + `classify_investigation`）。
   - 修改 `app/delivery_intent.py`（子句并列后缀前瞻 + 中置修饰容忍 + 完整中英格式/篇幅词表）。
   - 修改 `app/guardrails/policy.py`（修复 `<30` 字中文查询静默丢失 `browser` + 补全中英研究动词）。
   - 修改 `app/research_scope.py`（企业/实验室 `department` 放宽、`set` 校验优化、`sample_cap`）。
2. **Batch 2 — 统一解释与混合语义层**：
   - 新增 `app/semantic_intent.py`（确定性置信度 + 可选受控单次 JSON LLM 消歧 + 无损回退）。
   - 修改 `app/query_understanding.py`（整合三轴 `scope_contract`、修复 `什么是`/时间窗口 `至今`/`近N月`/`Q1-Q4`/句内指代误阻断/`freeze_data_policy` 顺序/结构化 `blocking` 澄清）。
   - 修改 `app/research_learning.py`（修复 `resolve_research_delivery` 在 `delivery_explicit_fields is None` 时的默认值误覆盖）。
   - 修改 `app/question_quality.py`（事前问题质量评估 + 修复通用任务事后映射与引文保留）。
3. **Batch 3 — 下游执行与规划交接闭环**：
   - 修改 `app/research_limits.py`（统一消费 `scope_contract`，修复 `_LONG_RESEARCH`，消除 `pilot` 预算膨胀）。
   - 修改 `app/research_judgments.py`、`app/discovery_handoff.py`、`app/query_rewriting.py`（全面落地 `max_sources`、`target_works`、`initial_search_limit`、`search_top_k`、`english_academic_query` 与商业/学术分流）。
   - 修改 `app/planning_control.py`、`app/agents/planner.py`、`app/research_perspectives.py`、`app/graph/compiler.py`（修复矛盾 `browser` 示例、向 Planner 注入规模包络、动态缩放视角/追问上限、打通 `perspective_guidance` 到重规划）。
4. **Batch 4 — API 契约整合**：
   - 修改 `app/api/research.py`、`app/api/research_methods.py`（调整 `_prepare_query_understanding` 先解释后算预算顺序、暴露 `scope_contract`/`parser_meta`/结构化澄清、新增 `POST /{session_id}/perspectives/guidance`）。

### 6.2 非回归验证方案（严格遵守“零 pytest / 零 vitest”铁律）

> **硬性约束**：不新增、不修改、不执行任何 `pytest` 或 `vitest` 回归测试文件或命令。

Phase 2 完成后，仅通过以下**语法编译 + 最小行为契约实测**验证真实契约：

1. **字节码语法校验（`py_compile`）**：
   ```powershell
   .venv\Scripts\python.exe -m py_compile app/query_scale.py app/query_targets.py app/delivery_intent.py app/semantic_intent.py app/query_understanding.py app/query_rewriting.py app/question_quality.py app/research_scope.py app/planning_control.py app/research_perspectives.py app/agents/planner.py app/guardrails/policy.py app/research_limits.py app/research_judgments.py app/discovery_handoff.py app/research_learning.py app/api/research.py app/api/research_methods.py app/graph/compiler.py
   ```
2. **最小行为契约即时校验脚本（一次性命令行 `-c` 执行，不落盘为测试文件）**：
   - 覆盖全部 12 组代表性中英文核心用例：
     - `帮我小范围调研一下大模型推理优化的最新进展` → 断言 `scope_contract.tier == 'pilot'`、`effective_depth == 'brief'`、`max_sources <= 5`、`max_replans_cap == 0`、`'browser' in decision.enabled_tools`、`ready == True`。
     - `先小规模摸底一下清华大学的LLM推理研究，只看3-5篇代表论文` → 断言 `entities == ['清华大学']`、`scope_contract.tier == 'pilot'`、`target_works == (3, 5)`、`max_sources <= 5`、无“人数或营收”误报、`recommend_limits.recommended.max_tool_calls <= 16`。
     - `初步调研量子计算在药物发现中的应用，给个精简版就行` → 断言 `tier == 'pilot'`、`output_length == 'short'`、`'browser' in enabled_tools`。
     - `大规模全量梳理2024-2025年具身智能领域的关键论文和开源框架` → 断言 `tier == 'comprehensive'`、`effective_depth == 'deep'`、`max_sources == 24`、无“人数或营收”误报。
     - `深度全景调研AI Agent框架：LangGraph vs CrewAI vs AutoGen` → 断言 `tier == 'comprehensive'`、`effective_depth == 'deep'`、`query_type == 'comparison'`、`recommend_limits.complexity == 'complex'`。
     - `How does FlashAttention work and why is it faster than standard attention?` 与 `比较Transformer和Mamba架构，分析它们在长上下文中的表现` → 断言 `ready == True`（不再 409 误阻断）。
     - `调研RAG技术，用Markdown和PDF格式输出，不要太长` 与 `Do a small-scale quick survey of RAG rerankers, 5 papers max, brief summary in PDF` → 断言 `formats == ['markdown', 'pdf']` / `['pdf']`、`output_length == 'short'`、`target_works.max_works == 5`。
     - `调研2025年至今的开源多模态大模型进展`（ref=`2026-04-15`）→ 断言 `time_window == ('2025-01-01', '2026-04-15')`；`近6个月` → 有效 6 个月窗口；`2026年Q1` → `2026-01-01..2026-03-31`。
     - `帮我写一份关于RAG的精简报告` → 断言 `slots.scale` 不含 `样本量=1` 误报。
     - `什么是Speculative Decoding？请用1000字以内简明说明` → 断言 `query_type == 'fact'`、`word_budget_hint == 1000`。
     - **输入拒绝与安全边界契约**：验证非法日期/倒置窗口/越权实体仍 `blocking=True`；验证 `semantic_intent` 降级路径在无模型或 `confidential` 数据分级下零外传、返回合法确定性契约；验证 `freeze_data_policy` 批准的查询集合覆盖所有 `search_route` 变体。
3. **契约完整性与静态一致性审阅**：核对 `OpenAPI` 模型序列化（`ResearchRequest.model_json_schema()`、`ExecutionScopeContract.model_json_schema()`）与 `card-deck-ui` TypeScript 类型定义逐字段一致。
