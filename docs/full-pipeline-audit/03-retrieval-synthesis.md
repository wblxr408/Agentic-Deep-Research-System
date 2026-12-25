# ADRS 全链路深度审计与演进设计：检索、RAG、证据核验与报告合成 (`03-retrieval-synthesis`)

> **适用范围**：混合检索 / 重排 / 融合、多源学术与网页采集、PDF 解析与分块、阅读上下文装配与证据充分性判断、论断级核验与事实修复、引用规范化与参考文献治理、长报告编排 / 润色、图表管线与多格式导出（Markdown / HTML / PDF / PPTX / LaTeX）。  
> **审计基线**：遵循 [AGENTS.md](../../AGENTS.md)、[ADRS 核心思想](../DESIGN_PRINCIPLES.md)（最小结构、对外透明、ACI 契约化、零无依据抽象）与 [报告写作原则](../REPORT_WRITING_GUIDE.md)（纯净正文、主文/附录分离、核心论断核验边界）。  
> **硬性约束**：Phase 1 仅审计与设计，不改生产代码；全周期**严禁**新增、修改或执行 `pytest` / `vitest` 等回归测试。

---

## 1. 执行摘要与端到端质量诊断

本次审计覆盖 `app/rag/`、`app/channels/`、`app/agents/{rag,analyst,report}.py` 以及检索融合、文档解析、证据挑选、论断核验、长文合成、图表渲染与多格式导出共 **52 个核心模块**，并结合递归调用扫描验证死代码与断链路径。

共识别 **20 项明确缺陷**（**8 项 P0**、**10 项 P1**、**2 项 P2**）。这些缺陷并非孤立 Bug，而是沿着 ADRS 研究生产链条形成逐级放大的**质量衰减漏斗**：

```mermaid
flowchart LR
    A["1. 学术/网页采集<br/>RET-06(P0), RET-07(P1)<br/>17词条高校窄门+新闻RSS兜底"] --> B["2. PDF解析与分块<br/>RET-08(P1)<br/>bbox=None图注断链+零标题+400字碎片"]
    B --> C["3. 混合检索与融合<br/>RET-01/02(P0), RET-03/04/05(P1)<br/>bm25s崩溃+密检索默认失效+MMR失衡"]
    C --> D["4. 阅读打包与充分性<br/>RET-09(P0), RET-10(P1)<br/>10KB/36KB饥饿+无CRAG充分性门控"]
    D --> E["5. 论断核验与修复<br/>RET-11(P0), RET-12/13(P1)<br/>跨语言漏检+900字窗口+长文零修复"]
    E --> F["6. 写作润色与导出<br/>RET-14/15/16(P0), RET-17/18(P1)<br/>editorial崩溃+反斜杠毁格式+图表断链"]
```

**四个决定报告最终上限的核心断层**：
1. **源头与阅读双饥饿**：非“中国高校 + 17 个固定词条”的查询无法触发 OpenAlex（`RET-06`），普通中文科研查询退化为新闻 RSS；同时标准分析上下文硬上限 `10 KB`、深度模式 `36 KB`（`RET-09`），导致模型连 5 篇完整论文的核心实验段都读不完。
2. **检索精度与稳定性缺口**：默认关闭稠密检索与重排，且内置过时模型 ID 与强制 40 位 commit SHA 导致一键开启即报错（`RET-02`）；`bm25s` 兜底路径因缺键直接 `KeyError` 吞掉整步检索结果（`RET-01`）；融合分母计入空通道导致 MMR 过度惩罚相关度，重排后又彻底抹除多样性（`RET-03`/`RET-04`）。
3. **核验假阴性与修复断路**：中文论断引用英文论文时跨语言检索默认关闭，仅内置 5 个 LLM 服务术语别名，配合每源 900 字窄窗口造成大量真实论断被误判为 `unverifiable`（`RET-11`）；同时普通报告与长报告在核验后完全没有修复路径（`RET-12`），且 8 个 `IMP-*` 增强模块和引用规范化函数在主链路中处于未接线状态（`RET-13`）。
4. **交付版式与图表管线全线受损**：`report_prose` 反斜杠转义几乎所有 Markdown 标点并破坏 `KV\-cache`、`3\.2×` 等技术词汇，`report_publication._inline` 剥离全部加粗/代码/列表/引用块（`RET-15`）；新建的 6 类科学图表在 `research_delivery`、`report_layout_binding`、`report_pdf_renderer` 与 `report_publication` 四处连续断链或崩溃（`RET-16`）；`report_editorial.py:73` 恢复分支存在必然触发的 `NoneType` 崩溃（`RET-14`）。

---

## 2. 缺陷清单（Defect Inventory Table）

