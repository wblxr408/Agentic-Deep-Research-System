"""
ResearchState definition for LangGraph StateGraph.

===============================================================
五大核心主题在这里的映射
===============================================================

主题 1 - Autonomous Research Workflow:
    - ResearchState.task_status 追踪整个工作流状态
    - 所有节点共享同一个 state，实现工作流端到端

主题 2 - Research DAG Generation:
    - PlanNode/PlanEdge/DAGDefinition 模型
    - research_plan 从静态列表升级为可执行的 DAG
    - 节点支持 depends_on 依赖关系
    - 支持 parallel 并行标记

主题 3 - Tool-driven Multi-Agent Collaboration:
    - ToolCallRecord 追踪每次工具调用
    - 每个子 Agent 有独立的 tool_calls 列表
    - 工具调用有明确的 input_schema 和 output_schema

主题 4 - Long-running Stateful Agent:
    - checkpoint_id 追踪当前检查点
    - session_metadata 存储会话元数据
    - revision_count 追踪重规划次数
    - PostgresSaver 保存完整状态快照

主题 5 - Self-Reflection & Verification:
    - ReflectionResult 模型
    - VerificationDimension 枚举
    - 每个声明有 confidence_score
    - evidence_citations 记录证据引用

===============================================================
"""

from __future__ import annotations

import uuid
from datetime import UTC,datetime
from enum import Enum
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.time import utc_now_naive
from app.research_perspectives import ResearchPerspective


def replace_list(items: list | None = None) -> dict[str, Any]:
    """Explicit reducer directive to replace a list channel instead of appending."""
    return {"__replace__": True, "items": list(items or [])}


def merge_lists(left: list | None, right: list | dict | None) -> list:
    """Merge list state with explicit replacement support for replan/clear resets."""
    if isinstance(right, dict) and right.get("__replace__") is True:
        return list(right.get("items") or [])
    if not left:
        return list(right or [])
    if not right:
        return list(left)
    return [*left, *right]


def merge_evidence_by_id(left: list | None, right: list | dict | None) -> list:
    """Upsert collected evidence by evidence_id so replays never duplicate records."""
    if isinstance(right, dict) and right.get("__replace__") is True:
        return list(right.get("items") or [])
    combined = list(left or [])
    if not right:
        return combined
    index_by_id: dict[str, int] = {}
    for idx, item in enumerate(combined):
        if isinstance(item, dict) and item.get("evidence_id"):
            index_by_id[str(item["evidence_id"])] = idx
    for item in right:
        if isinstance(item, dict) and item.get("evidence_id"):
            key = str(item["evidence_id"])
            if key in index_by_id:
                combined[index_by_id[key]] = item
            else:
                index_by_id[key] = len(combined)
                combined.append(item)
        else:
            combined.append(item)
    return combined


def merge_max_int(left: int | None, right: int | None) -> int:
    """Monotonic counter reducer safe under parallel LangGraph Send fan-out."""
    return max(int(left or 0), int(right or 0))


