# 从研究问题到可继续编辑的报告

2026 年 12 月 12 日在 Windows 本机工作区完成这一轮实现和分项验证。对应[统一变更](../../openspec/changes/add-adaptive-research-delivery/proposal.md)、[决策与安全基线](../../openspec/changes/add-adaptive-research-delivery/design.md)、[实现清单](../../openspec/changes/add-adaptive-research-delivery/tasks.md)。

## 从一个问题开始

点击“预览计划”后，输入框下方直接展示计划或错误。仍在编辑时保留光标。20 秒未完成会停止等待并允许重新预览。预览只读，不启动研究，也不调用模型。

“东南大学的推理优化模型的研究”对应研究对象“东南大学”和研究主题“推理优化模型”。概览、论文、团队三个检索方向都围绕两者，报告沿用同一范围。若问题是“我是东南大学的学生，调研南京大学”，调研对象仅为南京大学。账号与个人资料来源单独展示。此规则覆盖常见中文高校名和明确自述句式，不能确认时沿用原问题。手动指定的范围优先，机构名称本身不能证明论文归属。见[对象识别用例](../../tests/current_change/test_research_target_role.py)与[界面用例](../../frontend/tests/current-target-role.test.tsx)。

<details>
<summary>预览反馈的界面约定与本机验证</summary>

用“东南大学的推理优化模型的研究”复现。独立 Edge 窗口使用隔离的登录和额度数据，预览请求体交给本机实际的 `preview_query_understanding` 处理。在 1110 × 565 窗口，计划顶部由视口内纵坐标 709 移至 164 像素。在 390 × 740 窗口模拟服务返回 503，错误提示由 858 移至 233 像素。两个场景均确认焦点到达结果。计划未抽取独立的实体时显示原始问题。另见[本次交互用例](../../frontend/tests/current-plan-feedback.test.tsx)。

沿用研究工作台的应用外壳、导航、表单流程、详情面板、按钮、输入、选择器、日期、菜单、标签页、卡片、弹窗、状态与加载反馈。问题和操作在前，紧接本次计划或错误，最后是预设、额度和偏好。预览仅展示计划。沿用悬停和按压反馈，滚动定位仅响应用户请求，编辑中保留输入焦点。沿用原色板、字体层级、间距、圆角、设计变量、深浅色、组件状态、字体、图标与组件 API，使用现有的 `--ink`、`--accent`、`--danger` 和预览面板。

本次只调整现有操作的反馈。官网、落地页、作品集、文档、后台、登录、结账流程以及 Hero、功能介绍、定价、CTA、评价、Logo 墙、FAQ、画廊、页脚均无新增用途。表格、树表、筛选、聊天、富文本、看板、文件浏览不参与反馈。无需拖拽、滑动、视差、转场、文字动效、动态背景、3D、插画、视频背景或 UI 音效。沿用现有组件，无需整页、区块、3D、参考改版提示词，亦无需模板命令、检索工具或实现教程。

</details>

在工作区输入“请做一次长程调研，比较不同规模企业的交付周期与延期率，给我长篇报告和 PPTX”。在补充约束里写“员工至少 500 人，年营收不低于 2 亿元”。先核对研究计划中的口径、篇幅和交付格式，再启动。使用 API 时可直接采用[完整请求](../../config/examples/long-research.json)和[HTTP 示例](../../config/examples/research.http)。

| 用户表达 | 系统判断 | 有分歧时怎样处理 |
|---|---|---|
| 调研 20 家大型企业 | 20 家是样本目标，企业规模仍未定义 | 只提示一次可跳过的口径问题。允许按资料披露的定义继续 |
| 2024 年中国储能市场规模是多少 | 2024 是年份，市场规模是待查结果 | 取证后才给金额、币种、年份和范围，证据不足保留缺口 |
| 员工至少 500 人，年营收不低于 2 亿元 | 员工 ≥ 500 人，年营收 ≥ 200,000,000 元 | 两个维度独立，不用收入替代人数 |
| 500 至 1000 人，改为至少 2000 人 | 显式更正以新口径为准 | 相互排斥却无更正关系的条件要求纠正。不同币种不直接拼区间 |
| 平时用简短 PDF，本次要长篇 PPTX | 本次要求优先 | 手动选择和已有模板对应字段优先于本次口述，再按采纳的偏好、系统默认值回退 |
| HTML 或 PPTX | 存在替代关系 | 预览标注冲突，保留当前可用值，可在计划中调整 |