| ID | 级别 | 子系统 | 精确位置 (`file:line`) | 具体失败案例（Concrete Failure Case） | 根因分析（Root Cause） | 对证据与报告质量的影响 |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| **RET-01** | **P0** | 混合检索 | `app/agents/rag.py:396-402,620-624,745-749` | 当 `scoped_bm25` 返回空集、触发 `bm25s` 兜底时，检索整步崩溃并返回 `[]`，已命中的 `fts`/`literal` 结果全部丢失。 | 兜底构造的 `bm25_rows` 仅附带 `bm25_score` 与 `bm25_backend='bm25s'`，缺少 `lexical_scope_documents`、`lexical_average_length`、`lexical_partial_documents` 键；L622 直接下标访问触发 `KeyError`，被 L745 宽泛异常捕获后丢弃整步产出。 | 本地知识库检索在高频触发兜底路径时静默归零，报告丢失用户上传的核心本地资料。 |
| **RET-02** | **P0** | 稠密向量与配置 | `app/config.py:76-78,93-96`<br>`app/retrieval_features.py:97-100`<br>`app/rag/embedder.py:39-40,64-74,111,128-130` | 默认关闭稠密检索与重排；一旦开启 `enable_dense_retrieval=True`，即因默认模型 `BAAI/bge-zh-qwen2-int8`（非标准仓库 ID）且 `embed_revision=None` 直接失败。中文查询还因 `len(text)//4` 估算失真（偏差 2–3×）及缺少非对称 query 指令前缀降低召回。 | `dense_configuration()` 强制校验 40 位 hex commit SHA 才放行；`Embedder.embed()` 与 `embed_batch()` 共用同一无指令编码；`embed_batch()` 在 L111 为了覆盖率遥测额外对全部文档做一次 `truncation=False` 二次分词。 | 生产默认退化为纯字面/FTS 检索，跨词与跨语言语义召回缺失；启用后即配置崩溃且双倍 CPU 开销。 |
| **RET-03** | **P1** | 重排与多样性 | `app/rag/reranker.py:34,40-55,97`<br>`app/agents/rag.py:497,503-504,577-580,740` | 长段落证据（1500–4000 token）送入原生支持 8192 token 的 `BAAI/bge-reranker-v2-m3` 时在 512 token 处被静默截断，末尾实验数据不参与打分；并发请求触发模型重复加载；同一篇论文的 5 个近重复分块霸占 Top-5。 | `reranker.py:97` 硬编码 `max_length=512`；懒加载无线程锁且忽略 `settings.rag.rerank_device`；`rag.py:579` 纯按 `(-rerank_score, doc_id)` 排序，彻底推翻 `fuse_candidates` 算出的 MMR 多样性；L503–504 另算一套 O(N²) `rrf_scores` 写入 `RAGResult.rrf_score`，与 `fusion_scores` 语义割裂。 | 高价值长段落尾部指标被漏判，多源研究退化为单一论文重复切片，并发冷启动 OOM 风险。 |
| **RET-04** | **P1** | 融合算法与中文词法 | `app/candidate_fusion.py:59,89-106,124,134-137,153-167`<br>`app/rag/retriever.py:16-21,43-44` | 仅有 2 条通道有结果而其余通道为空时，所有文档 `fusion_score` 被压缩至 `~0.25`，MMR 项 `0.85*0.25 - 0.15*redundancy` 过度放大冗余惩罚，导致相关文档掉出 Top-K；中文“大语言模型推理优化”被按单字切分，匹配大量无关“大/模/理”文档。 | `candidate_fusion.py:134-137` 将空/失败通道的权重计入 `total_weight` 分母；L106 `setdefault` 丢弃后到通道更丰富的元数据；L124 单命中 `min_max` 惩罚为 `0.5`；L157 检测出 `>=0.92` 近重复组却 `automatic_removal=False`；`retriever.py:16-21` `_BM25_TOKEN_RE` 仅切 CJK 单字且每次调用重建 BM25 索引。 | 混合检索融合权重失真、中文技术术语精确率大幅下降、近重复段落挤占有限阅读名额。 |
| **RET-05** | **P1** | 高级检索策略 (RAPTOR/LATS/Search-R1/Self-RAG) | `app/rag/raptor.py:112,189-200,213,231-241`<br>`app/lats_search.py:25,179`<br>`app/native_research.py:38,80-82,205`<br>`app/search_r1.py:149-163` | (1) RAPTOR 摘要超过 1200 字直接硬崩溃，且检索时 1 个簇即可吃满全部 `top_k=12`；(2) LATS 面对无关长 PDF 反而给出 `1.0` 满分奖励；(3) Search-R1/Self-RAG 在 OpenAI/Anthropic/DeepSeek 标准 Chat API 下完全无法运行，且 Self-RAG 仅截取每篇前 1800 字（封面/作者页）。 | RAPTOR 按固定字数硬切无重叠、串行建树并每节点 `deepcopy` 落盘、每次查询重算全库 SHA-256、贪心展开叶节点；LATS 默认 `semantic_value_weight=0.0`，UCT 仅计全文/文档数量；Search-R1 与 Self-RAG 绑定 vLLM 专用 `/v1/completions` 与 `extra_body(include_stop_str_in_output/logprob_token_ids)` 及 40 位 SHA。 | 四条高级检索路线在常规云端模型与真实多文档场景下要么不可用，要么偏向低质批量文档。 |
| **RET-06** | **P0** | 多源学术采集 | `app/channels/openalex.py:16-57,156-192`<br>`app/channels/public_search.py:91-112,132-189` | 查询“LLM KV cache quantization survey 2024-2025”、“多智能体协作安全最新研究”或“清北复交大模型论文对比”时，OpenAlex 返回 **0 条**；非高校中文科研查询仅路由至 `bing-rss`、`google-news-rss`、`duckduckgo` 新闻源；即使命中 OpenAlex/Crossref，也缺少摘要、会议/期刊名与被引数。 | `openalex.py:16-57` 写死“单所中国高校开头 + 17 项 `_TOPICS` 精确匹配 + 论文/学术成果结尾”三重硬门控，且 L170–171 仅查 `title.search`、不取 `abstract_inverted_index`/`cited_by_count`/`primary_location`/`topics`，L164 遇同名机构直接丢弃；`public_search.py:107-111` 缺乏通用学术检索路由，Crossref 仅查标题且无年份窗口时不返回发表年份。 | 科研类深度研究缺乏一手学术文献覆盖，大量降级为二手新闻通稿与博客，报告学术深度严重不足。 |
| **RET-07** | **P1** | 论文全文补采 | `app/public_work_supplement.py:16-30,39-48,102-112` | 无版本号 arXiv 链接（`arxiv.org/abs/2501.12345`）以及 ACL Anthology、OpenReview、PMLR、USENIX、PMC、bioRxiv 等开放获取论文 PDF 全部被跳过，只能停留在几十词元数据层面。 | URL 匹配正则强制要求 arXiv 带 `v\d+` 版本后缀，且白名单仅支持 arXiv 域名，未读取 OpenAlex `best_oa_location.pdf_url` 或已验证的合法学术 OA PDF 链接。 | 绝大部分非 arXiv 顶会顶刊论文无法进入全文阅读与实验指标抽取阶段，导致“只见题目不见方法/数据”。 |
| **RET-08** | **P1** | PDF 解析与分块 | `app/document_pdf.py:109-121,156,168-182`<br>`app/document_structure.py:101-118`<br>`app/evidence_chunks.py:63,113,151` | PDF 中所有图表均显示 `unlinked_requires_review`（图注关联率 0%）；所有 PDF 无章节标题结构；表格单元格被拆碎并重复追加到正文流末尾；400 字默认分块把实验结果与硬件配置切成两半，且中文 `；！？` 和 Markdown 表格/公式被拦腰斩断。 | `document_pdf.py:120` 把整页文本塞入单个 `bbox=None` 的 `paragraph` 块，导致 L176–177 `if not caption_box: continue` 使图注关联 100% 成为死代码，且从不产出 `kind='heading'`；L156 把表格单元逐个以 `table_cell` 追加进线性文本流；`evidence_chunks.py:63,113` 默认 `size=400` 且分隔符缺失中文标点与结构保护。 | 多栏学术论文结构信息丧失、表格文本污染噪声、原文插图无法绑定图注，检索分块语义破碎。 |
| **RET-09** | **P0** | 阅读上下文装配与分析 | `app/agents/analyst.py:1015-1017,1052`<br>`app/research_context.py:503-513,524,676-681` | 标准研究模式下，即使已抓取 20 篇 PDF，传给 `AnalystAgent` 的总阅读量仍被硬截在 `10 KB`（约 2.5K tokens，不足 128K 窗口的 2%）；且未开启 JSON mode 频繁触发解析回退丢失结构化 `findings`/`data_points`/`conflicts`/`gaps`。深度模式 `36 KB` 仅够 ~5 源，且短摘要浪费的固定配额不回流给全文论文；中文标题无法识别，非 LLM 服务的计算机论文也被强行按 `TTFT/TPOT/SLO` 打分。 | `analyst.py:1015-1017` 硬编码 `max_bytes=10000`（标准）/ `36000`（深度），L1052 省略 `response_format={'type':'json_object'}`；`research_context.py:676-681` 按 `allowance//7000` 均分且未再分配剩余字节；L503 仅匹配 `[A-Za-z]+` 章节头；L512/524 把 LLM-serving 关键词注入所有 CS 查询。 | 深度研究出现严重“阅读饥饿”：分析阶段遗漏大量已抓取证据，结构化数据点与冲突发现频繁丢失。 |
| **RET-10** | **P1** | 证据排序与充分性门控 | `app/evidence_selection.py:12,44-50,70-81`<br>`app/jev_decisions.py:250,263,276` | 长而空洞的中文营销网页因字数长、高频出现通用二元组而排在精炼顶会论文之前；非 OpenAlex 来源的纯元数据条目未被标为 `discovery_only`；当检索结果全部跑偏或证据明显不足时，系统无自检纠正机制直接进入写作导致编造/空洞。 | `evidence_selection.py:44-81` `source_priority` 采用无停用词、无长度归一、无权威度/时效加权的原始 CJK 二元组计数；L12 仅在存在 OpenAlex 记录时才标记 `discovery_only`；全链路缺少轻量 CRAG 证据相关性与充分性分级门控（`jev_decisions.py` 的筛选函数亦未接线）。 | 优质一手文献被低质长网页挤出上下文，证据不足时无法触发有界改写重检。 |
| **RET-11** | **P0** | 论断级证据核验 | `app/claim_verification.py:265-268,356-430,685,903-907,972` | 中文报告引用英文顶会论文（非 LLM 服务领域，如医学、金融、机器人、安全）时，核验器检索出的英文片段与中文论断几乎无词面交集，导致大量完全真实的论断被误判为 `unverifiable`；单篇 80 KB 论文仅取 2×900 字窗口（摘要占 1 槽，只剩 1 个 900 字局部窗），跨节实验条件与结果无法同框核对。 | `cross_language_retrieval` 在 L685 默认为 `False`；`_audit_search_text`（L265–268）仅硬编码 5 个 LLM 服务中英词条；即使开启跨语言检索，L907 预算也锁死在 `min(1800, budget//10)` 仅覆盖约 10 条论断；L368 纯词法滑动窗口缺乏稠密/轻量 NLI 初筛。 | 真实高价值论断被大面积误杀或标为不可核验，迫使后续修稿删除正确数据或输出过度保守空话。 |
| **RET-12** | **P1** | 论断拆解与事实修复 | `app/claim_verification.py:184-232,1263-1275,1471`<br>`app/agents/report.py:712-719`<br>`app/publication_revision.py:36-48,65` | (1) Markdown 表格行被剥离表头独立拆解，分号并列对比句被切碎丢失主语条件；(2) 百条论断批量打包耗时呈平方增长；(3) 普通报告与全部 `long_form` 报告在核验发现错误后**零修复**直接输出；(4) `publication_revision` 拒绝任何增删论断或纠正错位引用编号的修正。 | `extract_claims`（L184/200）未将表头注入行级上下文且硬按 `；/;` 切分；L1263–1275 循环内每次重算全量 `batch_request([*batch, row])` 造成 O(N²·B) 复杂度；`report.py:712` 条件限定 `leads and not module_mode and not long_form` 跳过普通与长报告修复；`publication_revision.py:36-48,65` 跳过无引用/无效引用并锁死论断数与原 citation ID。 | 核验误报、性能卡顿，且绝大多数报告模式无法闭环修复事实或错位引用错误。 |
| **RET-13** | **P1** | 管线断链与死代码 | `app/claim_verification.py:165`<br>`app/research_delivery.py:147`<br>`app/claim_scope_windows.py:11`<br>`app/claim_scope_dependencies.py:804`<br>`app/report_content_units.py:153`<br>`app/report_document_review.py:18`<br>`app/report_timeline.py:110` | 模型输出标准 `[1]` 格式而非 `[citation:1]` 时，`research_delivery.py:147` 仅匹配 `\[citation:(\d+)\]`，漏检全部 `[N]` 引用，导致引用列表、图表关联与阅读视图残缺；同时 8 个已编写的 `IMP-*` 质量增强函数全仓调用数为 `0`。 | `canonicalize_report_citations` 仅在 `openminion_research.py` 调用，未接入 `agents/report.py` 与 `research_delivery.py`；`partition_oversized_contexts`、`merge_synonymous_claim_ownership`、`align_rewritten_paragraphs`、`assess_criterion_internal_progress`、`build_multi_event_timeline` 及 `jev_decisions.py:250,263,276` 从未被编排器调用。 | 交付层静默丢失合法引用；大量已投入的核验与时间线能力悬空，维护负担与行为漂移并存。 |
| **RET-14** | **P0** | 编审恢复崩溃 | `app/report_editorial.py:58,63-73` | 当编审规划从 `retained_requests` 凭据恢复而原始 `retained` 为 `None` 时，L73 执行 `response = retained['raw_response']` 直接抛出 `TypeError: 'NoneType' object is not subscriptable`，中断整个报告生成。 | 恢复逻辑在 L64–67 将恢复结果写入局部变量 `saved`，但 L73 误读取入参 `retained` 而非 `saved`。（另 L58 提示词存在拼写错误 `at most20`。） | 长报告断点续传/恢复阶段发生不可逆崩溃，浪费已完成的前序检索与写作预算。 |
| **RET-15** | **P0** | 正文排版与语言契约 | `app/organization_purpose.py:254-258`<br>`app/long_report.py:92-110,168,177-202,219,318`<br>`app/report_publication.py:50-55,97-103`<br>`app/report_offline.py:45-49,52,116`<br>`app/agents/report.py:254-259,279` | (1) 模块化报告正文中 `KV-cache`、`3.2×`、`(A100)` 被渲染为 `KV\-cache`、`3\.2×`、`\(A100\)`，且彻底禁止加粗、行内代码、列表与引用块；(2) 长报告禁止句内引用、强行把所有引用堆在段尾、1 字符空白差异即整批失败无重试；(3) 离线 HTML/PPTX/LaTeX 剥离所有加粗/斜体/代码并把列表拍平成 `•` 普通段；(4) 英文查询下 `report.py` 注入中文提示、输出中文标题/表格头/HTML 导航。 | `report_prose`（L257）暴力反斜杠转义 17 类 Markdown 标点；`long_report._plain()` 禁止换行与行内标记，L168 原文匹配用精确 `str.find`；`report_publication._inline()` 丢弃所有 inline 样式节点、L97–103 把列表转为普通段并忽略 `blockquote`；`report_offline.py:45-49,116` 无内联样式渲染且再次反斜杠转义；`report.py` 混拼英文系统提示与中文写作指令且多处导出硬编码中文 UI 文本。 | 最终报告呈现“无层次纯文本墙 + 乱码反斜杠 + 错位语言 + 句内溯源丢失”，阅读质感与专业度大幅低于一线 Deep Research 产品。 |
| **RET-16** | **P0** | 科学图表全链路断链与崩溃 | `app/research_delivery.py:215-305,396-410`<br>`app/report_layout_binding.py:114-181`<br>`app/report_pdf_renderer.py:109`<br>`app/report_publication.py:175`<br>`app/figure_renderer.py:30-33,226` | 尽管 `figure_renderer.py` 已实现 `experiment_comparison`、`multi_panel`、`heatmap`、`scatter`、`radar` 与 `multi_event_timeline`，但：(1) `research_delivery` 从未构建它们；(2) `report_layout_binding` 在 L161–162 直接 `continue` 静默丢弃；(3) 传入 PDF 渲染器时 L109 抛出 `pdf_plot_kind_unsupported` 崩溃；(4) 传入 `report_publication` 时热力图 L175 读 `column_labels`（渲染器为 `col_labels`）触发 `KeyError`；(5) Linux 容器仅装文泉驿/思源字体时 `figure_renderer.py:32` 直接抛出 `cjk_font_unavailable`。 | 五个图表上下游模块各自维护不一致的图型白名单与字段 Schema，缺少统一图型注册表与字段契约；中文字体探测列表过窄。 | 报告中极具说服力的实验对比图、帕累托散点图、热力图、雷达图与多事件演化轴全部无法展现或直接炸毁导出。 |
| **RET-17** | **P1** | 多格式导出排版与分页缺陷 | `app/report_pdf_renderer.py:29-51,176-178,288,297`<br>`app/report_pptx.py:93,115,141,168,170,175`<br>`app/report_tex.py:30,34,120` | (1) PDF 将列表/代码块/引用块全部压成普通 `<p>`；中文加粗无视觉区分；参考文献超 1 页时出现整页大空白或 ReportLab LayoutError；宽窄悬殊的表格列被强行均分挤压换行；(2) PPTX 6 列表格每格被截断到 ~7 个汉字且硬编码 `Microsoft YaHei` 与中文文案；(3) LaTeX 硬编码中文页眉与“目录”。 | `report_pdf_renderer.py:29-51` 手写极简行解析器忽略列表/代码/引用；L177–178 把 `STSong-Light` 同时注册为 normal 与 bold；L288 对每条 `source-*` 全部设 `keepWithNext=True` 形成无限粘连链；L297 均分列宽且缺内边距/斑马纹；`report_pptx.py:168` 公式 `52/n - 1` 过度截断。 | PDF/PPTX/LaTeX 导出成品版面粗糙、易溢页或文字残缺，无法直接作为对外汇报交付物。 |
| **RET-18** | **P1** | 参考文献治理与统计正则误杀 | `app/agents/report.py:992-1008`<br>`app/research_delivery.py:177`<br>`app/organization_purpose.py:384-386` | (1) 参考文献仅输出 `[i] **title** - url`，缺失作者、年份、会议/期刊、DOI 与来源类型；收录未被正文引用的冗余证据，且跳过 `discovery_only` 后产生 `[1],[3],[7]` 跳号断层；(2) 正文引用外部论文自有综述规模（如“该综述对比了 12 篇论文”）触发 `unbound_sample_aggregate` 导致整段被拒。 | `_build_reference_list` 未消费 `Evidence/Citation` 元数据且不过滤未引用源，也不做“展示连续重编号 + 审计原编号映射”；`bind_statistics`（L384–386）未区分“当前研究样本聚合”与“引文内部陈述的外部数量”。 | 参考文献不具备学术可信度与可读性，跳号令读者困惑；合法的文献综述对比句频繁被统计守卫误杀。 |
| **RET-19** | **P2** | 图表视觉细节、TeX 健壮性与截断边界 | `app/figure_renderer.py:244,286-298`<br>`app/report_tex.py:99`<br>`app/research_delivery.py:430-437` | (1) 热力图深蓝色高值格子配 `#111111` 黑色数字无法辨认；关系图 15+ 节点按固定圆周排布且标签右偏 `(5,5)` 严重重叠裁切；(2) 空块 `Section` 送入 `render_tex` 在 L99 触发 `IndexError`；(3) 长章节页面在 `[:16000]` 处硬切片，截断在表格行或 `[citation:12` 中间。 | `figure_renderer.py:244` 固定文字色未做亮度自适应，L291 未做径向标签偏移/力导向防重叠；`report_tex.py:99` 未判 `if section.blocks and section.blocks[0].rows`；`research_delivery.py:437` 字符级硬切而非段落边界安全截断。 | 图表局部观感欠佳，边缘章节导出存在断链/异常风险。 |
| **RET-20** | **P2** | RAG 评估模型硬编码与 BibTeX 覆盖不全 | `app/rag/evaluation.py:90,169,229`<br>`app/bibliography.py:6` | (1) 在非 OpenAI 路由（如 DeepSeek/Qwen/Anthropic/私有 vLLM）环境下调用 RAG 评估直接报错，因为 `judge_model` 硬编码为 `gpt-4o-mini`；(2) 解析含 `@phdthesis`、`@techreport`、`@incollection`、`@proceedings`、`@online`、`@software` 的标准 BibTeX 文件时记录被静默丢弃。 | `evaluation.py` 未接入 `settings.llm` 模型路由；`bibliography.py:6` 正则仅白名单 4 种条目类型。 | 评估工具在国产/私有模型部署中不可用；学位论文、技术报告、开源软件引用从文献库解析中静默流失。 |