def merge_crawl_telemetry(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    """Merge multi-wave wide-web crawl telemetry safely across waves and parallel branches."""
    if isinstance(right, dict) and right.get("__replace__") is True:
        return dict(right.get("value") or {})
    if not right:
        return dict(left or {})
    if not left:
        return dict(right)
    # Each plan's search starts at wave one. Old maxima would make the new
    # plan look complete before its own pages have arrived.
    if (left.get("swept_plan_version") and right.get("swept_plan_version")
            and left["swept_plan_version"] != right["swept_plan_version"]):
        return dict(right)
    merged = {**left, **right}
    for key in (
        "wave",
        "max_waves",
        "queries_dispatched",
        "discovered_total",
        "unique_domains",
        "fetched_total",
        "failed_total",
        "elapsed_ms",
    ):
        if key in left or key in right:
            merged[key] = max(int(left.get(key) or 0), int(right.get(key) or 0))
    # Union engines_used preserving order
    engines: list[str] = []
    for item in [*(left.get("engines_used") or []), *(right.get("engines_used") or [])]:
        if isinstance(item, str) and item and item not in engines:
            engines.append(item)
    if engines:
        merged["engines_used"] = engines
    # Merge facets_covered counts monotonically
    left_facets = left.get("facets_covered") or {}
    right_facets = right.get("facets_covered") or {}
    if isinstance(left_facets, dict) or isinstance(right_facets, dict):
        facets = dict(left_facets) if isinstance(left_facets, dict) else {}
        if isinstance(right_facets, dict):
            for fk, fv in right_facets.items():
                facets[fk] = max(int(facets.get(fk) or 0), int(fv or 0))
        merged["facets_covered"] = facets
    # Merge wave_summaries keyed by wave number
    summaries_by_wave: dict[int, dict[str, Any]] = {}
    for entry in [*(left.get("wave_summaries") or []), *(right.get("wave_summaries") or [])]:
        if isinstance(entry, dict):
            w = int(entry.get("wave") or 0)
            summaries_by_wave[w] = entry
    if summaries_by_wave:
        merged["wave_summaries"] = [summaries_by_wave[k] for k in sorted(summaries_by_wave)]
    return merged


def merge_pending_approvals(left: list | None, right: list | dict | None) -> list:
    """Deduplicate pending approvals by approval_id and honor explicit clears."""
    if isinstance(right, dict) and right.get("__replace__") is True:
        return list(right.get("items") or [])
    combined = list(left or [])
    if not right:
        return combined
    seen = {
        str(item["approval_id"]): idx
        for idx, item in enumerate(combined)
        if isinstance(item, dict) and item.get("approval_id")
    }
    for item in right:
        if isinstance(item, dict) and item.get("approval_id"):
            aid = str(item["approval_id"])
            if aid in seen:
                combined[seen[aid]] = item
            else:
                seen[aid] = len(combined)
                combined.append(item)
        else:
            combined.append(item)
    return combined


def merge_mappings(left: dict | None, right: dict | None) -> dict:
    if isinstance(right, dict) and right.get("__replace__") is True:
        return dict(right.get("items") or {})
    return {**(left or {}), **(right or {})}


# ==============================================================
# Enums - 对应各主题中的角色定义
# ==============================================================

class AgentType(str, Enum):
    """工具驱动多 Agent 的角色枚举（主题 3）"""
    PLANNER = "planner"       # DAG 生成器
    SEARCH = "search"          # 搜索工具使用者
    BROWSER = "browser"       # 浏览器工具使用者
    RAG = "rag"              # 检索工具使用者
    MCP = "mcp"              # 受控 MCP 工具使用者
    ANALYST = "analyst"       # 分析工具使用者（内部推理）
    REFLECTION = "reflection"  # 自校验器（主题 5）
    REPORT = "report"        # 报告生成器


class StepStatus(str, Enum):
    """DAG 节点状态（主题 2）"""
    PENDING = "pending"       # 未开始
    RUNNING = "running"       # 执行中
    DONE = "done"           # 已完成
    FAILED = "failed"        # 失败
    SKIPPED = "skipped"      # 跳过（被条件分支排除）


class TaskStatus(str, Enum):
    """自主研究工作流整体状态（主题 1）"""
    PENDING = "pending"       # 等待开始
    RUNNING = "running"       # 执行中
    COMPLETED = "completed"   # 成功完成
    FAILED = "failed"         # 失败
    PAUSED = "paused"        # 暂停（等待人工介入）
    CANCELED = "canceled"


class RuntimeStatus(str, Enum):
    """细粒度运行时状态，用于治理闭环和兼容映射。"""
    PENDING = "pending"
    APPROVED = "approved"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    RETRYABLE_FAILED = "retryable_failed"
    TERMINAL_FAILED = "terminal_failed"
    COMPLETED = "completed"
    CANCELED = "canceled"
    BUDGET_EXHAUSTED = "budget_exhausted"
    ANALYSIS_PAUSED = "analysis_paused"
    REPORT_PAUSED = "report_paused"


class PageType(str, Enum):
    """浏览器提取的页面类型（主题 3 工具设计）"""
    NEWS_ARTICLE = "news_article"
    TECHNICAL = "technical"
    SEARCH_RESULT = "search_result"
    SOCIAL = "social"
    GENERAL = "general"


class VerificationDimension(str, Enum):
    """自校验维度（主题 5）"""
    FACTUALITY = "factuality"           # 事实性
    NUMERICAL_ACCURACY = "numerical"     # 数值准确性
    TEMPORAL_VALIDITY = "temporal"       # 时效性
    SELF_CONSISTENCY = "consistency"     # 自洽性
    COMPLETENESS = "completeness"        # 完整性
    CITATION_COVERAGE = "citation"        # 引用覆盖率


# ==============================================================
# 主题 2 - Research DAG Generation: DAG 结构模型
# ==============================================================

class PlanNode(BaseModel):
    """
    DAG 中的单个节点（研究步骤）。

    对应主题 2：不再是静态的研究步骤列表，而是有依赖关系的有向图节点。
    """
    node_id: str = Field(default_factory=lambda: f"n{uuid.uuid4().hex[:6]}")
    # 节点类型：对应工具驱动中的 Agent 类型
    node_type: Literal["search", "browser", "rag", "mcp", "analyst", "reflection", "report"] | None = None
    # 该节点要执行的具体查询
    query: str = ""
    source_ids: list[str] = Field(default_factory=list,max_length=2)
    perspective_ids: list[str] = Field(default_factory=list, max_length=6)

    @field_validator('source_ids')
    @classmethod
    def source_identifiers(cls,values):
        normalized=[str(uuid.UUID(value)) for value in values]
        if len(set(normalized))!=len(normalized):raise ValueError('duplicate_plan_source_id')
        return normalized
    # 依赖的前置节点（只有在这些节点完成后才能执行）
    depends_on: list[str] = Field(default_factory=list)
    # 是否可以并行执行（与 depends_on 互斥）
    parallel: bool = True
    condition: Literal['always', 'evidence_found', 'no_evidence'] = 'always'
    # 状态
    status: StepStatus = StepStatus.PENDING
    # 重试次数
    retry_count: int = 0
    max_retries: int = 2
    # 超时时间（秒）
    timeout_seconds: int = 300
    # 执行结果
    result: dict | None = None
    # 置信度
    confidence: float = 0.0
    # 最近一次错误
    last_error: str | None = None
    last_error_category: str | None = None
    # 是否为终止性失败
    terminal_failure: bool = False
    # 是否等待审批
    waiting_approval: bool = False

    # ===== 向后兼容字段 =====
    # 兼容旧的 PlanStep 的字段名
    step_id: str | None = Field(default=None)
    description: str | None = Field(default=None)
    assigned_agent: str | None = Field(default=None)
    target_query: str | None = Field(default=None)
    evidence_ids: list[str] = Field(default_factory=list)

    model_config = {"populate_by_name": True}

    @property
    def search_query(self) -> str:
        """兼容旧接口：返回 target_query 或 query"""
        return self.target_query or self.query

    @property
    def agent_type(self) -> str:
        """兼容旧接口：返回 assigned_agent 或 node_type"""
        return self.assigned_agent or self.node_type

    def model_post_init(self, *args, **kwargs) -> None:
        """自动填充兼容字段"""
        # 如果 query 为空但 target_query 有值，则用 target_query
        if not self.query and self.target_query:
            object.__setattr__(self, "query", self.target_query)
        # 如果 node_type 为空但 assigned_agent 有值，则用 assigned_agent
        if not self.node_type and self.assigned_agent:
            object.__setattr__(self, "node_type", self.assigned_agent)
        # step_id alias
        if not self.step_id:
            object.__setattr__(self, "step_id", self.node_id)
        if not self.node_type or not self.query:
            raise ValueError("PlanNode requires either node_type/query or assigned_agent/target_query")


class PlanEdge(BaseModel):
    """
    DAG 中的边（节点间关系）。

    对应主题 2：定义节点之间的执行顺序和条件。
    """
    from_node: str
    to_node: str
    # 边的类型：顺序依赖 / 条件分支
    edge_type: Literal["sequential", "conditional"] = "sequential"
    # 条件表达式（用于条件分支边）
    condition: str | None = None


class DAGDefinition(BaseModel):
    """
    完整的研究 DAG 定义。

    对应主题 2：Planner Agent 生成的"可执行的研究计划图"。
    这是研究计划从"静态配置"到"可执行代码"的升级。
    """
    dag_id: str = Field(default_factory=lambda: f"dag-{uuid.uuid4().hex[:8]}")
    dag_name: str
    created_at: str = Field(default_factory=lambda: utc_now_naive().isoformat())
    nodes: list[PlanNode] = Field(default_factory=list)
    edges: list[PlanEdge] = Field(default_factory=list)
    perspectives: list[ResearchPerspective] = Field(default_factory=list, max_length=6)

    def get_executable_order(self) -> list[list[str]]:
        """
        计算可执行的节点顺序（带环路检测和悬空边防护）。

        返回：[[可并行节点列表], ...]
        """
        nodes_by_id = {n.node_id: n for n in self.nodes}
        effective_deps: dict[str, set[str]] = {
            n.node_id: {dep for dep in n.depends_on if dep in nodes_by_id}
            for n in self.nodes
        }
        for edge in self.edges:
            if edge.from_node in nodes_by_id and edge.to_node in nodes_by_id:
                effective_deps[edge.to_node].add(edge.from_node)

        result: list[list[str]] = []
        processed: set[str] = set()
        remaining = [n.node_id for n in self.nodes]
        while len(processed) < len(remaining):
            batch = [
                nid for nid in remaining
                if nid not in processed and effective_deps[nid] <= processed
            ]
            if not batch:
                raise ValueError("dag_dependency_cycle")
            result.append(batch)
            processed.update(batch)
        return result

    def to_json(self) -> dict:
        """导出为 JSON，用于可视化和调试。"""
        return {
            "dag_id": self.dag_id,
            "dag_name": self.dag_name,
            "nodes": [n.model_dump() for n in self.nodes],
            "edges": [e.model_dump() for e in self.edges],
            "perspectives": [p.model_dump() for p in self.perspectives],
            "execution_order": self.get_executable_order(),
        }


# ==============================================================
# 主题 3 - Tool-driven Multi-Agent: 工具调用追踪
# ==============================================================

class ToolCallRecord(BaseModel):
    """
    单次工具调用的完整记录。

    对应主题 3：追踪每个 Agent 的每个工具调用，
    实现完整的工具调用审计。
    """
    call_id: str = Field(default_factory=lambda: f"call-{uuid.uuid4().hex}")
    # 调用者
    agent_type: AgentType
    # 工具名称
    tool_name: str
    # 输入参数（脱敏处理）
    args: dict[str, Any] = Field(default_factory=dict)
    # 调用时间
    started_at: str = Field(default_factory=lambda: utc_now_naive().isoformat())
    completed_at: str | None = None
    duration_ms: int | None = None
    # 状态
    status: Literal["pending", "running", "success", "error", "timeout"] = "pending"
    # 结果摘要
    result_summary: str | None = None
    # 安全治理元数据（来源、脱敏、审批等）
    safety_json: dict[str, Any] = Field(default_factory=dict)
    # 错误信息
    error: str | None = None
    # 成本
    cost_usd: float = 0.0
    # token 消耗
    tokens_used: int = 0


class ToolInvocationHistory(BaseModel):
    """
    单个 Agent 的工具调用历史。

    对应主题 3：每个子 Agent 有独立的工具调用记录，
    便于分析和优化工具使用效率。
    """
    agent_type: AgentType
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)

    @property
    def total_calls(self) -> int:
        return len(self.tool_calls)

    @property
    def success_count(self) -> int:
        return sum(1 for tc in self.tool_calls if tc.status == "success")

    @property
    def error_count(self) -> int:
        return sum(1 for tc in self.tool_calls if tc.status == "error")

    @property
    def efficiency(self) -> float:
        """工具调用效率：成功调用 / 总调用"""
        if self.total_calls == 0:
            return 0.0
        return self.success_count / self.total_calls

    @property
    def total_duration_ms(self) -> int:
        return sum(tc.duration_ms or 0 for tc in self.tool_calls)