[规模处理](../../app/query_scale.py)记录原文、来源、单位、上下界、是否含等号和是否近似。预览最多显示 12 项，另记省略数量。支持人数、企业样本、活跃用户、营收、融资额、论文数、QPS 等常用指标。识别依赖明确表达，不能替代行业口径确认。补充约束提供给分析和写作，系统不把私有补充自动拼进公开检索词。数值条件用于研究计划和核对，未接入跨行业实体数据库的硬筛选。

[本次交付识别](../../app/delivery_intent.py)处理明确中英文请求、更正、并列、拒绝和歧义。预算建议、预览、创建共用[解析规则](../../app/research_learning.py)。客户端用 `delivery_explicit_fields` 声明手选字段，空列表允许自然语言覆盖表单预填。旧调用者未传该字段时，按实际提交的字段处理。预览返回 `delivery_resolution`，带生效篇幅、选择来源和冲突。带 `query_preview_id` 创建时，配置已经变化则返回 409，重新核对最新计划。历史任务按其冻结快照恢复。

## 怎样收敛和继续

一次研究最多六个视角，所有视角每轮共享三个补证问题。按轮次从不同视角取问题，去掉原问题、已有视角题和重复表达。原文只继承提供已接纳来源的父节点。固定规划丢失视角时，在同一任务、执行和问题解释下保留原题并标为未覆盖。相同焦点且材料未增加时停止重规划。默认连续两轮无新增也停止，默认最多三次修订，接口最多五次。工具、时间与模型预算仍有独立上限。去重依据规范化表达与证据内容版本，不能识别所有语义近似的改写。

普通长篇报告、比较和数据分析在多来源时启用[分批整理与整稿](../../app/long_report.py)。组织研究沿用其分章审核。新流程只用已获准的材料选段，排除仅用于发现的线索。每批最多五份，每份要求连续逐字引文、适用条件和作用。保留原编号和位置，失败批次不计作已完成。来源纳入整理不代表已通读全文，也不代表其结论已得到验证。

编辑器接收各批记录，先给决策依据，再展开条件、差异、反例和后续行动。有可靠对照时可输出对象、条件、结果、出处四列表格，按行接受核验，HTML 和 PowerPoint 保留表格。缺少给定反例、越界引用、重复段落或错误结构触发一次受原额度限制的修订。整稿继续漏掉反例时保留阅读批次并报告原因。完成稿继续使用原有事实、披露、权限和交付检查。

| 故障或冲突 | 第一层处理 | 后续处理和停止点 |
|---|---|---|
| 最终上下文不足 | 先移除分析摘要，再移除逐条改写的发现 | 保留问题、原文、条件、角色和引用。仍装不下就暂停，避免悄悄删去末批 |
| 写作中断、服务端 5xx | 保存已核对批次和用量，避免在响应未知时立即重发 | 按原输入、模型、任务、来源状态和剩余额度复用。核验中断时另行复核同一正文与参考资料 |
| 可选计算不可用、无额度、输出异常 | 保留取证与汇总名额，拒绝额外或重复计算，错误不进入证据 | 可以继续独立取证。无足够材料时保持未完成 |
| 偏好服务超时、记录损坏 | 读取等待上限 2 秒，显式选项仍有效，无效样本不参与统计 | 自动绘图缺少可用方法时回到内置绘图，显式指定的方法仍受原检查 |
| 排版引擎不可用、忙、超时 | 分别返回 503、503、504 和明确原因 | 可重试或重新鉴权请求源码、工程、普通 PDF、Markdown |
| 编译失败、PDF 损坏、超出限制 | 分别返回 422、422、413 | 权限或快照已经变化则停止使用旧稿，不能从缓存绕过服务端检查 |
| 高亮资源加载失败 | 保留等高的纯文本与复制按钮 | 离线 HTML 仍能保留代码 |