---

## 3. 顶会前沿研究（2024–2026）与成熟开源方案调研

依据 ADRS [核心设计原则](../DESIGN_PRINCIPLES.md)（**最小结构优先、拒绝为框架而框架、保持证据可追溯与预算有界**），下表系统梳理近三年顶会方法与成熟开源项目，并明确**“采用什么 / 为什么不盲目照搬什么”**。

### 3.1 顶会论文方法映射（SIGIR / ACL / EMNLP / NeurIPS / ICLR / NAACL / COLM 2024–2026）

| 研究方向 | 代表工作与出处 | 核心机制 | ADRS 采用策略（Minimal-Structure Adaptation） | 明确不采纳项及原因 |
| :--- | :--- | :--- | :--- | :--- |
| **多模态/多粒度统一检索与混合融合** | **BGE-M3** (Chen et al., *ACL Findings 2024*); **Convex Combination vs. RRF** (Bruch et al., *ACM TOIS / SIGIR 2023–2024*); **ColBERTv2 / PLAID** (Santhanam et al., *NAACL/CIKM 2022–2024*) | 单模型支持 8192 token 多语言稠密 + 词法稀疏 + 多向量；验证带归一化凸组合（Convex Combination）在分布一致时优于纯 RRF，无标定数据时加权 RRF 更稳健；ColBERT 延迟交互保细粒度匹配。 | **采纳**：默认推荐 `BAAI/bge-m3` + `BAAI/bge-reranker-v2-m3`（放开 `max_length=2048` 并在 8192 上限内配置）；融合采用**仅对有效活跃通道归一化的加权 RRF / 分数凸组合** + 重排后 **MMR 多样性重排**（保留单源上限）。 | **不采纳**：不在 Phase 2 强制全量部署 PLAID 独立索引服务（现有 `app/multivector.py` 保持可选，避免增加重型常驻基础设施）。 |
| **上下文保留分块与文档解析** | **Contextual Retrieval** (Anthropic, 2024); **Docling / DocLayNet / TableFormer** (IBM, 2024–2025) | 在分块头部注入“文档标题 + 章节路径 + 关键定位元数据”同时赋能稠密向量与 BM25（据评测降低检索失败率 49%–67%）；结构化 PDF 解析保留阅读顺序、标题层级、表格矩阵与图文 bbox 绑定。 | **采纳**：**零 LLM 成本结构化上下文前缀**（`[Title | Section Path | Page]` 注入分块索引文本，同时保留原文精确偏移 `start/end`）；升级 `document_pdf.py` 为按行/字号识别标题、按栏聚类保 bbox 关联图注、表格独立 Markdown 序列化不污染正文。 | **不采纳**：不对每块调用 LLM 生成摘要前缀（成本与延迟不可控）；不强制引入重型 GPU 版面模型作为必装依赖，优先修好纯 Python `pdfplumber` 坐标/字号管线并预留 Docling 可选插件口。 |
| **自适应检索修正与深度检索决策** | **CRAG** (Yan et al., *arXiv/ICLR 2024*); **Self-RAG** (Asai et al., *ICLR 2024*); **RAPTOR** (Sarthi et al., *ICLR 2024*); **Search-R1** (Jin et al., *COLM/arXiv 2025*) | CRAG 在检索后对证据做轻量 3 档分级（Correct / Ambiguous / Incorrect），不足时触发有界重写补充；Self-RAG/Search-R1 反思检索引入外部搜索；RAPTOR 递归聚类构建多粒度摘要树支撑跨篇主题问答。 | **采纳**：在现有分析前接入**1 轮有界 CRAG 证据充分性门控**（复用融合/重排分 + 覆盖率启发式，仅在 `insufficient` 时触发 1 次查询改写/跨渠道补充）；修复 RAPTOR 重叠分块、簇配额均衡与增量缓存；为 LATS 启用 `semantic_value_weight=0.5` 混合奖励。 | **不采纳**：不要求训练专用 RL 模型（Search-R1）或强制 vLLM token-level logprob 反思（Self-RAG）；改为提供标准 Chat API 兼容的轻量 Structured-Output 反思兜底。 |
| **科学文献综合与迭代证据阅读** | **OpenScholar** (Asai et al., *arXiv 2024 / Nature 2025*); **PaperQA2** (Skarlinski et al., *arXiv 2024*) | OpenScholar 结合学术专库 + 重排 + 自反馈核验显著降低学术幻觉；PaperQA2 提出 **RCS（Retrieval-Contextual Summarization）** 按问题从全文提取带出处得分的精炼证据卡，再综合成文。 | **采纳**：开放通用学术检索（OpenAlex 通用检索 + 倒排摘要还原 + Crossref + arXiv + 全网 OA PDF 补采）；将上下文窗口按模型容量动态扩至 `32KB–128KB` 并支持剩余字节再分配；参考 RCS 机制在长报告阅读阶段做并行批读 + 容错引用定位。 | **不采纳**：不自建 45M 本地论文离线快照，直接通过高礼貌率（Polite Pool）OpenAlex/Crossref/arXiv API 实时按需拉取与缓存。 |
| **细粒度论断核验与事后引文纠偏** | **FActScore** (Min et al., *EMNLP 2023*); **MiniCheck** (Tang et al., *EMNLP 2024*); **SAFE** (Wei et al., *NeurIPS 2024*); **Claimify** (Metropolitansky et al., *Microsoft Research 2025*); **CiteFix** (Maheshwari et al., *ACL/arXiv 2025*) | Claimify 提出上下文完备的去指代原子论断抽取；MiniCheck 用 770M–7B 轻量文档核验模型以 1/400 成本达 GPT-4 级精度；SAFE 结合检索与 F1@K 评测长文事实性；CiteFix 专注事后低延迟引文错位纠偏。 | **采纳**：升级 `extract_claims` 注入表头与主句去指代上下文；默认开启预算可控的**跨语言论断查询扩展** + **多窗口证据池**（摘要锚点 + 2–3 个 1500 字上下文窗，支持混合/向量初筛）；允许修稿闭环纠正错位引用（CiteFix 思路），并将 1 轮有界修复扩展至普通报告与长报告；预留本地 MiniCheck/跨语言交叉编码器作为低成本初筛层。 | **不采纳**：不在普通单轮请求中对每条原子事实触发外部公网 Google 搜索（SAFE 开销与时延过高，违背 ADRS 预算边界）。 |
| **大纲驱动长文写作与深度研究评测** | **STORM** (Shao et al., *NAACL 2024*); **Co-STORM** (Jiang et al., *EMNLP 2024*); **DeepResearch Bench** (Du et al., *arXiv 2025*, RACE + FACT 指标) | STORM 先多视角发问生成层次大纲再逐节检索写作，消除“流水账”与结构塌陷；DeepResearch Bench 提出综合 **RACE**（全面性/洞察/指令遵循/可读性）与 **FACT**（引用准确率/有效引文数）的双维评测。 | **采纳**：将大纲驱动的章节规划（显式每节核心问题、所需证据类型与建议图表槽位）与结构化富文本块（标题、要点列表、对比表、警示/洞见 Callout、内联句级引用）融入报告合成；所有导出与界面保持正文纯净、引文连续编号、视觉层次分明。 | **不采纳**：不新增多角色模拟聊天 Agent 循环（Co-STORM 风格会增加无效 Agent 数量与 token 浪费，违背 ADRS 最小结构原则）。 |