class NodeOutcome(BaseModel):
    """单个 DAG 工具节点的执行结果。"""
    node_id: str
    tool_call_id: str | None = None
    tool_name: str
    status: Literal["success", "retryable_error", "terminal_error", "awaiting_approval", "skipped"]
    error_category: str | None = None
    error_message: str | None = None
    retry_count: int = 0
    tokens_used: int = 0
    cost_usd: float = 0.0
    result_count: int = 0
    approval_request_id: str | None = None


# ==============================================================
# 主题 4 - Long-running Stateful Agent: 状态与检查点
# ==============================================================

class SessionMetadata(BaseModel):
    """
    会话元数据（主题 4）。

    对应主题 4：长生命周期 Agent 的会话上下文，
    存储在检查点中，支持会话恢复。
    """
    session_id: str
    user_query: str
    created_at: str = Field(default_factory=lambda: utc_now_naive().isoformat())
    updated_at: str = Field(default_factory=lambda: utc_now_naive().isoformat())
    completed_at: str | None = None
    # 当前检查点 ID
    checkpoint_id: str | None = None
    # 状态
    status: TaskStatus = TaskStatus.PENDING
    # 重规划计数
    revision_count: int = 0
    max_revisions: int = 3
    # 成本追踪
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    # 错误记录
    error_count: int = 0
    last_error: str | None = None