查询 `GET /api/v1/research/{session_id}` 的 `long_report_progress` 可查看已完成、总批次、复用数以及已选和总来源数。仅当服务端给出恢复入口时，使用 `POST /api/v1/research/{session_id}/report/resume` 继续写作，或用同一路径下的 `audit/resume` 继续审核。保留原任务预算、截止时间、用户权限和恢复次数限制。普通长篇预设为 240,000 token、24 次工具调用和 2,700 秒。50 份模拟材料演练使用单独的测试额度，不能推定默认套餐可抓取并审核 50 篇全文。

## 导出与设计

在已完成报告的工具栏下载。所有服务端格式都从当前用户获准的阅读快照生成。下列路径接在 `/api/v1/research/{session_id}/` 后。设置中的格式决定交付偏好，实际编译或渲染发生在下载时。

| 入口 | 用途与边界 |
|---|---|
| `report.md` | 可编辑正文、表格、引用和来源 |
| `report.html` | 可离线阅读，带目录、章节、图表与可定位引用 |
| `report.tex` | UTF-8 单文件源码，保留表格和图注 |
| `report.tex.zip` | 带图工程。解压后在工程目录用 XeLaTeX 编译 report.tex 两遍 |
| `report.tex.pdf` | 实际 XeLaTeX 编译，需 CTeX、中文字体。单进程同时最多两次编译，两遍共用 60 秒，校验 PDF 可读性 |
| `report.pdf` | 原有普通 PDF 通道，附录可指定 `?part=appendix` |
| `report.pptx` | 可编辑的宽屏幻灯片。默认最多 32 页，长报告保留首尾及分布在正文中的内容，超出部分放入演讲备注 |