### 3.2 成熟开源项目架构对照与借鉴

| 开源项目 | 突出强项 | 对应 ADRS 的直接借鉴点 | 不应照搬的负担 |
| :--- | :--- | :--- | :--- |
| **Stanford STORM** | 大纲与正文解耦、每节按需检索、严格句末引文对齐、参考文献元数据完整。 | 1. 强化大纲先行的章节问题绑定；2. 句级 `[citation:N]` 而非段尾堆积；3. 参考文献完整输出 `作者 (年份). 标题. 期刊/会议. DOI/URL`。 | 多 Persona 模拟对话轮次（token 成本高且易偏题）。 |
| **GPT-Researcher** | 并行子查询抓取、支持 PDF/HTML/Markdown/DOCX 干净排版导出、清晰成本追踪。 | 1. 导出链路统一走干净 AST 富文本转换（保留加粗/列表/表格/代码块/Callout）；2. 中英文自适应模板文案（根据查询语言切换导航/表头/参考文献标题）。 | 缺乏 ADRS 级别的严格论断级事后核验与来源偏移绑定，不可削弱 ADRS 核验优势。 |
| **LangChain Open Deep Research** | 显式“搜索→反思充分性→按节写作→综合”有界状态流、预算参数化清晰。 | 1. 将阅读预算、每节字数/图表配额与 `intent-scale` 的规模档位绑定；2. 引入 1 轮有界证据充分性检查（CRAG Gate）。 | LangGraph 复杂图封装抽象（ADRS 现有轻量编排已足够，直接函数级接入）。 |
| **Microsoft GraphRAG / LightRAG** | 社区/实体双层检索解决全局归纳问题；LightRAG 用轻量实体/主题键值对替代重型社区聚类，成本降 1–2 个数量级。 | 借鉴 LightRAG 的**轻量主题+实体索引**思路优化现有 `app/retrieval_entity_link.py` 与 `app/rag/raptor.py` 簇平衡，避免重造重型知识图谱集群。 | GraphRAG 全量离线建图/社区重算（实时网络研究场景延迟与成本完全不可接受）。 |
| **Perplexica** | 极简的查询分类路由（Academic / Web / Writing）、清晰的内联可点击引用气泡与来源卡片。 | 借鉴其**学术意图自动路由**（自动启用 OpenAlex + Crossref + arXiv，而非仅限中国高校词表）及前端引用气泡/来源元数据展示契约。 | 偏向短问答搜索，不直接满足 ADRS 长报告与严谨学术综述深度。 |

---

## 4. 一对一具体工程解决方案 (`SOL-01` .. `SOL-20`)

以下方案严格与第 2 节 `RET-01`–`RET-20` 一一对应，确保每项改动可直接落地到精确文件与函数契约。

### A. 混合检索、重排、融合与高级 RAG (`SOL-01` .. `SOL-05`)

#### `SOL-01`（修复 `RET-01`）：安全化 `bm25s` 兜底元数据，消除检索崩溃
- **修改文件**：`app/agents/rag.py`
- **具体改动**：
  1. 在 `rag.py:396-402` 构造 `bm25s` 兜底行时，补充规范字段：
     ```python
     pool_docs = len(pool_rows)
     avg_len = (sum(len(str(v.get('content') or '')) for v in pool_rows.values()) / pool_docs) if pool_docs else 0.0
     bm25_rows = [
         {
             **pool_rows[doc_id],
             'bm25_score': score,
             'bm25_backend': 'bm25s',
             'lexical_scope_documents': pool_docs,
             'lexical_average_length': round(avg_len, 2),
             'lexical_partial_documents': 0,
         }
         for doc_id, score in ranked
     ]
     ```
  2. 在 `rag.py:620-624` 改用防御式 `.get(...)` 读取并显式记录 `backend: bm_row.get('bm25_backend', 'postgres_scoped_bm25')`，杜绝因任何单通道元数据缺键导致整步结果被 `except` 吞掉。

#### `SOL-02`（修复 `RET-02`）：现代化默认 Embedding / Reranker 配置与非对称 CJK 编码
- **修改文件**：`app/config.py`、`app/retrieval_features.py`、`app/rag/embedder.py`
- **具体改动**：
  1. `app/config.py:76-78,93-96`：将默认 `embed_model` 更新为业界标准多语言 8192-ctx 模型 `"BAAI/bge-m3"`（`embed_dimension=1024`，`max_length=2048` 可配），保留环境变量 `RAG_EMBED_MODEL` / `RAG_ENABLE_DENSE_RETRIEVAL` / `RAG_ENABLE_RERANKER` 覆盖；新增 `embed_query_instruction: str = ""`（对 BGE-v1.5 / E5 / Qwen3-Embedding 自动应用对应查询前缀，对 BGE-M3 默认空前缀）与 `allow_unpinned_model_revision: bool = True`（开发/常规部署允许按 tag 加载，严格审计模式下设为 `False` 强制 40-hex SHA）。
  2. `app/retrieval_features.py:97-100`：`dense_configuration()` 检查 `embed_revision` 时，在 `allow_unpinned_model_revision=True` 下记录 `revision_pinned: False` 告警而非硬报错阻断。
  3. `app/rag/embedder.py`：
     - `embed(query)` 区分查询编码路径，按模型家族注入 query instruction（如 `e5` 加 `"query: "`、`bge-large-zh` 加 `"为这个句子生成表示以用于检索相关文章："`）；
     - 移除 `embed_batch()` L111 的二次 `truncation=False` 重分词，改为通过单次编码 `overflowing_tokens` 或仅在 `debug_telemetry=True` 时计算覆盖率，减少 ~50% 分词开销；
     - 修正 `estimate_tokens(text)`：按 CJK 字符 `~1.5 char/token` + ASCII/Latin `~4 char/token` 加权估算（误差 <15%）。

#### `SOL-03`（修复 `RET-03`）：长上下文安全重排、线程锁与 Post-Rerank MMR 多样性保护
- **修改文件**：`app/rag/reranker.py`、`app/agents/rag.py`
- **具体改动**：
  1. `app/rag/reranker.py`：
     - 引入模块/实例级 `threading.Lock()` 保护 `_load_model()` 懒加载，消除并发竞态；
     - 消费 `settings.rag.rerank_device`（`auto`/`cpu`/`cuda`/`mps`）并按模型配置放开 `max_length`（默认 `min(getattr(self.tokenizer, 'model_max_length', 2048), settings.rag.rerank_max_length)`，针对 `bge-reranker-v2-m3` 默认 `2048`、最高 `4096`）；支持批处理 `batch_size=16` 防显存 OOM。
  2. `app/agents/rag.py:576-581,740`：
     - 废弃 L503–504 的重复 O(N²) `rrf_scores` 计算，直接统一使用 `fusion_scores[doc_id]` 写入 `RAGResult.rrf_score`（并保留 `fusion_score` 别名）；
     - 重排完成后执行**轻量 Post-Rerank MMR + 单源上限配额**（`max_chunks_per_source = max(2, rerank_top_n // 3)`，sigmoid 归一重排分 $\tilde{s}_i = \sigma(r_i)$ 后按 $\lambda \tilde{s}_i - (1-\lambda)\max_{j \in S}\text{sim}(i,j)$ 选出 Top-N，$\lambda=0.82$），既保留跨编码器高精度又防止单篇论文垄断 Top-N。