# ==============================================================
# 主题 5 - Self-Reflection & Verification: 校验模型
# ==============================================================

class ClaimEvidence(BaseModel):
    """
    声明与证据的关联（主题 5）。

    对应主题 5：每个声明都关联到其支撑证据，
    实现可追溯的推理链。
    """
    claim: str
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0, default=0.5)
    is_verified: bool = False
    verification_dimensions: list[VerificationDimension] = Field(default_factory=list)


class Citation(BaseModel):
    """引用记录"""
    citation_id: str = Field(default_factory=lambda: f"cit-{uuid.uuid4().hex[:8]}")
    text: str = ""
    source_url: str | None = None
    source_title: str | None = None
    source_type: Literal["web", "document", "knowledge_base"] = "web"
    # 附加元数据（兼容各 Agent 的字段）
    extracted_evidence: str | None = None
    relevance_score: float = 0.0
    locator:dict|None=None

    @model_validator(mode='after')
    def retained_source(self):
        from app.research_scope import retained_source_id
        source_id=retained_source_id(self.source_url)
        if source_id is None:return self
        locator=self.locator or {}
        refs=[locator[key] for key in ('source_id','source_document_id') if locator.get(key) is not None]
        if self.source_type!='knowledge_base' or not refs or any(str(ref)!=source_id for ref in refs):
            raise ValueError('retained_source_citation_binding_required')
        self.locator={**locator,'source_id':source_id,'source_document_id':source_id,'source_address':self.source_url}
        self.source_url=None
        return self


