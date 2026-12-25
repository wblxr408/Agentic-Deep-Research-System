# Design

## Context

普通报告在 ReportAgent 内一次装入约 60 KB 的候选上下文，组织研究已有分章组装与审核。当前编排器允许有限轮重规划，方法书架有 45 项适配，个人预设已有所有者和版本。部分选择在前端被写死为默认值。历史设计要求恢复使用原任务实际配置，报告正文不夹带运行记录。

## Goals / Non-Goals

用户可以从一条有歧义的研究需求走到一组可复核、可继续编辑的成品，并决定下一次默认值。沿用 Python、React、PostgreSQL 与现有单研究图。没有新远端 Agent、自动改写生产提示词、模型自训练或后台观察器。RSI 在这里指反馈驱动的可逆改进。

## Decisions

1. [Open Deep Research 的澄清分支](https://github.com/langchain-ai/open_deep_research/blob/main/src/open_deep_research/deep_researcher.py#L56-L113)和 [STORM 的视角管理](https://github.com/stanford-oval/storm/blob/main/knowledge_storm/storm_wiki/modules/knowledge_curation.py)提供分工参考。预览用结构化 scale 记录数值、来源和边界。仅定性且影响选择时提出一个可跳过的问题，支持更正。追问按任务共享有限名额，重复焦点没有新材料时提前停止。公开检索不自动加入私有补充。
2. 参考 [Anthropic 的分工压缩](https://www.anthropic.com/research/multi-agent-research-system)、[LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence) 与 [STORM 的整稿编辑](https://github.com/stanford-oval/storm/blob/main/knowledge_storm/storm_wiki/modules/article_polish.py)。普通长稿将受权原文分批组织，逐批提取可引用事实、条件与反例，再全局编辑，将来源编号绑定本批原文。分批保存，变更输入后重建受影响内容。共用 report 额度与时限，失败明确标记。组织研究沿用已有分章编写审核。
3. 导出从报告阅读快照取数。服务端下载 report.md、report.html、report.tex、report.tex.pdf、report.pptx 及原有 report.pdf。使用 [markdown-it-py 的受限解析](https://markdown-it-py.readthedocs.io/en/latest/security.html)、现有 python-pptx 和 [CTeX](https://ctan.org/pkg/ctex) + XeLaTeX。相对 [Quarto](https://quarto.org/docs/output-formats/pdf-engine.html) 全套发行，直接调用引擎可沿用图表、布局、权限、错误模型，减少迁移和维护。代价是自行管理字体、分页和转义，容器安装中文 TeX 成本较高。限时、禁 shell、禁自动安装、临时隔离。缺引擎、编译失败和超时分别报告。保留原 HTML 交互通道。沿用工作区排版与主题，第二行吸顶，窄屏紧凑导航，计划内补充规模。
4. 个人偏好沿用 preferences/me。用户开启后仅保存最近有限个任务的格式选择。同任务去重，至少三个独立样本且过半才建议。采用或忽略需要当前版本，关闭清空统计。显式字段优先，新任务冻结结果。相较 [Mem0](https://github.com/mem0ai/mem0) 通用语义记忆，枚举计数可解释、可删除，无需网络、嵌入库和额外主机。已有失败经验及待审方法仍走原注册流程。
5. 默认随附可审查的方法文本和参考请求。检索、浏览和授权语料沿用已有通道。可选本机 MCP 服务只比较用户单独一行声明的两个比例，要求本次公开任务、已配置信任的本地只读服务、阶段许可和原始计数一致。运行时再次核对配置、输入与返回值。采用 [MCP 工具协议](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) 的失败语义，断连、空输出和工具错误均不产生证据。性能、峰值资源、长期成本和真实偏好改善率待部署测量。

### 冲突与降级

- 任务内手选字段和模板优先，其次为当次明确表达、采纳的默认值、产品默认值。预览和创建使用同一解析规则，配置变化时以最新预览为准。历史快照沿用原生效值。
- 规模预览上限 12 个量，视角至多 6 个，每轮共享 3 个后续问题。新原文只继承已接纳父节点的关联。重规划缺少视角时保留同一执行的原题并清空旧覆盖。
- 普通长报告每批最多 5 份，保留逐字选段和原编号。整稿缺少反例或结构不合法，最多再编辑一次。传输中断不自动重复扣费请求。原有根预算、审批、时间和续写次数约束继续生效。
- 同一完成稿输出独立 TeX 及含图工程 report.tex.zip。排版失败时允许重新鉴权后请求其他格式。版本或权限变化后拒绝继续使用旧快照。
- 实际验证结果和未覆盖范围见[交付记录](../../../docs/acceptance/adaptive-research-delivery-20261212.md)。

### 安全基线

依据 [A2ABreak v1.0](<C:/Users/wblxr/basic-memory/engineering/security/a2abreak/A2ABreak 多Agent安全基线与11项方案索引.md>)，引用本地实验性方案的“工程解决方案”与“验收办法”。以下为控制点和本次目标，实际结果见交付记录，未覆盖项保留待验证状态。

| 条目 / 版本 / 章节 | 控制点与验证 |
|---|---|
| [A2AB-01 技能声明验证与委派准入](<C:/Users/wblxr/basic-memory/engineering/security/a2abreak/solutions/A2AB-01 技能声明验证与委派准入.md>) / v1.0 / 工程解决方案 | 书架解析及阶段工具交集。验证方法可加载且无新增授权。 |
| [A2AB-03 上下文归属与跨租户隔离](<C:/Users/wblxr/basic-memory/engineering/security/a2abreak/solutions/A2AB-03 上下文归属与跨租户隔离.md>) / v1.0 / 工程解决方案 | 偏好、任务下载、临时稿按认证主体取数。验证他人任务不可投票。 |
| [A2AB-05 产物分块校验与断流恢复](<C:/Users/wblxr/basic-memory/engineering/security/a2abreak/solutions/A2AB-05 产物分块校验与断流恢复.md>) / v1.0 / 工程解决方案 | 采用第 4 条完整快照方案。导出不拼接 SSE 文本，验证版本错配时拒绝交付。 |
| [A2AB-06 并发状态版本与审批绑定](<C:/Users/wblxr/basic-memory/engineering/security/a2abreak/solutions/A2AB-06 并发状态版本与审批绑定.md>) / v1.0 / 工程解决方案 | 偏好更新串行化并比较版本，验证重复下载一次生效、陈旧写入冲突。 |
| [A2AB-08 结构化授权请求与权限不放大](<C:/Users/wblxr/basic-memory/engineering/security/a2abreak/solutions/A2AB-08 结构化授权请求与权限不放大.md>) / v1.0 / 工程解决方案 | 选择格式不能扩大数据范围，编译器接收受控模板和转义文本。检视下载鉴权和编译边界。 |
| [A2AB-10 委派环路检测与全链预算](<C:/Users/wblxr/basic-memory/engineering/security/a2abreak/solutions/A2AB-10 委派环路检测与全链预算.md>) / v1.0 / 工程解决方案 | 规划器按重复焦点、增益和原预算收敛。检查相同缺口、合法补证及多批写作。 |
| [A2AB-11 中断任务租约与有界资源回收](<C:/Users/wblxr/basic-memory/engineering/security/a2abreak/solutions/A2AB-11 中断任务租约与有界资源回收.md>) / v1.0 / 工程解决方案 | 沿用运行截止时间，单次编译超时清理，验证中断后复用与编译失败。 |

A2AB-02 Agent Card可信密钥与身份绑定、A2AB-09 多跳主体溯源与凭据防转用没有对应跨组织身份链。A2AB-04 长连接撤权与事件出口鉴权沿用现有 SSE，此增量采用单次鉴权下载。A2AB-07 Webhook归属验证与受控出站没有新增回调。以上各项均据 v1.0 索引的对应方案，不代表已通过部署验证。

## Risks / Trade-offs

统计量缺单位或混用指标时宁可标未定。长文多次模型请求提高成本，须持续保存进度，不能用成功批次数冒充结论覆盖。格式选择只是偏好信号，最终由本人决定。正文和插图需分别处理离线支持与版面限制。

## Migration Plan

先部署兼容可选字段、方法资源和下载路由的后端，安装中文 TeX 环境后再开启编译入口，随后更新工作区。回滚先恢复前端，再撤回新增路由和适配器，保留项目已有的任务与冻结记录。