#### `SOL-04`（修复 `RET-04`）：活跃通道归一化融合 + 自动去重 + 中英双语 BM25 分词与缓存
- **修改文件**：`app/candidate_fusion.py`、`app/rag/retriever.py`
- **具体改动**：
  1. `app/candidate_fusion.py`：
     - **活跃通道归一化**：`active_weight = sum(r['weight'] for r in routes.values() if r['rows'])`，仅按非空活跃通道权重归一化 `fusion_score` 到 `[0, 1]`，彻底恢复与 MMR `redundancy ∈ [0, 1]` 的量纲对称；
     - **单命中鲁棒归一化**：`min_max` 在 `len(rows) == 1` 或 `hi == lo` 时优先使用 RRF 分数或 `0.85`（而非硬贬为 `0.5`）；
     - **元数据合并而非先到丢弃**：同一候选跨多通道命中时，合并非空 metadata 字段并保留每个通道的原始分数；
     - **近重复软抑制**：对 `similarity >= 0.92` 的重复组保留最高分代表块，将其余近重复块标记 `suppressed_near_duplicate=True` 移出主 Top-K（但保留在审计清单中可溯源）。
  2. `app/rag/retriever.py`：
     - 升级 `_BM25_TOKEN_RE` 为 **CJK 双字切分（Bigram）+ 混合词/短语保留 + 英文小写词干/连字符保留**（如 `"大语言模型"` → `["大语", "语言", "言模", "模型"]` 并对短词保留原词，`"KV-cache"` → `["kv-cache", "kv", "cache"]`）；
     - 为 `bm25s_rank` 增加基于 `(corpus_fingerprint, top_k)` 的轻量 LRU 缓存（容量 32），避免同语料池重复重建索引。

#### `SOL-05`（修复 `RET-05`）：务实修复 RAPTOR、LATS 与标准 Chat API 兼容的 Search-R1 / Self-RAG
- **修改文件**：`app/rag/raptor.py`、`app/lats_search.py`、`app/native_research.py`、`app/search_r1.py`
- **具体改动**：
  1. `app/rag/raptor.py`：分块改为复用结构化段落切分（带 15% overlap）；摘要超 `summary_chars` 时改为句边界安全截断 + 告警而非硬崩溃；建树改为层内有界并发（`Semaphore(4)`）+ 每层写一次 checkpoint（而非每节点 `deepcopy`）；`retrieve()` 缓存语料哈希仅在文档集变更时重算，并施加 `max_leaves_per_cluster = max(2, top_k // 3)` 防止单簇垄断。
  2. `app/lats_search.py:25,179`：将默认 `semantic_value_weight` 调整为 `0.5`（50% 覆盖/全文质量 + 50% 查询-内容词法/语义相关度），并对纯重复或低相关长 PDF 降权。
  3. `app/native_research.py` & `app/search_r1.py`：
     - 为标准 OpenAI-compatible Chat API 增加通用适配路径（Structured JSON 输出反思标签 `[RELEVANT/PARTIAL/IRRELEVANT]`、`[SUPPORTED/PARTIAL/UNSUPPORTED]` 及 `<search_query>`），仅在显式配置 vLLM raw-completions 时走原 logprob 路径；
     - `prepare_self_rag`（`native_research.py:205`）不再硬切前 1800 字，改为调用 `research_context` 提取“摘要 + 匹配查询段落窗口”拼接。

---

### B. 多源学术/网页采集、PDF 解析与分块 (`SOL-06` .. `SOL-08`)

#### `SOL-06`（修复 `RET-06`）：解封通用学术检索（OpenAlex + Crossref + arXiv）与摘要/元数据还原
- **修改文件**：`app/channels/openalex.py`、`app/channels/public_search.py`
- **具体改动**：
  1. `app/channels/openalex.py`：
     - 保留原有精准“高校论文专项”路径 `institution_openalex_leads()`，**新增通用学术检索 `general_openalex_leads(query, limit, get, year_range=None)`**：支持任意中英文学术查询（中文查询自动提取英文术语或使用轻量双语检索词），调用 `works?search=...`（同时覆盖标题与摘要），`select` 扩展为 `id,title,doi,open_access,best_oa_location,primary_location,authorships,publication_year,cited_by_count,abstract_inverted_index,topics,locations`；
     - 实现 `_reconstruct_abstract(inverted_index)` 还原完整摘要存入 `content`，同时在结构化 `metadata` 中保存 `authors`、`year`、`venue`、`doi`、`cited_by_count`、`oa_pdf_url`、`is_oa`、`source_channel='openalex'`；
     - 机构消歧在 `len(exact) > 1` 时不再直接返回空，而是按 `works_count` 优先选主机构（并记录 `disambiguated_from` 供透明审计）。
  2. `app/channels/public_search.py`：
     - 新增通用学术意图检测 `is_academic_query(query)`（匹配论文/综述/benchmark/arXiv/方法对比/算法/模型/期刊/DOI/英文科研短语或研究模式配置），自动将通道扩充为 `["openalex", "arxiv", "crossref", ...web_channels]`，彻底告别“非高校中文科研只搜新闻 RSS”；
     - 升级 `crossref_leads`：支持 `query.bibliographic` 全字段检索，解析 `abstract`（去 JATS XML 标签）、`container-title`（期刊/会议）、`is-referenced-by-count`、`published-print`/`published-online`/`issued` 年份（无论查询是否显式指定年份）以及 `link` 中的 OA PDF 链接。
     - **ACI 契约**：遵循 `DESIGN_PRINCIPLES.md`，在每个通道返回中标注 `source_channel`、`coverage_kind`（`full_text` / `abstract_and_metadata` / `metadata_only`）和 `polite_mailto` 速率边界。

#### `SOL-07`（修复 `RET-07`）：扩展开放获取（OA）PDF 全文补采至全学术主流源
- **修改文件**：`app/public_work_supplement.py`
- **具体改动**：
  1. 修复 arXiv URL 匹配正则，同时兼容无版本号与带版本号链接：`arxiv.org/(?:abs|pdf)/(\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?(?:\.pdf)?`。
  2. 扩展安全 OA PDF 补采白名单域名与校验策略：支持 `aclanthology.org`、`openreview.net/pdf`、`proceedings.mlr.press`、`usenix.org`、`biorxiv.org`、`medrxiv.org`、`ncbi.nlm.nih.gov/pmc`、`ojs.*` 以及 OpenAlex `best_oa_location.pdf_url` / Crossref `application/pdf` 链接（全部经过既有 `public_url()` SSRF 防护 + `Content-Type: application/pdf` + `%PDF-` 魔数 + 体积上限校验，严守安全边界）。