class SearchResult(BaseModel):
    """搜索引擎结果"""
    url: str
    title: str
    snippet: str
    relevance_score: float = Field(ge=0.0, default=0.0)
    published_date: str | None = None
    domain: str | None = None
    channel: str | None = None
    backend: str | None = None
    collected_at: str | None = None
    candidate_fusion: dict | None = None
    data_governance: dict | None = None


class BrowserResult(BaseModel):
    """浏览器提取结果"""
    url: str
    title: str
    extracted_content: str
    acquisition: dict | None = None
    page_type: PageType = PageType.GENERAL
    citations: list[str] = Field(default_factory=list)
    tokens_extracted: int = 0
    # 兼容 browser.py 传入的字段
    extraction_level: str = "skim"  # snippet | skim | deep
    citation: str | None = None  # 单条引用文本
    error_message: str | None = None
    channel: str | None = None
    backend: str | None = None
    collected_at: str | None = None


class RAGResult(BaseModel):
    """RAG 检索结果"""
    chunk_id: str
    content: str
    score: float = Field(ge=0.0, default=0.0)
    metadata: dict = Field(default_factory=dict)
    citation: Citation | str | None = None
    # 兼容 rag.py 传入的评分字段
    vector_score: float | None = None
    bm25_score: float | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None


# ==============================================================
# 主题 5 - Self-Reflection & Verification: 校验模型
# ==============================================================

