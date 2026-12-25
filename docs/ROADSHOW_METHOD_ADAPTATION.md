# 路演研究方法：适配、使用与验收

更新：2026-11-30。依据当前工作区、`outputs/roadshow/DeepIntel-Roadshow-Nested-Comparison.pptx` 的第 14—16 页备注及下列固定上游版本。这里记录已接到产品的行为、复用取舍和仍缺的验收；不以功能名称代替论文复现结果。路演第 20—22 页的比较分数、RSI V0—V3 留白保持不变。

## 使用入口与实际消费者

研究配置中的「研究方法」可选 RAPTOR、LATS、Self-RAG、Search-R1、经验与方法积累，并设置本次上限。参数进入 `QueryOptions`，冻结在 `query_understanding.research_methods`；任务详情显示实际执行状态、暂停原因及材料计数。研究视角由同一次 Planner 调用按问题需要生成，简单查询不强制增加视角。

| 方法／来源 | 已实现的链路 | 适配边界与仍缺证据 |
| --- | --- | --- |
| [STORM 论文](https://aclanthology.org/2024.naacl-long.347/)、[Co-STORM 论文](https://aclanthology.org/2024.emnlp-main.554/)；[stanford-oval/storm@fb951af](https://github.com/stanford-oval/storm/tree/fb951af7744dab086e34962e9bc6fe878e145f83)，MIT | `research_perspectives.py` → 原 Planner／计划编译 → 根操作回执 → 同次 Reflection 整理摘要、来源与未解问题 → Analyst／Report 上下文及交互视图。最多六个问题，共享取证；可阅读保留原文、把追问带入已有新研究配置。追加计划和清空临时调度记录保留有效材料，节点输入／范围／owner／task／原文版本改变时旧整理失效。 | 将多视角取证与交互整理映射到现有职责，没有复制上游完整专家 Agent 对话和话轮环境。前后端消费者已接，真实知识整理质量未验收，不能宣称论文全量复现。 |
| [RAPTOR 论文](https://openreview.net/pdf?id=GN921JHCRw)；[parthsarthi03/raptor@7da1d48](https://github.com/parthsarthi03/raptor/tree/7da1d48a7e1d7dec61a63c9d9aae84e2dfaa5767)，MIT | `rag/raptor.py`、`raptor_worker.py`、`research_methods.py` → 原文切片、全局／局部 UMAP、BIC 选择 GMM、软聚类、递归摘要、跨层检索 → Analyst 定位到原文并保留引用编号。任务内树绑定资料、owner、任务、模型版本；摘要意图／结果分别持久化。 | 选择任务内树以复用当前权限、版本与预算，未新增索引服务。仅新增可选 UMAP／scikit-learn 依赖。本机固定操作子进程是为可中止的数值计算所需，不是新 Agent。真实摘要质量和大型语料效果尚未验收。 |
| [LATS 论文](https://proceedings.mlr.press/v235/zhou24r.html)；[LanguageAgentTreeSearch@853d816](https://github.com/andyz245/LanguageAgentTreeSearch/tree/853d81614607dd27433faf17c7b0a7d660f95d22)，MIT | `lats_search.py` → 当前 DAG 依赖门控后的候选动作 → UCT 选择 → 真实工具观察 → 祖先价值回传。原 Planner／补证负责扩展，限制次数、深度、节点；MCP 沿原串行审批路径。 | 回报衡量新取得材料，全文加权；重复正文仅改变抓取时间不会增加回报。没有把材料数量当作事实真值，也未复现论文的任务环境、LM value scorer 或准确率。 |
| [Self-RAG 论文](https://openreview.net/pdf?id=hSyW5go0v8)；[AkariAsai/self-rag@1fcdc42](https://github.com/AkariAsai/self-rag/tree/1fcdc420e48f50a7d7ab1ece5494221b93252e99)，MIT | `native_research.py` → 固定专用模型的 raw completions → 检索 token 概率、相关／支持／效用 token 分数 → 原始资料排序 → 原 Analyst。缺少原生 logprob 明确暂停；模型生成答案不成为证据。 | 这是专用模型推理协议与原文选择适配，未训练模型，也未实现论文所有长文本路径的序列树搜索。协议用例使用受控响应；真实权重、服务兼容性与语义质量未验收。 |
| [Search-R1 论文](https://arxiv.org/abs/2503.09516)；[PeterGriffinJin/Search-R1@598e61b](https://github.com/PeterGriffinJin/Search-R1/tree/598e61bd1d36895726d28a8d06b3a15bed19f5d3)，Apache-2.0 | `search_r1.py` → 原生 Qwen2.5 模板／search-information-answer 循环 → 同一根计划追加一个受控检索 → 匹配回执的实际材料回填 → 原分析和报告流程。重复问题、次数或原预算耗尽停止。 | 路演的训练方向仍与已训练模型推理分开。保留私有原生轨迹用于恢复，不向界面输出隐藏推理；模型 answer 只结束补证，不替代报告。未跑训练、上游基准或真实专用服务。 |
| [Reflexion 论文](https://proceedings.neurips.cc/paper/2023/file/1b44b878bb782e6954cd888628510e90-Paper-Conference.pdf)；[noahshinn/reflexion@218cf0e](https://github.com/noahshinn/reflexion/tree/218cf0ef1df84b05ce379dd4a8e47f17766733a0)，MIT | `research_learning.py` → 同一次 Reflection 调用根据已发生失败生成暂定经验 → 有界任务内记录 → Planner／重规划消费。 | 经验是待验证建议，不能批准资料或增加权限。没有新跨用户记忆服务。实际模型生成的经验是否改善下一次尝试仍需评价。 |
| [AWM 论文](https://proceedings.mlr.press/v267/wang25bx.html)；[agent-workflow-memory@8c0ff8c](https://github.com/zorazrw/agent-workflow-memory/tree/8c0ff8cd11d648c8fceb99e4e42f37e3b75381b1)，Apache-2.0 | 真实成功取证轨迹 → 流程候选／前提／步骤 → 原问题实例化必须重现原动作与依赖 → 前端审阅保存 → 现有 Skill 注册为禁用 v1 → 用户后续启用 → Planner 选择冻结 ID／版本 → 原 DAG 执行。 | 复现原动作是程序接纳条件，不是语义效果认证。保存入口已接 owner、资料版本和一次业务效果；真实数据库持久化、启用后实际研究效果未验收。 |
| [CREATOR 论文](https://aclanthology.org/2023.findings-emnlp.462/)；[qiancheng0/CREATOR@55b794a](https://github.com/qiancheng0/CREATOR/tree/55b794a88761605fb0282dede2f15ba8e519f0e6) | AWM 共用 `WorkflowProgram`：最多六个 search／browser／rag 步骤，固定依赖，仅允许 `{{question}}` 替换；根解释为 PlanNode。拒绝的候选及原因交给下一次已有审核修复。 | 仓库未找到可识别开源许可证，未复制其源码，依据论文独立适配。没有给予生成代码 Python／Shell 宿主执行权；不是上游任意工具代码的等价运行环境，也没有单独自动重试修复调用。 |

以上算法适配均由本项目独立实现，固定源码用于核对契约与方法，没有批量搬入上游框架或生成额外自治 Agent。各库许可证是该固定版本仓库的记录；模型权重和底座模型许可需按实际部署制品分别处理。问题整理与学习候选共用 `retained_material_by_node`：研究范围改变后，旧成功操作不能作为新范围的流程学习依据；清理临时 handoff、追加计划或新增派生可读 URL 时，原回执仍可保留。

## Jev 可选决策后端

兑现总计划 0.1 的已确认偏好，新增 `jev_decisions.py`，接现有资料库 `semantic_comparison` 操作及「我的模型」设置。对照 [TypeSafe 官方 SDK v0.7.6 固定源码](https://github.com/typesafe-ai/typesafe-sdk-python/tree/023fdc925d740a6ab4a7a31488b75c90e6bd289e)、[请求构造](https://github.com/typesafe-ai/typesafe-sdk-python/blob/023fdc925d740a6ab4a7a31488b75c90e6bd289e/src/typesafe_sdk/_core/endpoints.py)、[响应类型](https://github.com/typesafe-ai/typesafe-sdk-python/blob/023fdc925d740a6ab4a7a31488b75c90e6bd289e/src/typesafe_sdk/_core/response_types.py)及 [MIT 许可](https://github.com/typesafe-ai/typesafe-sdk-python/blob/023fdc925d740a6ab4a7a31488b75c90e6bd289e/LICENSE)，独立实现同一公开 wire contract。该 SDK 使用 httpx2 和默认重试；本项目复用已有固定 IP 的 HTTPS 连接、操作记录与截止时间，不引入另一套传输和隐式付费重试。

固定调用 `POST https://api.typesafe.ai/v1/systemone`，共享两段原文和四种判据：等义、部分重叠、不同、不确定。普通 LLM 也消费同一判据。只有本人启用、保存 Jev 密钥并允许所选内部片段外传时选择 Jev；其余情况沿用本人普通模型。每次只选一个后端。Jev 是固定选项判断模型，这个消费者不把它替换进需要自由生成论证、依赖图或最终事实核验的步骤。

设置保存在原 owner 的加密模型配置内，读取仅返回 `has_api_key`；留空复用本人密钥。资料版本／生命周期／第二来源及配置更新时间沿原操作再次检查。请求身份增加 `adrs-passage-comparison-v1` 合同，记录实际服务、模型、原生 input/output token 与置信度；未知费用保持未知。现有操作重入复用保存状态，超时和未知消费不重发、不转普通 LLM。HTTP 错误、重定向、返回其他模型或非法概率不会生成比较结论；低置信度归为“不确定”，保留两个原来源。

默认固定 `jev-1.14.0`，不用会漂移的 latest；版本依据 [官方模型表](https://docs.typesafe.ai/models)。最低置信度默认 0.85，可由本人调整；这只是保守产品阈值，尚未经 ADRS 资料集校准。每段最多 4000 字符，最多一次 HTTP 请求，响应最多 64 KiB，连接使用固定官方主机并复用公开 IPv4／IPv6 检查及地址固定，禁止重定向；请求时限取 40 秒与原操作剩余期限的较小值。现有 120 秒操作、每人并发和历史数量上限保持有效。

新增消费者用例覆盖配置保存／密钥隔离、允许范围选择、原生返回、低置信、模型漂移、非法概率、重定向、私网 DNS、超时和同操作恢复；前端覆盖配置提交与不确定结果阅读。均为受控响应，未使用真实 Jev 密钥或付费服务，也不证明模型语义准确率与费用收益。

## 专用模型与本机计算配置

模型设置沿用 `/api/v1/config/llm` 和现有路由 JSON。普通模型与两个专用模型必须可由同一已配置、冻结的主端点提供；本次没有引入能由模型指定新 URL、密钥或备用端点的通道。单模型 vLLM 进程本身不等于多模型网关。候选模型名必须对应实际服务，不能只把普通聊天模型改名。

Self-RAG 需要兼容 raw `/completions`，保留特殊 token 和停止字符串，并能返回指定 token 的 logprob。参考 [vLLM OpenAI 服务说明](https://docs.vllm.ai/en/stable/serving/online_serving/openai_compatible_server/)及 [CompletionRequest 协议](https://docs.vllm.ai/en/stable/api/vllm/entrypoints/openai/completion/protocol/)。实际服务器版本必须支持 `skip_special_tokens=false`、`include_stop_str_in_output=true`、`logprob_token_ids`；元数据声明不构成服务通过验收的证据。

已通过公开模型配置核对以下固定制品，仅读取配置，未下载权重：

| 制品 | 不可变 revision | 核对的配置 |
| --- | --- | --- |
| [selfrag/selfrag_llama2_7b](https://huggingface.co/selfrag/selfrag_llama2_7b/tree/190261383b0779ff66d2f95a73c7ad267d94b820) | `190261383b0779ff66d2f95a73c7ad267d94b820` | Llama，原配置最大位置 4096；反思 token ID 来自该 revision 的 added_tokens.json。 |
| [PeterJinGo/SearchR1-nq_hotpotqa_train-qwen2.5-7b-em-ppo](https://huggingface.co/PeterJinGo/SearchR1-nq_hotpotqa_train-qwen2.5-7b-em-ppo/tree/713cbe32f48a45a855da9cd09a0d980c2e3166e6) | `713cbe32f48a45a855da9cd09a0d980c2e3166e6` | Qwen2，配置最大位置 131072；采用该 tokenizer 的默认 system／user／assistant 模板。实际可用上下文按服务器限制声明。 |

以下是公开材料任务的路由示例。`ordinary-chat` 代表同一端点上已有的普通聊天模型，必须改为实际名称；示例容量和质量级别是部署声明，必须与实际服务相符。现有普通路由门槛最高要求报告阶段 70000 上下文，复杂研究最低质量级别 3；配置更小的模型会被原路由拒绝。专用模型路由不参与普通聊天或备用路由。若任务含内部／机密材料，只有按实际授权声明的模型和端点数据级别均允许才会执行，不能为通过校验任意抬高声明。

```json
{
  "enabled": true,
  "endpoint_data_classes": ["public"],
  "candidates": [
    {
      "route_id": "ordinary", "provider": "openai", "model": "ordinary-chat",
      "stages": ["planner", "analyst", "reflection", "report", "render"],
      "capabilities": ["text", "json", "stream"], "data_classes": ["public"], "context_tokens": 128000, "quality_tier": 3
    },
    {
      "route_id": "selfrag-native", "provider": "openai", "model": "selfrag/selfrag_llama2_7b",
      "stages": ["analyst"], "capabilities": ["text"], "data_classes": ["public"], "context_tokens": 4096,
      "native_protocol": {
        "method": "self_rag", "prompt_format": "self_rag",
        "model_revision": "190261383b0779ff66d2f95a73c7ad267d94b820",
        "token_ids": {
          "[No Retrieval]": 32000, "[Retrieval]": 32001, "[Continue to Use Evidence]": 32002,
          "[Irrelevant]": 32003, "[Relevant]": 32004,
          "[Utility:1]": 32007, "[Utility:2]": 32008, "[Utility:3]": 32009,
          "[Utility:4]": 32010, "[Utility:5]": 32011,
          "[Fully supported]": 32012, "[Partially supported]": 32013, "[No support / Contradictory]": 32014
        }
      }
    },
    {
      "route_id": "searchr1-native", "provider": "openai",
      "model": "PeterJinGo/SearchR1-nq_hotpotqa_train-qwen2.5-7b-em-ppo",
      "stages": ["planner"], "capabilities": ["text"], "data_classes": ["public"], "context_tokens": 8192,
      "native_protocol": {
        "method": "search_r1", "prompt_format": "qwen2_5_search_r1",
        "model_revision": "713cbe32f48a45a855da9cd09a0d980c2e3166e6", "token_ids": {}
      }
    }
  ]
}
```

RAPTOR 使用现有 `RAG_EMBED_MODEL` 与 `RAG_EMBED_REVISION`。后者必须是该模型的不可变 40 位 revision，模型制品需已在本机缓存，不能填其他模型的 revision。可选数值依赖在 `requirements-research-methods.txt`。计算进程只离线加载模型、禁用远程代码、限制线程，在取消或原任务期限到达时回收；树和输入上限不通过静默截断规避。

启动研究前先检查这些必需的配置声明，缺失返回 `409 research_method_configuration_required` 并指出方法；前端保留原选择供修改。检查不会发起模型推理或下载权重。执行时再次校验当前路由、实际请求上下文与数据权限；意图已保存但付费响应未知时保留暂停，不能重试冒充恢复成功。新路由或模型版本需新任务，不能变更已有任务的冻结语义。

当前主机环境声明普通 `deepseek-chat`，未声明 RAPTOR embedding revision；读取保存模型配置时 PostgreSQL 返回 `ConnectionDoesNotExistError`。因此未确认任何专用模型服务可用。GPU 型号为 RTX 4070 Laptop，不据此推断两套权重能同时装入显存。配置示例是可审阅的接入契约，尚未写入运行配置或部署推理服务。

后续定位的环境差项：最初宿主默认 DSN 指向 5432，项目 Compose 实际映射 5433，恢复后须按真实映射读取。读取该项目容器日志又遇到 Docker Desktop 无法启动；宿主日志记录 WSL 创建虚拟机失败 `0x800705aa`（系统资源不足）。沿现有原生桥调用启动／重启未恢复引擎，本次挂起的重启 CLI 已结束，数据与旧启动请求保留。这是宿主资源阻塞，不能把“Desktop 已运行”当作数据库或部署成功。

## A2ABreak v1.0 增量适用性

应用 Basic Memory `main/engineering/security/a2abreak/a2-abreak-多-agent-安全基线与-11-项方案索引` **v1.0**，引用各方案的「工程解决方案」「验收办法」章节，复用 [既有完整评估](RESEARCH_WORKFLOW_DESIGN.md#9-安全方案与验证状态)。这些是来源核对后的工程建议，仍需项目环境验收，不是官方修复或全项安全通过声明。

| ID／标题 | 本次执行点与验证；不适用项的具体原因 |
| --- | --- |
| A2AB-01 技能声明验证与委派准入 | 原 Skill parser／registry／stage 冻结；WorkflowProgram 工具、模板、依赖边界；Planner 只能调用提供过的 ID／版本。当前新增行为用例验证未授权工具与伪造版本被拒绝。 |
| A2AB-02 Agent Card可信密钥与身份绑定 | 无新增外部 AgentCard 或发现端点；视角和工作流候选不是新身份。沿用既有身份层评估。 |
| A2AB-03 上下文归属与跨租户隔离 | 树、原生轨迹、学习记录绑定 owner／task；资料版本和当前可访问集合复核；保存候选复核根归属。Jev 密钥仅由当前 owner 读取，内部片段需该服务的显式许可。新增行为覆盖跨 owner、变更资料／问题范围、追加计划与重用节点、密钥隔离。 |
| A2AB-04 长连接撤权与事件出口鉴权 | 新状态使用现有认证结果 API／SSE；未新增长连接协议。当前增量用例不代替既有撤权环境验收。 |
| A2AB-05 产物分块校验与断流恢复 | 无新增跨 Agent 分块传输；RAPTOR 子进程固定有界请求／响应。真实资料接纳继续由原工具回执承担。 |
| A2AB-06 并发状态版本与审批绑定 | 原根执行租约和 CAS 检查点；付费意图／响应分开保存；候选保存保持一次业务效果，不覆盖后续已编辑版本。Jev 接原资料操作的配置／资料版本与 request_id，比较合同进入请求身份。当前用例覆盖未知结果不重放、版本拒绝和保存重入。 |
| A2AB-07 Webhook归属验证与受控出站 | 无新增 Webhook，回调归属挑战不适用。Search-R1 提案仍经原网络策略和工具门控；专用研究模型只用同一冻结主端点。Jev 新增固定官方 HTTPS POST，复用全 DNS 地址公开性检查和连接 IP 固定，不接受模型／用户指定 URL 或跟随重定向。已重读本条 v1.0「工程解决方案」「验收办法」；新增用例覆盖端点变更、私网 DNS、重定向与未授权调用，真实网络环境仍待验收。 |
| A2AB-08 结构化授权请求与权限不放大 | 模型文本、视角、反思、摘要和候选都是数据；WorkflowProgram 仅解释为声明的读步骤，无 Shell／任意 Python／新凭据。保存默认禁用。 |
| A2AB-09 多跳主体溯源与凭据防转用 | 无 STS、远程代理凭据或跨 Agent token 转交。SDK 使用当前 owner 原配置；候选程序不携带密钥，模型输出不能指定端点。 |
| A2AB-10 委派环路检测与全链预算 | 研究方法沿同一根 ModelTokenBudget、工具额度和原期限；树层数／节点、搜索次数、程序步骤／经验数量有界。Jev 只占原资料比较操作，一次请求，不默认双判；原生 token 进入原操作用量。新增用例验证费用累计、重复搜索停止、循环依赖拒绝与未知结果无第二派发。 |
| A2AB-11 中断任务租约与有界资源回收 | RAPTOR 任务独占子进程在取消／原期限后 kill＋wait；原生研究 HTTP 挂接现有取消 closer。Jev 固定 HTTP 连接在退出时关闭，调用时限不得超过原操作剩余期限，迟到结果由原版本／状态门拒绝。真实子进程取消和期限用例通过；Jev 网络和数据库的生产崩溃恢复仍待验收。 |

## 验收记录与剩余工作

已运行的仅为本次新增目标行为文件：`test_roadshow_perspectives.py`、`test_roadshow_raptor.py`、`test_roadshow_raptor_worker.py`、`test_roadshow_lats.py`、`test_roadshow_self_rag.py`、`test_roadshow_search_r1.py`、`test_roadshow_learning.py`、`test_roadshow_method_admission.py`、`test_roadshow_jev_decisions.py`，以及五个 `frontend/tests/roadshow-*.test.tsx` 文件。新缺失行为先观察失败，再实现通过；RAPTOR 含真实数值聚类和子进程回收。计数和最近构建记录见 [实施账本](IMPLEMENTATION_LEDGER.md)。受项目约束，未运行历史回归、冒烟、启动／导入／存在性探针、措辞检查或散列比对。

仍须完成：专用模型服务与本机嵌入制品配置后的真实研究；原模型生成的视角、总结、评分、经验及工作流的语义评价；真实数据库候选保存和恢复；已有百篇研究、原 PDF 图像／版式、多格式产物及实际费用的待验收项。固定 Z01—Z07 和 W07 延后状态沿用总计划，不以本轮自动启动训练、换数据库或新增框架。

代码边界也继续保留：任意整段改写的语义对应、无独立材料证据时判据内部的改善识别、通用极长材料拆解、更细 Skill 选择、所有入口的精细费用预测。当前已有逐句／逐材料的有界消费者；这些 P1 泛化方向没有可重现的本轮失败与同范围收益证据，不能因清单列名就新增控制器、跨任务语义缓存或自动接受改写。Jev 的更多研究初判消费者也需具体判断合同与真实质量依据。它们是条件性未实现范围，不记为完成或仅待部署。

执行位置为 Windows 本机。发布的 ADRS Codex Cloud 环境当前 `runnable=false`；既有大量未提交工作没有被整体提交或推送。代码更新可审阅，生产服务未被宣称已更新。