#### `SOL-08`（修复 `RET-08`）：结构保真 PDF 解析（标题 + 坐标图注 + 独立表格）与语义边界分块
- **修改文件**：`app/document_pdf.py`、`app/document_structure.py`、`app/evidence_chunks.py`
- **具体改动**：
  1. `app/document_pdf.py`：
     - 利用 `pdfplumber` 已提取的词级坐标与字号（`extract_words(extra_attrs=['size', 'fontname'])`），实现**轻量双栏检测 + 行聚类 + 段落合并**：每个块保留精确合并 `bbox=[x0, top, x1, bottom]`，从而使 L168–182 的图表-图注近邻关联（`caption_candidate_block_ids`）真正生效；
     - 统计文档中位正文字号 `median_size`：行字号 `>= 1.18 * median_size` 或加粗且匹配章节编号模式（`^\d+(?:\.\d+)*\s+`、`^[一二三四五六七八九十]+[、.]`、`^(?:Abstract|Introduction|Related Work|Method|Experiments|Conclusion|摘要|引言|相关工作|方法|实验|结论)`）时，准确发射 `kind='heading'`；
     - 表格单元不再逐格 `builder.add(..., 'table_cell')` 污染主文本流，而是过滤掉落在已识别表格 `bbox` 内的重复原生词后，将表格作为结构化 Markdown 块写入 `builder.tables` 并按阅读顺序插入一个干净的 `kind='table'` 块（同时保留单元格坐标）。
  2. `app/evidence_chunks.py`：
     - 将默认分块 `size` 提升至 `1000` 字符（中文约 600–700 token，英文约 200–250 token），默认 `overlap=160` 字符，防止实验指标与实验条件被割裂；
     - 分隔符补充中文 `。！？；`、英文 `.!?;` 与段落换行；严禁在 Markdown 表格、围栏代码块（```` ``` ````）与 LaTeX 块（`$$...$$`）内部腰斩；
     - **Contextual Retrieval 零成本注入**：生成索引文本 `indexed_content = f"[{doc_title} | {section_heading_path} | p.{page}]\n{raw_chunk}"`，用于向量与 BM25 索引，同时保持 `raw_text` 与字符偏移 `start/end` 原封不动以兼容严格引文溯源。

---

### C. 阅读上下文装配、证据选择与充分性门控 (`SOL-09` .. `SOL-10`)

#### `SOL-09`（修复 `RET-09`）：动态上下文窗口预算、剩余配额再分配与结构化分析强制 JSON
- **修改文件**：`app/agents/analyst.py`、`app/research_context.py`
- **具体改动**：
  1. `app/agents/analyst.py`：
     - 消除硬编码 `10000` / `36000` 字节天花板，改为从规模档位（与 `intent-scale` 契约对齐）与当前模型上下文窗口动态推导：
       - `quick/small`：`24,000` bytes（~6K tokens，最多 8 源）
       - `standard`：`48,000` bytes（~12K tokens，最多 15 源）
       - `deep`：`96,000–128,000` bytes（~24K–32K tokens，最多 25 源，受 `request_budget.available('analyst')` 硬上界约束）
     - L1052 显式传入 `response_format={'type': 'json_object'}`（在不支持 JSON mode 的旧模型上保留自动降级），并对解析结果补充轻量 Pydantic 校验，杜绝静默丢失 `data_points` / `conflicts` / `gaps`。
  2. `app/research_context.py`：
     - **两阶段水填充（Water-Filling）字节配额算法**：第一轮按优先级给短来源（如摘要/网页）分配其实际长度，将未用完的剩余字节按权重实时回流给高优先级全文 PDF 来源，使上下文利用率从 ~45% 提升至 >92%；
     - 修复 L503 章节正则，同时支持中文（`^[第]?[一二三四五六七八九十\d]+[章节部分、.\s]+`）与英文标题；
     - 移除 L512/524 将 `TTFT/TPOT/SLO` 注入所有计算机查询的硬编码逻辑，改为仅当查询显式包含推理服务/延迟/吞吐词时才启用对应域词表。

#### `SOL-10`（修复 `RET-10`）：BM25+权威度+时效综合证据排序与 1 轮有界 CRAG 充分性门控
- **修改文件**：`app/evidence_selection.py`、`app/jev_decisions.py`
- **具体改动**：
  1. `app/evidence_selection.py`：
     - 修正 L12：`discovery_only` 判定不再绑定 `has_openalex`，而是统一基于来源本身的 `coverage_kind == 'metadata_only'` 或内容过短且无实质摘录（< 280 字且无全文正文）；
     - 重写 `source_priority` 为可解释四因子综合分：
       $$\text{Priority}(d, q) = 0.45 \cdot \text{BM25\_Norm}(d, q) + 0.25 \cdot \text{CoverageQuality}(d) + 0.20 \cdot \text{Authority}(d) + 0.10 \cdot \text{Recency}(d)$$
       其中 `BM25_Norm` 采用中英去停用词+长度归一化（彻底消除长营销网页占优）；`CoverageQuality` 区分全文 PDF (`1.0`) > 含摘要学术记录 (`0.75`) > 权威网页 (`0.65`) > 纯元数据 (`0.25`)；`Authority` 结合学术期刊/arXiv/官方文档与被引数对数分 $\log(1 + \text{cited\_by\_count})$。
  2. **CRAG 轻量证据充分性门控**（`app/evidence_selection.py` 新增 `assess_evidence_sufficiency(query, sub_questions, selected_sources)`）：
     - 零额外 Agent，纯计算+可选 1 次轻量判定输出 `grade ∈ {'sufficient', 'ambiguous', 'insufficient'}`、每个子问题的支撑源数量及缺口列表；
     - 仅当 `grade == 'insufficient'` 且尚余检索预算时，向上游编排器（与 `workflow-aci` 契约对接）返回最多 2 条定向补充查询建议（硬上限 1 轮补充，防止无限循环）；同时清理或按需接线 `app/jev_decisions.py:250-276` 的重复与冲突判定。

---

### D. 论断级核验、引用对齐与事实修复闭环 (`SOL-11` .. `SOL-13`)

#### `SOL-11`（修复 `RET-11`）：默认开启预算可控的跨语言论断检索 + 扩容多窗口证据池
- **修改文件**：`app/claim_verification.py`
- **具体改动**：
  1. **跨语言检测自动开启**：不再默认 `cross_language_retrieval=False`；自动检测论断语言与所引来源正文语言是否不一致（例如论断含 CJK 且引文 70%+ 为 ASCII），仅对跨语言论断批量生成中英双语检索关键词（单次批调用覆盖 15–20 条论断，将预算帽放宽至 `min(8000, budget // 5)`），彻底摆脱 L265–268 的 5 词硬编码字典。
  2. **扩容混合证据定位窗口**：
     - 将默认窗口从 `window=900, windows_per_source=2` 升级为 `window=1400, windows_per_source=3`（1 槽保留方法/摘要锚点或精准 `located_spans`，另 2 槽取全文最高相关不重叠窗口，且当检测到 `conditions` + `results` 跨节时优先各取 1 槽）；
     - 当稠密向量或轻量重排器可用时，在词法初筛 Top-12 候选窗口上做本地语义重排选出 Top-3（可选挂接 MiniCheck 风格本地交叉编码器初筛），无需增加云端 LLM 调用即可显著消除跨语言和同义改写造成的假阴性 `unverifiable`。

#### `SOL-12`（修复 `RET-12`）：上下文完备的论断拆解、O(N) 打包与全模式有界事后修复
- **修改文件**：`app/claim_verification.py`、`app/agents/report.py`、`app/publication_revision.py`
- **具体改动**：
  1. `app/claim_verification.py`：
     - `extract_claims`（L184–232）：解析 Markdown 表格行时自动拼接表头列名（如 `"| 模型: Llama-3-8B | 吞吐: 142 tok/s | 硬件: A100 |"`）再拆解论断；中文/英文分号（`；`/`;`）拆解时仅在子句自带独立主语或独立引文标记时才拆分，否则保留完整对比句，避免主语与实验条件剥离（借鉴 Claimify）；
     - L1263–1275 批量打包改为 **O(N) 增量 token 累加器**（单条预估 `row_tokens` + 仅在边界校验 1 次 `batch_request`），消除百条论断下的平方级 CPU 抖动。
  2. `app/agents/report.py:712-719` & `app/publication_revision.py`：
     - 放开 `report.py:712` 条件：除 `module_mode` 外，**普通研究报告与 `long_form` 长报告**在核验出现 `contradicted` / `unverifiable` / `invalid_citation` 且预算充裕时，均统一进入 **1 轮有界事实与引文修复**；
     - 升级 `publication_revision.py`（借鉴 CiteFix）：允许对 `invalid_citation` / `missing_citation` 按当前已收集证据池补全或重绑正确引用编号（不锁死原错误 citation ID），允许将确实无证据支撑的句段安全软化表述或删去（不再因“论断总数变化 1 条”整轮回滚），并严格遵守 `REPORT_WRITING_GUIDE.md` 不向读者正文写入任何审核标签。

#### `SOL-13`（修复 `RET-13`）：全链路统一引用规范化 & 清理/接线孤立 `IMP-*` 模块
- **修改文件**：`app/agents/report.py`、`app/research_delivery.py`、`app/claim_verification.py` 及相关 `IMP-*` 文件
- **具体改动**：
  1. **引用规范化前置统一**：在 `agents/report.py` 产出草稿后、核验前以及 `research_delivery.py:147` 提取 `used` 引用前，统一执行 `canonicalize_report_citations()`，并在 `research_delivery.py:147` 同步兼容 `\[(?:citation:)?(\d+)\]`，杜绝标准 `[N]` 引用在交付层神秘消失。
  2. **8 个未接线函数逐项处置（践行最小结构原则：有用即接线，冗余即归档删除）**：
     - **正式接线（4 项高价值）**：
       1. `partition_oversized_contexts`（`claim_scope_windows.py:11`）→ 接入 `claim_verification.py` 处理超长引文证据池切分；
       2. `align_rewritten_paragraphs`（`report_content_units.py:153`）→ 接入 `publication_revision.py` / `report_revision.py` 跟踪修稿前后段落与引文对齐；
       3. `build_multi_event_timeline`（`report_timeline.py:110`）→ 接入 `research_delivery.py` 产出多事件演化时间轴；
       4. `judge_duplicate_impact` / `judge_conflict_or_upgrade`（`jev_decisions.py:263,276`）→ 作为可选步骤接入 CRAG 证据整理阶段，标注多源冲突供 Analyst 重点分析。
     - **评估收口或剔除（2 项低收益/重叠）**：`merge_synonymous_claim_ownership`（`claim_scope_dependencies.py:804`）与 `assess_criterion_internal_progress`（`report_document_review.py:18`）在 Phase 2 核对调用需求，如无需跨轮多文档评分，直接移除避免持续维护死代码。

---

### E. 报告编排、视觉排版、图表全链路与多格式导出 (`SOL-14` .. `SOL-20`)

#### `SOL-14`（修复 `RET-14`）：立即修复编审恢复空指针崩溃
- **修改文件**：`app/report_editorial.py`
- **具体改动**：
  - 将 L73 `response = retained['raw_response']` 改为 `response = saved['raw_response']`；
  - 同步修正 L58 提示词拼写 `'at most20 paragraphs'` → `'at most 20 paragraphs'`。

#### `SOL-15`（修复 `RET-15`）：重构安全富文本 Markdown AST 管线与双语自适应提示
- **修改文件**：`app/organization_purpose.py`、`app/long_report.py`、`app/report_publication.py`、`app/report_offline.py`、`app/agents/report.py`
- **具体改动**：
  1. **`app/organization_purpose.py:254-258`（替代暴力反斜杠转义）**：
     - 废弃 `re.sub(r'([\\`*_{}\[\]()#+.!|>~-])', r'\\\1', ...)` 这种破坏正常技术文本的做法；
     - 改为**受控安全 Markdown 净化器 `sanitize_report_markdown(text)`**：剥离原始 HTML 标签/危险链接协议（`javascript:`/`data:`）及未授权标题级别注入（禁止正文自造 `# ` / `## ` 破坏模块结构），但**完整保留** `**bold**`、`_italic_`、`` `inline code` ``、无序/有序要点列表、引用高亮块（`> ...`）及正常连字符/小数点/括号（`KV-cache`、`3.2×`、`(A100)` 不再出现丑陋反斜杠）。
  2. **`app/long_report.py`**：
     - 放宽 `_plain()`：允许句内安全加粗、行内代码与**句级内联引用 `[citation:N]`**（不再强行把整段 6 个来源全部堆砌到段落最末尾），同时允许子要点列表与小节（`###`）结构；
     - `_read_notes()`（L168）增加**空白/标点归一化模糊回退匹配**（折叠连续空格、弯直引号、连字符变体后再定位真实原文 `start/end`），若仍未命中则给单条笔记最多 1 次定点重试，而非整批直接失败；
     - 根据用户查询语言（中文 / 英文）动态切换长报告阅读提示词、默认对比表头（`Subject | Applicability | Observed Outcome | Sources` vs `对象 | 适用条件 | 观察结果 | 来源`）与保留章节名检测。
  3. **`app/report_publication.py` & `app/report_offline.py`**：
     - 升级 `Block` 数据模型，新增保留富文本内联 AST（`runs: list[InlineRun]`，支持 `text` / `strong` / `em` / `code` / `citation` / `link`）以及块级类型 `list_bullet`、`list_ordered`、`blockquote`、`callout`、`table`、`code`、`figure`；
     - `report_offline.py` 据此渲染原生 `<strong>`/`<em>`/`<code>`/`<ul>`/`<ol>`/`<blockquote>`/`<aside class="callout">`，并按文档语言动态设置 `<html lang>`、目录标题（`Table of Contents` / `目录`）与参考资料标题（`References` / `参考资料`）；`render_markdown` 输出纯净可阅读的标准 GFM Markdown 而非全篇反斜杠。
  4. **`app/agents/report.py:254-279`**：统一语言检测函数 `detect_report_language(query)`，确保英文查询全套英文系统提示、写作指南与参考文献标题，中文查询全套中文，彻底消除中英割裂。

#### `SOL-16`（修复 `RET-16`）：打通 6 类科学图表端到端契约与跨平台中文字体探测
- **修改文件**：`app/research_delivery.py`、`app/report_layout_binding.py`、`app/report_pdf_renderer.py`、`app/report_publication.py`、`app/figure_renderer.py`
- **具体改动**：
  1. **单一真源图型注册表**：在 `app/research_figures.py` 定义统一常量 `SUPPORTED_CHART_KINDS = {'bar', 'line', 'timeline', 'network', 'flow', 'table', 'matrix', 'experiment_comparison', 'multi_panel', 'heatmap', 'scatter', 'radar'}` 并被 `research_delivery`、`report_layout_binding`、`report_pdf`、`report_pdf_renderer`、`report_publication`、`figure_renderer` 共同引用，消除 5 处各写一套白名单的漂移。
  2. **`app/research_delivery.py`**：从 `AnalystAgent` 的结构化 `data_points`（以及 `technical_reading` 卡片指标）自动构建带来源绑定的 `experiment_comparison`（同条件多方法指标分组对比）、`scatter`（双指标帕累托取舍，如延迟 vs 吞吐 / 精度 vs 参数量）、`heatmap`（方法×任务矩阵）及 `multi_event_timeline`（复用 `report_timeline.build_multi_event_timeline`），严守“只画来源实测值、不插值、不猜数”。
  3. **`app/report_layout_binding.py:114-181`**：在 `_source_bound_charts()` 中为 `flow`、`multi_event_timeline`、`experiment_comparison`、`multi_panel`、`heatmap`、`scatter`、`radar` 添加严格引用来源校验分支（替代 L161–162 的静默 `else: continue`）；同步扩展 `_compatible()` 支持所有新图型与真实数据验证。
  4. **`app/report_pdf_renderer.py:109`**：将允许渲染集合扩展为 `{'bar', 'line', 'network', 'flow', 'experiment_comparison', 'multi_panel', 'heatmap', 'scatter', 'radar'}`（全部已由 `figure_renderer.render` 原生支持）。
  5. **`app/report_publication.py:175`**：统一热力图列标签读取 `chart.get("col_labels") or chart.get("column_labels") or []`，消除 `KeyError`。
  6. **`app/figure_renderer.py:30-33`**：扩展跨平台 CJK 字体候选列表：
     `['Noto Sans CJK SC', 'Source Han Sans SC', 'Source Han Sans CN', 'WenQuanYi Micro Hei', 'WenQuanYi Zen Hei', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'SimHei', 'STHeiti', 'Noto Serif CJK SC', 'Droid Sans Fallback', 'Arial Unicode MS']`，并支持环境变量 `ADRS_CJK_FONT_PATH` 注册自定义 TTF/OTF，同时在无任何 CJK 字体时明确返回可诊断配置提示。

#### `SOL-17`（修复 `RET-17`）：全面提升 PDF / PPTX / LaTeX 出版级排版质量
- **修改文件**：`app/report_pdf_renderer.py`、`app/report_pptx.py`、`app/report_tex.py`
- **具体改动**：
  1. **`app/report_pdf_renderer.py`**：
     - 升级 `prose()` 复用 `report_publication._parse` 的结构化 AST：原生渲染 `<ul>`/`<ol>` 缩进列表项、带浅底色边框的代码块（`<pre>`）与左竖线高亮引用/洞见块（`<blockquote>`），并保留行内 `<b>`/`<i>`/`<font face="Courier">`；
     - **中文字重修复**：优先探测系统已安装的 TTF/TTC 中文字体家族（Regular + Bold，如 `NotoSansCJKsc-Regular/Bold`、`msyh/msyhbd`、`PingFang`），以 `TTFont` 注册真正区分正体与粗体的字族；若容器仅有 CID 字体 `STSong-Light`，为粗体提供加色/字号微调视觉层级而非与正文完全无差异；
     - **修复参考文献分页灾难**：删除 L288 对每条 `source-*` 设置 `paragraph.keepWithNext=True` 的错误逻辑，改为仅对 `<h2>来源/References</h2>` 设置 `keepWithNext=True`；
     - **智能自适应表格列宽与视觉精修**：按每列内容 P85 展示宽度比例动态计算 `colWidths`（每列下限 12%、上限 48%），增加单元格上下左右内边距（`TOPPADDING=6, BOTTOMPADDING=6, LEFTPADDING=7, RIGHTPADDING=7`）、偶数行浅灰斑马纹（`#F6FAF9`）、加粗深青表头文字与轻量化横向网格线（三线表风格）。
  2. **`app/report_pptx.py`**：
     - 表格列数 > 4 时自动将字体从 `13pt` 微调至 `10.5pt` 并放宽单元格折行字符预算（利用文本框多行自动换行而非 `52/n - 1` 一行强截断 7 字），并在超宽表时拆分为主表+附表幻灯片；
     - 根据语言动态切换封面副标题（`X Sections / Y References`）与提示文案（`Full table in speaker notes`），提供跨平台字体回退。
  3. **`app/report_tex.py`**：
     - 根据文档语言动态切换页眉（`Research Report` / `研究报告`）、目录标题（`Contents` / `目录`）与图注提示；
     - 渲染 `list_bullet`（`\begin{itemize}`）、`list_ordered`（`\begin{enumerate}`）、`blockquote`（`\begin{quote}`）以及行内 `\textbf{}` / `\emph{}` / `\texttt{}`。

#### `SOL-18`（修复 `RET-18`）：规范化参考文献元数据、展示连续编号映射与统计守卫精准化
- **修改文件**：`app/agents/report.py`、`app/research_delivery.py`、`app/organization_purpose.py`
- **具体改动**：
  1. **富元数据参考文献与双号映射**：
     - 统一 `format_reference_entry(citation, display_index)`：优先输出结构化学术格式  
       `[1] Author A, Author B (2025). **Paper Title**. *Venue / arXiv*. DOI / URL · [Full-Text PDF / Abstract / Web]`  
       对普通网页输出 `[2] **Page Title** (Site/Domain, Date) - URL`；
     - 在交付阅读视图中默认**仅保留正文或图表实际引用的来源**，按首次出现顺序连续重编号为 `[1], [2], ..., [K]` 面向读者，同时在每个 `citation` 对象上保留 `audit_citation_id`（原始内部编号 `citation:N`）确保审计溯源 100% 不丢失、绝不破坏研究记录下钻。
  2. **`app/organization_purpose.py:384-386` 统计守卫消误杀**：
     - 在 `bind_statistics` 检查 `unbound_sample_aggregate` 时，仅拦截指向**当前研究样本/本研究统计口径**的未绑定聚合句（如含 `本次/本研究/当前样本/共收集/共纳入/采纳样本` 或位于“研究概览/样本统计”无单篇引文归属的句段），放行明确归属于特定引文论文内部实验规模的陈述（如“\[citation:4\] 评测了 12 个模型”或“该综述对比了 12 篇论文”），同时该句仍正常进入论断级核验接受原文校验。

#### `SOL-19`（修复 `RET-19`）：图表可读性打磨、TeX 健壮性与段落边界截断
- **修改文件**：`app/figure_renderer.py`、`app/report_tex.py`、`app/research_delivery.py`
- **具体改动**：
  1. `app/figure_renderer.py:244`：热力图单元格文字颜色依据归一化数值（或色图相对亮度 $L < 0.45$ 时切 `#FFFFFF`，否则 `#111111`）自适应高对比显示；
  2. `app/figure_renderer.py:286-298`：关系图（`network`）节点标签按圆周角度沿**径向外推**并设置左右对齐（左半圆 `ha='right'`，右半圆 `ha='left'`），自动扩大画布边距与多行折行（`textwrap.fill(..., 18)`），彻底解决标签重叠与边缘裁切；
  3. `app/report_tex.py:99`：增加安全守卫 `if section.blocks and section.blocks[0].rows:`；
  4. `app/research_delivery.py:437`：页面预览摘要超过 `16000` 字时在最近段落换行 `\n\n`（且不在表格或引用标签内部）处干净截断。

#### `SOL-20`（修复 `RET-20`）：RAG 评估模型路由对齐与 BibTeX 全类型支持
- **修改文件**：`app/rag/evaluation.py`、`app/bibliography.py`
- **具体改动**：
  1. `app/rag/evaluation.py:90,169,229`：将 `judge_model` 默认值由 `"gpt-4o-mini"` 改为 `None`，运行时默认从 `settings.llm.get_judge_model()` / 主路由模型动态获取，并记录统一成本遥测；
  2. `app/bibliography.py:6`：扩展正则支持全部标准 BibTeX / BibLaTeX 类型：`@(inproceedings|article|book|misc|phdthesis|mastersthesis|techreport|incollection|inbook|proceedings|online|software|unpublished)`。

---

## 5. Phase-2 实施计划与跨模块契约

### 5.1 分阶段实施路线（严格按 P0 → P1 → P2 依赖排序）

| 阶段 | 包含解决项 | 目标与交付里程碑 | 独占修改文件清单（避免与同伴冲突） |
| :--- | :--- | :--- | :--- |
| **Stage 2.1（止血与核心链路打通 · P0）** | `SOL-01`, `SOL-02`, `SOL-14`, `SOL-15`, `SOL-16` | 消除 `bm25s` 与 `report_editorial` 必现崩溃；修好默认 Embedding 配置；打通安全富文本 Markdown AST 渲染；全链路打通 6 类科学图表与热力图/字体修复。 | `app/agents/rag.py`, `app/config.py`, `app/retrieval_features.py`, `app/rag/embedder.py`, `app/report_editorial.py`, `app/organization_purpose.py`, `app/long_report.py`, `app/report_publication.py`, `app/report_offline.py`, `app/research_figures.py`, `app/research_delivery.py`, `app/report_layout_binding.py`, `app/report_pdf_renderer.py`, `app/figure_renderer.py` |
| **Stage 2.2（采集、阅读与核验精度跃升 · P0+P1）** | `SOL-06`, `SOL-07`, `SOL-08`, `SOL-09`, `SOL-10`, `SOL-11`, `SOL-12`, `SOL-13` | 开放通用 OpenAlex/Crossref/arXiv 学术检索与全 OA PDF 补采；升级 PDF 标题/图注/表格解析与 1000 字上下文分块；扩充动态阅读窗口至 24–128KB 与水填充分配；接入 1 轮 CRAG 门控；默认跨语言论断核验 + 全模式有界修复 + 引用规范化统一接线。 | `app/channels/openalex.py`, `app/channels/public_search.py`, `app/public_work_supplement.py`, `app/document_pdf.py`, `app/document_structure.py`, `app/evidence_chunks.py`, `app/agents/analyst.py`, `app/research_context.py`, `app/evidence_selection.py`, `app/jev_decisions.py`, `app/claim_verification.py`, `app/publication_revision.py`, `app/agents/report.py` |
| **Stage 2.3（检索多样性、高级策略与出版级导出 · P1+P2）** | `SOL-03`, `SOL-04`, `SOL-05`, `SOL-17`, `SOL-18`, `SOL-19`, `SOL-20` | 重排长上下文/线程锁/Post-Rerank MMR；融合活跃通道归一化与 CJK Bigram BM25；修复 RAPTOR/LATS/Chat-API 反思兼容；PDF 粗体/自适应列宽/参考文献分页与 PPTX/LaTeX 排版升级；富元数据参考文献连续编号与图表面貌打磨。 | `app/rag/reranker.py`, `app/candidate_fusion.py`, `app/rag/retriever.py`, `app/rag/raptor.py`, `app/lats_search.py`, `app/native_research.py`, `app/search_r1.py`, `app/report_pptx.py`, `app/report_tex.py`, `app/rag/evaluation.py`, `app/bibliography.py` |

### 5.2 跨模块协同契约（Cross-Module Contracts）

在 Phase 2 动工前，需要与以下并行小组对齐接口字段（均保持向后兼容默认参数，避免破坏同伴改动）：

1. **与 `@intent-scale`（#11 意图识别与任务规模）**：
   - **输入契约**：直接消费 `ExecutionScopeContract`（`scope_tier ∈ {'pilot', 'standard', 'comprehensive'}`、`max_sources`、`target_works`、`initial_search_limit`、`search_top_k`、`max_variants`、`english_academic_query`、`query_language ∈ {'zh', 'en', 'mixed'}`、`is_academic: bool`）；按档位映射阅读上下文字节预算（`pilot=24KB` / `standard=48KB` / `comprehensive=96–128KB`，受 `request_budget` 硬上界约束，缺省时优雅回退）。
   - **协同点**：`research_context.py`、`channels/openalex.py`、`agents/analyst.py` 与 `agents/report.py` 直接消费该契约，消除硬编码 10KB/36KB 与中英文提示混拼，同时用 `english_academic_query` 驱动通用 OpenAlex/Crossref 学术检索引擎。
2. **与 `@workflow-aci`（#10 编排、状态机与 ACI 契约）**：
   - **CRAG 门控与重规划契约**：`assess_evidence_sufficiency(...) -> {'grade': 'sufficient'|'ambiguous'|'insufficient', 'coverage_ratio': float, 'gaps': list[str], 'suggested_queries': list[str]}`，无缝对接 `ReplanBrief` 与去重 `evidence_id` reducer；编排层在 `insufficient` 且 `supplement_round < 1` 时最多触发 1 轮定向补检。
   - **通用学术通道 ACI**：`openalex` / `crossref` / `arxiv` 通道统一对齐 `ToolResultEnvelope`，返回 `coverage_kind` 与结构化元数据（`authors`, `year`, `venue`, `doi`, `cited_by_count`, `oa_pdf_url`）。
   - **全模式修稿契约**：普通报告与长报告核验后允许执行最多 1 轮受预算约束的 `revise_publication_report`。
3. **与 `@perf-throughput`（性能与并发吞吐）**：
   - **协同优化边界**：`app/agents/rag.py` 通道并发采集及 L628–725 后置访问校验批量化（消除 N+1 数据库查询）、`app/long_report.py` 源阅读并行批次控制均需共享同一 `Semaphore` 与超时预算；本模块负责先消除 `claim_verification.py:1263` O(N²) 打包与 `embedder.py:111` 双重分词。
4. **与 `@security-a2ab`（安全隔离与 A2ABreak 防护）**：
   - **不可妥协红线**：
     - 保留 `RAGAgent` 全部 `owner_id` / `session_id` / `group` SQL 预过滤与 `current_access` 复核（仅在 `SOL-01` 修复缺键与 `perf` 批量化时保语义等价）；
     - `SOL-07` OA PDF 补采严格经由 `public_url()` 防 SSRF、魔数检查与大小限制；
     - `SOL-15` 富文本净化器坚决剥离原始 HTML/脚本/`javascript:`/`data:` URL，保持离线 HTML 严格 CSP（`default-src 'none'`），仅将受控 Markdown AST 节点映射为安全标签；
     - 图表与 PDF 渲染保持在现有受限无网络子进程/确定性沙箱契约内运行。
5. **与 `@cindy-ui` / `@card-deck-ui`（前端报告阅读器与卡片交付视图）**：
   - **`report_view` 增量契约**（完全向后兼容既有键）：
     - `citations[]` 新增可选展示字段：`display_number: int`（正文连续编号 1..K）、`audit_citation_id: str`（原始 `citation:N` 供审计下钻）、`authors: list[str]`、`year: int | None`、`venue: str | None`、`doi: str | None`、`coverage_kind: str`；
     - `charts[]` 扩展支持全套 `SUPPORTED_CHART_KINDS`（含 `experiment_comparison`、`multi_panel`、`heatmap`、`scatter`、`radar`、`multi_event_timeline`），热力图统一输出 `col_labels`；
     - `report_markdown` / `main_report_markdown` 保留干净无冗余反斜杠的 GFM 富文本（支持加粗、列表、表格、引用高亮块与行内 `[1]` 气泡绑定）。

---

## 6. 非回归验证方案（Non-Regression Verification Plan · Zero `pytest`/`vitest`）

严格遵守 `AGENTS.md` 硬性禁令：**全程不新增、不修改、不执行任何 `pytest` / `vitest` 测试套件**。Phase 2 每完成一个阶段，采用**静态编译检查 + 独立无副作用合约脚本 + 真实导出成品视觉/结构验收**三重闭环验证：

1. **全量语法与导入静态检查（每个阶段必跑）**：
   - 对所有改动模块执行 `python -m py_compile <modified_files...>`，确保零语法/缩进错误；
   - 执行一次性单行导入检查 `python -c "import app.agents.rag, app.candidate_fusion, app.channels.openalex, app.document_pdf, app.claim_verification, app.report_editorial, app.report_publication, app.report_pdf_renderer, app.report_pptx, app.report_tex, app.figure_renderer; print('IMPORT_OK')"`，验证无循环导入或依赖缺失。
2. **关键契约微验证（单次内联 Python 脚本，不落盘测试文件、不调用 pytest）**：
   - **检索与融合契约**：构造空 `scoped_bm25` + 非空 `fts` 模拟包验证 `bm25s` 兜底元数据完整性（无 `KeyError`）；构造 2 活跃通道 + 4 空通道融合输入验证活跃权重归一化与近重复抑制；验证中文技术查询的 Bigram BM25 排序区分度。
   - **采集与解析契约**：用静态 mock OpenAlex JSON（含 `abstract_inverted_index`、`best_oa_location`、`cited_by_count`）验证中英文通用查询解析与摘要还原；取仓内或合成多栏含表/图 PDF 样本验证 `heading` 产出、表格独立提取与 `caption_candidate_block_ids` 非空率。
   - **核验与编审恢复契约**：构造中英跨语言论断与带表头 Markdown 表格验证去指代拆解与多窗口定位；构造 `retained=None` + `retained_requests=[...]` 验证 `report_editorial` 恢复零崩溃；验证 `canonicalize_report_citations` + `research_delivery` 同步识别 `[1]` 与 `[citation:1]`。
3. **真实多格式导出与视觉成品验收（对照 `REPORT_WRITING_GUIDE.md`）**：
   - 构造包含加粗、列表、引用块、代码块、技术词汇（`KV-cache`、`3.2×`、`(A100)`）、35 条参考文献以及全部 6 类新增科学图表（`experiment_comparison`、`multi_panel`、`heatmap`、`scatter`、`radar`、`multi_event_timeline`）的完整 `report_view` 样张；
   - 一次性导出 **Markdown / 离线 HTML / ReportLab PDF / PPTX / XeLaTeX (.tex)** 全部 5 种成品至临时检查目录（验收后清理）：
     - 校验无 `KV\-cache` 等异常转义、无 `待审核`/`来源摘述` 等内部审计标签混入正文；
     - 校验 HTML 包含原生 `<strong>`/`<ul>`/`<blockquote>` 且 CSP 头完整、热力图无 `KeyError`；
     - 校验 PDF 可正常分页（35 条参考文献无整页空白溢出）、中文粗体可辨、全部 6 类图型均渲染成清晰 PNG 嵌入；
     - 校验 PPTX 宽表无 7 字过度截断、LaTeX 源码语法洁净无空段异常；
     - 通过视觉查验渲染后的图表示例（验证热力图高值白色数字高对比度与关系图节点标签无重叠裁切）。