class HallucinatedClaim(BaseModel):
    """
    幻觉声明（主题 5）。

    对应主题 5：Reflection Agent 检测出的问题声明。
    """
    claim: str
    severity: Literal["high", "medium", "low"] = "medium"
    reason: str
    suggested_fix: str = ""  # 兼容 reflection.py 的 suggested_action


class ClaimConflict(BaseModel):
    """
    声明间的逻辑冲突（主题 5）。

    对应主题 5：检测出相互矛盾的声明。
    """
    claim_a: str
    claim_b: str
    conflict_description: str


class VerificationResult(BaseModel):
    """
    完整校验结果（主题 5）。

    对应主题 5：Reflection Agent 的输出结构，
    用于决定是否需要重规划。
    """
    total_claims: int = 0
    verified_claims: int = 0
    hallucinated_claims: list[HallucinatedClaim] = Field(default_factory=list)
    conflicts: list[ClaimConflict] = Field(default_factory=list)
    factuality_score: float = Field(ge=0.0, le=1.0, default=0.5)
    consistency_score: float = Field(ge=0.0, le=1.0, default=0.5)
    completeness_score: float = Field(ge=0.0, le=1.0, default=0.5)
    citation_coverage: float = Field(ge=0.0, le=1.0, default=0.5)
    overall_confidence: float = Field(ge=0.0, le=1.0, default=0.5)
    confidence_kind: Literal["model_estimate"] = "model_estimate"
    human_review_status: Literal["not_reviewed"] = "not_reviewed"
    needs_revision: bool = False
    revision_focus: str | None = None

    @property
    def hallucination_rate(self) -> float:
        if self.total_claims == 0:
            return 0.0
        return len(self.hallucinated_claims) / self.total_claims

    @property
    def passes_threshold(self) -> bool:
        return (
            self.overall_confidence >= 0.85
            and self.citation_coverage >= 0.95
            and self.hallucination_rate < 0.05
            and len(self.conflicts) == 0
        )


# VerificationResult 别名（向后兼容）
ReflectionResult = VerificationResult


class ErrorRecord(BaseModel):
    """错误记录"""
    error_id: str = Field(default_factory=lambda: f"err-{uuid.uuid4().hex[:8]}")
    agent: str
    error_type: str
    message: str
    timestamp: str = Field(default_factory=lambda: utc_now_naive().isoformat())
    recoverable: bool = True


# ==============================================================
# 主题 3 - 工具驱动多 Agent: 证据模型
# ==============================================================

class Evidence(BaseModel):
    """
    研究证据（主题 3/5）。

    对应主题 3：工具调用收集的原始证据
    对应主题 5：用于校验和引用追踪
    """
    evidence_id: str = Field(default_factory=lambda: f"ev-{uuid.uuid4().hex[:8]}")
    content: str
    acquisition: dict | None = None
    source_url: str | None = None
    source_title: str | None = None
    source_type: Literal["web", "document", "knowledge_base"] = "web"
    # 来源 Agent
    collected_by: AgentType
    collected_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    # 可信度
    reliability: float = Field(ge=0.0, le=1.0, default=0.7)
    # Token 消耗估计
    tokens_estimate: int = 0
    source_channel: str | None = None
    source_backend: str | None = None

    @property
    def agent_type(self) -> AgentType:
        """Backward-compatible alias for older agent_type readers."""
        return self.collected_by