[统一报告内容](../../app/report_publication.py)优先读取完整正文，避免使用截短的页面预览。沿用站点排版，导航和报告工具栏吸顶，支持键盘与移动端定位。离线报告用墨绿色、明亮背景、清晰的章节层级与浅色交替表格。TeX 使用受控模板、转义、私有临时目录、禁止 shell 及限时执行。服务端用 [markdown-it-py 受限解析](https://markdown-it-py.readthedocs.io/en/latest/security.html)、[CTeX](https://ctan.org/pkg/ctex)、[XeTeX](https://www.ctan.org/pkg/xetex) 和现有 python-pptx。保留现有服务栈可复用阅读稿、图表和权限，成本是维护排版与字体，并增加容器体积。

## 随包能力与参考代码

- [研究方法书架](../../resources/research-skills/bookshelf/README.md)随镜像提供 45 项既有适配和 1 项新增的[长程调研与分歧核对](../../resources/research-skills/bookshelf/long-research.md)。按需选用学术检索、跨来源核对、市场分析、图表和报告结构方法。按账号保留修改、停用与删除。默认自动匹配上限 5 项，手选优先。规划、分析、复核和写作分别加载内容，比较参考只进入写作。普通中文长句也会按短语检索现有索引。
- 检索、浏览、内部资料、模型和导出使用原通道。保留已有 MCP 注册与权限代理，按需配置授权的专用数据源。GitHub、Drive、浏览器控制、文件系统和外部写入服务不自动打包或授予权限。来源需要明确归属、可追溯返回值、超时和数据范围。
- [比例计算工具](../../app/metrics_mcp.py)通过 [Python SDK](https://github.com/modelcontextprotocol/python-sdk) 的 stdio 运行，处理[工具错误](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)。仓库提供[可选注册 SQL](../../config/examples/adrs-metrics.sql)，未修改实际部署注册表。使用时由部署者按需注册，在公开普通任务的原问题中单独写一行 `adrs-metrics:compare_rates 10/100 15/100`。只能用本地解释器执行指定模块，输入须逐字匹配。比例从 10% 变为 15%，增加 5 个百分点，相对增长 50%。基线为零时相对增幅无定义。分母为零、分子超出分母、回复缺失或与计数不符均不会成为证据。计算说明的是用户提供的样本，无法证明数据本身真实。结果按内部文档处理，限制模型只接收公开材料时不启用此工具。
- 可复用实现还包括[口径判定](../../app/query_scale.py)、[视角联动](../../app/research_perspectives.py)、[写作与恢复](../../app/agents/report.py)、[离线输出](../../app/report_offline.py)、[排版与工程包](../../app/report_tex.py)、[演示稿](../../app/report_pptx.py)和[格式反馈](../../app/db/presets.py)。

## RSI 与用户习惯

这轮把 RSI 定义为可撤销的反馈改进。用户在研究偏好中主动开启后，按本人成功发起下载的最近 12 个不同完成任务计数。一个任务在窗口内只取第一次选择，TeX 工程计作 TeX。某格式至少出现三次、严格过半且不同于当前偏好时提出建议。用户可采纳、忽略、关闭学习或清空。手选、采纳与清空通过版本控制避免旧页面覆盖新值。浏览器不知道操作系统最终是否写盘，API 反馈属于用户申报。统计不用于更改研究结论、扩大权限或训练模型。

读写 `/api/v1/research/preferences/me`。PUT 为整份设置，保留想继续使用的字段并传入当前 `expected_version`。下载反馈、采纳或忽略走 `POST /api/v1/research/preferences/me/feedback`。采纳和忽略传入 `action`、`format` 与 `expected_version`。服务端校验账号、完成状态、重复记录及版本。已启动研究不随新偏好变化。长期效果需另以建议采纳率、采纳后改回率和实际交付使用数据衡量，目前没有真实用户效果数据。

## 外部实现与选择依据

下表的 GitHub 星标是本次读取页面时的约数。以代码路径、维护状态和能否接入本项目的运行边界判断适用性。

| 实现 | 本轮对应的产品决定 |
|---|---|
| [OpenAI Deep Research](https://openai.com/index/introducing-deep-research/) | 让用户看见来源范围和进度，保留可校正计划，下载时重新核对访问权 |
| [Anthropic 多代理研究架构](https://www.anthropic.com/research/multi-agent-research-system)与[长程任务执行](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents) | 将问题分配与成果压缩分开，保留可继续的阶段状态。ADRS 在既有单一研究图内实现 |
| [微软 Recognizers-Text 中文数值范围](https://github.com/microsoft/Recognizers-Text/blob/master/Specs/Number/Chinese/NumberRangeModel.json#L1-L30) | 借鉴区间边界表达，额外处理指标归属、时间、币种、样本量与目标值 |
| [STORM 视角与知识整理](https://github.com/stanford-oval/storm/blob/main/knowledge_storm/storm_wiki/modules/knowledge_curation.py)和[成稿编辑](https://github.com/stanford-oval/storm/blob/main/knowledge_storm/storm_wiki/modules/article_polish.py)，约 3.2 万星 | 把视角关联到证据，按问题重组正文和开头，增加反例检查、按行核验与章节恢复 |
| [Open Deep Research 澄清分支](https://github.com/langchain-ai/open_deep_research/blob/main/src/open_deep_research/deep_researcher.py#L56-L113)，约 1.27 万星 | 结构化区分澄清和推进。已归档，只作为设计参考。持久化沿用 [LangGraph](https://docs.langchain.com/oss/python/langgraph/persistence) 与现有 PostgreSQL 执行记录 |
| [Mem0 记忆操作](https://github.com/mem0ai/mem0/blob/main/mem0/memory/main.py)，约 7.04 万星 | 参考按主体管理和更新记忆。交付格式是有限枚举，本轮直接存储最近的有效选择，减少跨用户误用和模型调用 |
| [Pandoc 演示文稿写入器](https://github.com/jgm/pandoc/blob/main/src/Text/Pandoc/Writers/Powerpoint/Presentation.hs#L182-L206) | 参考文档结构与演示分页的分工，采用项目内部阅读稿映射到可编辑单元格和备注。没有引入第二套文档转换服务 |

## 本轮验证

下表为同一变更新增用例的分批结果。按项目约定没有运行历史回归。生产模型响应、账户和故障由受控输入提供，独立说明使用真实程序的环节。

| 范围 | 本轮用例 | 核对内容 |
|---|---:|---|
| [规模与追问](../../tests/current_change/test_bounded_research_intent.py) | 31 | 量级、空格、歧义、更正、跨单位范围、无增益与新增材料 |
| [视角传递](../../tests/current_change/test_perspective_continuity.py) | 2 | 有效父来源、降级重规划后保留原题 |
| [交付意图](../../tests/current_change/test_delivery_intent.py) | 29 | 明确请求、排除与替代、手动覆盖、预览后变化、预算与入队参数 |
| [长报告](../../tests/current_change/test_adaptive_long_report.py) | 14 | 50 份选段、后批反例、错误引用、表格逐行核验、预算、503、断点和审核恢复 |
| [方法和计算](../../tests/current_change/test_adaptive_methods.py) | 8 | 实际请求、中文短语、授权、可用额度、重复提案、空返回与断连。真实 PostgreSQL 16 临时表和本地 MCP 子进程 |
| [偏好](../../tests/current_change/test_adaptive_preferences.py) | 2 | 真实 PostgreSQL 临时表与 FastAPI 客户端，两个主体、坏记录、重复上报、版本冲突、采纳和清空 |
| [多格式](../../tests/current_change/test_reviewed_publications.py) | 17 | 真实排版与解包、长稿和宽表、错版或失效拒绝、编译异常、错误码。下载授权使用受控替身 |
| [工作区](../../frontend/tests/current-adaptive-research.test.tsx) | 13 | 导航、交付、偏好和故障交互。另在浏览器核对真实解析器与高亮加载失败后的操作 |

本轮共 116 项。OpenSpec 严格校验、前端 TypeScript、Vite 生产构建和改动文件 ESLint 通过。新增后端模块和用例按对应批次检查 Ruff，涉及历史文件的检查以 Python 3.11 和 F 类诊断为主。旧文件仍有单行复合语句等风格问题。浏览器兼容数据有更新提醒，测试环境的 LangGraph 发出未来默认值变化提醒。研究页分包由 529.20 kB 减到 443.52 kB，高亮资源按需加载。

本机用 XeLaTeX 编译含图项目，用 PowerPoint 检查七页演示稿，用浏览器检查 1360 和 390 像素工作区、窄屏 HTML 和导航。滚动至第五节后工具栏仍在视口，切换视图再返回保留阅读位置。样例位于工作区 `outputs/adaptive-delivery/`，使用虚构试点数据。主要文件有 `pilot.html`、`pilot.md`、`pilot.tex`、`pilot.tex.pdf`、`pilot.pptx`、`illustrated.tex.zip`、`illustrated.tex.pdf`。示例只校验排版与交互。

没有执行真实付费长程研究、生产账号撤权竞态、容器完整构建或多进程并发压测。不能据此声称全部用户意图都可识别、所有编辑输出都可靠，或已证实长期节省成本。

### A2ABreak v1.0 的应用与边界

[统一设计的安全基线](../../openspec/changes/add-adaptive-research-delivery/design.md)列出 11 个条目、原文标题、适用章节和执行位置。以下对应 v1.0 的“工程解决方案”和“验收办法”。这些方案已核对来源，仍需部署验证。

- A2AB-01 技能声明验证与委派准入、A2AB-08 结构化授权请求与权限不放大。验证阶段方法不自行授予 MCP 权限、计数变更与无效服务受阻。图文导出只读当前授权快照。
- A2AB-03 上下文归属与跨租户隔离、A2AB-06 并发状态版本与审批绑定。异主、未完成任务和过期版本拒绝，重复下载只记一票。尚未开展真实生产并发竞争测试。
- A2AB-05 产物分块校验与断流恢复。应用完整快照方案，验证错版拒绝、阅读批次复用、审核正文变更拒绝、损坏 PDF 不交付。
- A2AB-10 委派环路检测与全链预算、A2AB-11 中断任务租约与有界资源回收。验证重复无增益停止、合规补证、工具额度不足、断连与 503 后复用、编译失败与重试。没有做长时间集群租约演练。
- A2AB-02 Agent Card可信密钥与身份绑定和 A2AB-09 多跳主体溯源与凭据防转用无新增跨组织身份交换。A2AB-04 长连接撤权与事件出口鉴权沿用原有 SSE，本轮下载单独鉴权。A2AB-07 Webhook归属验证与受控出站无新增回调。这四项未声称完成新的协议级验证。

### 可复用的工程结论

续写要同时验证分析输入、已保存批次和最终审核正文。普通报告没有组织研究的模块记录，若继续用该记录作为唯一恢复条件，已保存的普通稿会在工作区丢失恢复入口。保存时绑定用户、执行、有效来源、模型和原始输入，恢复时重新检查授权及原预算。增量审核使用编辑正文与确定性参考文献两部分校验。只看见“已保存”不能推断可以恢复。

交付格式的预填值必须和用户手选区分。同一个解析器应服务于预算估算、计划预览和启动。若默认值先序列化成显式字段，后端即使能正确识别问题中的格式要求也不会应用。

## 后续修复记录 · 长程研究与公开检索

2026 年 12 月 12 日在本机 Windows、Python 3.11 和 PostgreSQL 上验证。上文的 116 项属于较早批次。以下记录独立于该批次。

### 执行额度与恢复

用户确认新任务的时长和预算默认无上限。创建时未提供 `budget_limits`，执行快照使用 `unlimited=true`，Token、工具次数、总时长和费用四个上限均为 `null`。建议额度用于手动设置。模型上下文、服务商限流、工具单次超时、授权范围与重试次数各自生效。继续记录实际消耗与在途请求，允许用户暂停或终止。

历史任务保留已授权额度。对于有可恢复检查点且请求已结算的暂停任务，在“调整额度”中选“无上限”并保存，再选择“从检索继续”或“从检查点继续”。接口要求显式提交 `limits: null`、执行编号、版本和请求编号。缺少字段不得解除限制。恢复沿用原始起点和累计用量，已完成节点保留。只重新判定受阻的只读依赖，权限拒绝不重新打开。

- 本机真实预览、创建、状态查询和调度时钟均确认新任务无总时限。使用 PostgreSQL 外层回滚事务并截获派发，没有执行付费研究。
- 旧任务原有 420 秒、60,000 Token 和 12 次请求上限。暂停时已用 4,132 Token，3 个检索节点合计发出 6 次网络请求，没有可用证据。重新查看时原期限已过。回滚事务中先验证续期，再单独验证取消上限。两条路径均重新分派 3 个独立检索操作，保留全部用量。数据库中的原任务仍为暂停。
- 新增用例见 [续期计时](../../tests/current_change/test_continuation_clock.py)、[新建、续期与工作进程](../../tests/current_change/test_open_research_limits.py)、[执行、审核与记账](../../tests/current_change/test_unlimited_runtime.py)、[工作区](../../frontend/tests/current-unlimited-budget.test.tsx) 和 [恢复操作](../../frontend/tests/current-long-task.test.tsx)。含模拟已过 8 天、520 次工具调用的检查点。未进行连续多日运行、付费全程生成或集群并发压测。前端 TypeScript、生产构建、改动文件 ESLint 以及后端 Ruff F 类检查通过。按项目要求未跑历史回归。

### 公开网页与论文

旧任务三个查询各遇到一次 DuckDuckGo 拒绝访问、一次 Bing RSS 无关结果，最后的 Exa MCP 权限检查各发出零次网络请求。诊断按后端、原因与实际次数汇总。普通账号的默认公开搜索可用 Google 新闻 RSS 和 Crossref，显式选定渠道继续受限。只将新闻标题和论文元数据用作发现线索。明确的年份区间映射到 [Crossref 日期过滤](https://www.crossref.org/documentation/retrieve-metadata/rest-api/rest-api-filters/)，按返回日期与作者机构二次筛选。

复用原任务的三条中英文查询，隔离检索历史，以普通用户权限实际请求 5 次，获得 8 条线索，按 URL 去重剩 6 条。检索阶段能识别 [论文标题中的 AI-Based](https://doi.org/10.1109/twc.2024.3381211)，原先的正文筛选却会丢弃这类带连字符的词。修复后首批安排 3 个 DOI。实际读取中，1 个返回[出版页面材料](https://doi.org/10.21203/rs.3.rs-5118942/v1)，另 2 个动态页面没有取得可用正文。已补装 Playwright Chromium Headless Shell，空页面按读取失败处理。以上结果不能证明论文全文可得、成果开源或新闻都在所需时间范围内。

参照 Codex [请求重试](https://github.com/openai/codex/blob/2c8b08b2f00536508cef8f4cc494e56ca9ac7f33/codex-rs/codex-client/src/retry.rs)和 [Retry-After](https://github.com/openai/codex/blob/2c8b08b2f00536508cef8f4cc494e56ca9ac7f33/codex-rs/http-client/src/retry_after.rs) 的思路，在现有 Python 调度器中实现错误分类、指数退避与抖动，保留同一次请求的最初重试时刻。单轮等待超过 60 秒或超出手动时限时跳过本轮重试，实际限流截止仍生效。Codex [托管搜索声明](https://github.com/openai/codex/blob/2c8b08b2f00536508cef8f4cc494e56ca9ac7f33/codex-rs/core/src/tools/hosted_spec.rs)依赖服务端，未引入该托管服务。

新增用例见 [检索和恢复](../../tests/current_change/test_acquisition_continuation.py)、[公开渠道](../../tests/current_change/test_public_search.py)、[服务冷却](../../tests/current_change/test_public_search_cooldown.py) 与 [机构和日期](../../tests/current_change/test_institution_search_focus.py)。

### A2ABreak v1.0 增量核对

沿用[统一设计](../../openspec/changes/add-adaptive-research-delivery/design.md)关联方案的“工程解决方案”和“验收办法”。以下为本次适用位置及核对范围，仍需在实际部署中验证。

| 方案与章节 | 执行位置和验证 |
|---|---|
| A2AB-03 上下文归属与跨租户隔离 §1–3 | 恢复时检查所有者、任务、旧执行和计划编号。实际数据库验证了同一所有者的重绑，未做多租户并发演练。 |
| A2AB-06 并发状态版本与审批绑定 §1–3 | 更新额度按请求编号去重，续跑时加锁复核执行和检查点。验证重复提交、待审批和在途用量。 |
| A2AB-07 Webhook归属验证与受控出站 §2–4 | 没有新回调。沿用受控 HTTPS 读取，逐次记账。核对跳转额度与显式渠道限制。 |
| A2AB-08 结构化授权请求与权限不放大 §1–3 | 仅所有者可解除旧上限。普通账号的公开检索不继承宿主 CLI 身份。核对零请求权限拒绝与渠道选择。 |
| A2AB-10 委派环路检测与全链预算 §1–3 | 不限总额时照常累计用量，保留单步授权。无证据检索补救最多一次，检查点恢复沿用两次上限。验证重复失败、退避时刻和单次上下文。 |
| A2AB-11 中断任务租约与有界资源回收 §1–4 | 区分子操作超时、总时限与工作进程租约。核对租约活跃时拒绝并发续跑、过期租约回收、已有批准额度沿用。 |

本次没有增加技能准入、Agent Card、跨主体委派、事件出口或分块交付。A2AB-01、02、04、05、09 沿用统一设计的评估。