# ==============================================================
# TypedDict State
# ==============================================================

class ResearchState(TypedDict):
    """
    LangGraph 工作流的核心状态（主题 1）。

    包含五大主题的所有状态：
    - task_status（主题 1）
    - dag（主题 2）
    - tool_histories（主题 3）
    - session（主题 4）
    - verification（主题 5）
    """

    # ===== 主题 1 & 4: 任务与会话 =====
    task_id: str
    user_query: str
    organization_research: dict | None
    query_understanding: dict | None
    planning_policy: dict | None
    plan_manifest: dict | None
    plan_history: list[dict]
    iteration_control: dict | None
    organization_result: dict | None
    created_at: str
    status: str                        # TaskStatus
    session: dict                    # SessionMetadata

    # ===== 主题 2: DAG =====
    dag: dict | None                # DAGDefinition (序列化)
    current_executing_nodes: list[str]  # 当前执行的节点
    completed_nodes: list[str]        # 已完成节点
    node_outcomes: Annotated[list[dict], merge_lists]
    tool_handoffs: dict
    tool_result_envelopes: Annotated[dict, merge_mappings]
    accepted_tool_operations: dict

    # ===== 主题 3: 工具调用历史 =====
    tool_histories: Annotated[list[dict], merge_lists]  # ToolInvocationHistory[]
    collected_evidence: Annotated[list[dict], merge_evidence_by_id]  # Evidence[]
    evidence_ledger: dict  # Derived, DB-owner-bound retained versions; no model edits
    evidence_access_gaps: list[dict]  # Current-use exclusions; original task ledger retained

    # ===== 兼容旧版字段 =====
    search_results: list[dict]
    browser_results: list[dict]
    rag_results: list[dict]
    aggregated_evidence: list[dict]

    # ===== 主题 5: 校验 =====
    verification: dict | None       # VerificationResult
    revision_needed: bool
    revision_count: int

    # ===== 输出 =====
    analysis: str
    analysis_workflow: dict | None  # Root-bound question checkpoints; never an independent allowance
    method_workflow: dict | None  # Private owner-bound method artifacts, including source/version bindings
    research_method_status: dict | None  # Public progress only, without vectors or model material
    retained_synthesis: dict | None  # Completed same-root inputs/results before bounded supplementary collection
    model_routing: dict | None
    final_report: str
    citations: list[dict]
    guardrail_decision: dict | None
    evidence_status: dict | None
    review_status: dict | None
    failure_memory: dict | None
    user_confirmed: bool

    # ===== 可观测性 =====
    agent_trace: Annotated[list[dict], merge_lists]
    guardrail_trace: Annotated[list[dict], merge_lists]
    errors: list[dict]
    crawl_telemetry: Annotated[dict[str, Any], merge_crawl_telemetry]
    wide_search_terms: list[str]  # Task-local query history, never part of public telemetry.
    wide_discoveries: dict[str, str]  # Request identity -> hostname, without raw candidate URLs.
    discovered_urls_count: Annotated[int, merge_max_int]
    fetched_pages_count: Annotated[int, merge_max_int]

    # ===== 治理与运行配置 =====
    use_internal_docs: bool
    rag_group: str | None
    retrieval_policy: dict | None
    runtime_status: str
    budget_state: dict | None
    pending_approvals: Annotated[list[dict], merge_pending_approvals]
    approval_decisions: list[dict]
    output_length: str
    skill_context: dict | None


# ==============================================================
# State Factory
# ==============================================================

def create_initial_state(
    user_query: str,
    task_id: str | None = None,
) -> ResearchState:
    """
    创建初始研究状态（主题 1 & 4）。

    工厂函数，对应主题 1：自主工作流的起点
    对应主题 4：长生命周期会话的初始化
    """
    now = utc_now_naive().isoformat()
    session_id = task_id or str(uuid.uuid4())

    session_meta = SessionMetadata(
        session_id=session_id,
        user_query=user_query,
    )

    return ResearchState(
        task_id=session_id,
        user_query=user_query,
        created_at=now,
        organization_research=None,
        query_understanding=None,
        planning_policy=None,
        plan_manifest=None,
        plan_history=[],
        iteration_control=None,
        organization_result=None,
        status=TaskStatus.PENDING.value,
        session=session_meta.model_dump(),

        dag=None,
        current_executing_nodes=[],
        completed_nodes=[],
        node_outcomes=[],
        tool_handoffs={},
        tool_result_envelopes={},
        accepted_tool_operations={},

        tool_histories=[],
        collected_evidence=[],
        evidence_ledger={},
        evidence_access_gaps=[],
        search_results=[],
        browser_results=[],
        rag_results=[],
        aggregated_evidence=[],

        verification=None,
        revision_needed=False,
        revision_count=0,

        analysis="",
        analysis_workflow=None,
        method_workflow=None,
        research_method_status=None,
        retained_synthesis=None,
        model_routing=None,
        final_report="",
        citations=[],
        guardrail_decision=None,
        evidence_status=None,
        review_status=None,
        failure_memory=None,
        user_confirmed=False,
        use_internal_docs=False,
        rag_group=None,
        retrieval_policy=None,
        runtime_status=RuntimeStatus.PENDING.value,
        budget_state=None,
        pending_approvals=[],
        approval_decisions=[],
        output_length="medium",
        skill_context=None,

        agent_trace=[],
        guardrail_trace=[],
        errors=[],
        crawl_telemetry={},
        wide_search_terms=[],
        wide_discoveries={},
        discovered_urls_count=0,
        fetched_pages_count=0,
    )


def serialize_dag(dag: DAGDefinition) -> dict:
    """将 DAGDefinition 序列化为 dict 用于 TypedDict 存储。"""
    return dag.model_dump()


def deserialize_dag(data: dict) -> DAGDefinition:
    """从 dict 反序列化为 DAGDefinition。"""
    return DAGDefinition.model_validate(data)


# ==============================================================
# Backward Compatibility Helpers
# ==============================================================

def deserialize_steps(data: list[dict]) -> list[PlanNode]:
    """将 dict 列表反序列化为 PlanNode 列表（向后兼容）。"""
    return [PlanNode.model_validate(d) for d in data]


def deserialize_evidence(data: dict) -> Evidence:
    """将 dict 反序列化为 Evidence。"""
    return Evidence.model_validate(data)


# ==============================================================
# Legacy Aliases for backward compatibility
# ==============================================================

class AgentEvent(BaseModel):
    """
    Agent 执行事件（向后兼容）。

    用于 agent_trace，记录每个 Agent 的执行事件。
    """
    agent: str
    event_type: str  # agent_start / agent_complete / tool_start / tool_complete / error
    content: str
    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = Field(default_factory=lambda: utc_now_naive().isoformat())


# PlanStep 是 PlanNode 的别名（向后兼容旧代码）
PlanStep = PlanNode
__all__ = [
    "AgentEvent",
    "AgentType",
    "ClaimConflict",
    "ClaimEvidence",
    "DAGDefinition",
    "Evidence",
    "HallucinatedClaim",
    "NodeOutcome",
    "PageType",
    "PlanEdge",
    "PlanNode",
    "PlanStep",  # alias for backward compat
    "ReflectionResult",  # alias
    "ResearchState",
    "RuntimeStatus",
    "SessionMetadata",
    "StepStatus",
    "TaskStatus",
    "ToolCallRecord",
    "ToolInvocationHistory",
    "VerificationDimension",
    "VerificationResult",
    "create_initial_state",
    "deserialize_dag",
    "deserialize_evidence",
    "deserialize_steps",
    "merge_crawl_telemetry",
    "merge_evidence_by_id",
    "merge_lists",
    "merge_mappings",
    "merge_max_int",
    "merge_pending_approvals",
    "replace_list",
    "serialize_dag",
]

