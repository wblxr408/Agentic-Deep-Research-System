import { uiDefinition, useLocale, t, uiMessage } from '../i18n'
import WorkflowCandidates, { type LearningStatus } from './WorkflowCandidates'
import ResearchKnowledgeMap from './ResearchKnowledgeMap'
import { StatusPill } from './Interface'
import '../card-deck.css'

export interface PlanSummaryProps {
  sessionId?: string
  onFollowUp?: (question: string) => void
  status?: string
  plan?: {
    revision: number
    strategy: string
    reason: string
    plan_version: string
    steps: Array<{
      node_id: string
      node_type?: string
      purpose: string
      query: string
      depends_on: string[]
      condition: string
      parallel: boolean
      perspective_ids?: string[]
    }>
    perspectives?: Array<{
      perspective_id: string
      label: string
      question: string
      rationale: string
      node_ids: string[]
    }>
    adjustments?: Array<{ node_id?: string; reason: string }>
  } | null
  dag?: {
    nodes: Array<{
      node_id: string
      status: string
      last_error?: string | null
      last_error_category?: string | null
      waiting_approval?: boolean
    }>
  }
  history?: Array<{ plan_version: string; revision: number; reason: string; strategy: string }>
  control?: {
    action: string
    reason: string
    no_gain_rounds: number
    revision_count: number
    revision_limit: number
    gap_reasons: string[]
  } | null
  failure?: {
    category: string
    error_type: string
    message: string
    at: string
    checkpoint_seq: number
    interrupted_batch?: string[]
    analysis_status?: string | null
  } | null
  operationalEvents?: Array<{ message: string; error_type: string; at: string; effect: string }>
  methodStatus?: {
    raptor?: {
      status: string
      layers?: number
      node_count?: number
      leaf_count?: number
      selected_sources?: number
      summary_role?: string
      stop_reason?: string | null
      pending_summary?: boolean
    }
    self_rag?: {
      status: string
      considered_sources?: number
      available_sources?: number
      stop_reason?: string | null
      retrieval_decision?: string
    }
    search_r1?: {
      status: string
      rounds?: number
      round_limit?: number
      accepted_sources?: number
      selected_query?: string
      stop_reason?: string | null
    }
    learning?: LearningStatus
    lats?: {
      status: string
      iterations: number
      iteration_limit: number
      stop_reason?: string | null
      selected_node_id?: string | null
      reward_semantics?: string
      observations?: Array<{
        node_id: string
        new_materials: number
        new_full_texts: number
        reward?: number
        meaning?: string
      }>
    }
  } | null
}

const reasons: Record<string, string> = uiDefinition({
  single_pass_selected: '按选择完成单轮研究',
  revision_limit: '已到补证轮次上限',
  no_new_retained_material: '连续补证未保留新材料',
  lats_search_limit: '已到本次分支探索上限',
  repeated_focus_without_new_material: '同一缺口未获新材料，停止补证并进入写作',
  initial_discovery_then_source_reading: '先检索原问题、成果与团队，再沿来源读取正文',
  read_retained_public_sources_before_analysis: '沿已保留线索读取正文',
  no_requested_revision_not_a_truth_certificate: '本轮核对结束',
  specific_evidence_gap: '有具体证据缺口，继续有限补证',
  no_structured_evidence_gap_manual_review_available: '没有可执行的结构化补证问题，保留人工复核入口',
  human_authorization_required: '等待所需操作审批',
  no_accessible_evidence: '没有可用于报告的授权证据',
  tool_not_allowed: '当前工具未获许可',
  condition_not_met: '分支条件不满足',
  dependency_failed: '前置步骤失败',
  mcp_serial_until_trusted_resource_independence_is_declared: '该工具请求按串行执行',
  synthesis_review_and_rendering_owned_by_root_workflow: '综合、审核与交付由根流程执行',
})

export default function ResearchPlanSummary({
  plan,
  dag,
  history,
  control,
  status,
  failure,
  operationalEvents,
  methodStatus,
  sessionId,
  onFollowUp,
}: PlanSummaryProps) {
  useLocale()

  if (
    !plan &&
    !dag?.nodes?.length &&
    !control &&
    !failure &&
    !operationalEvents?.length &&
    !methodStatus?.raptor &&
    !methodStatus?.lats &&
    !methodStatus?.self_rag &&
    !methodStatus?.search_r1 &&
    !methodStatus?.learning
  ) {
    return null
  }

  const live = new Map((dag?.nodes || []).map((node) => [node.node_id, node]))
  const strategyLabels: Record<string, string> = {
    fixed: t('固定'),
    hybrid: t('混合'),
    dynamic: t('动态'),
  }
  const stepList =
    plan?.steps ||
    dag?.nodes?.map((node) => ({
      node_id: node.node_id,
      purpose: node.node_id,
      query: '',
      depends_on: [] as string[],
      condition: 'always',
      parallel: false,
    })) ||
    []
  const stepNameById = new Map(stepList.map((step) => [step.node_id, step.purpose || step.node_id]))
  const translatedPlanReason = plan ? reasons[plan.reason] || plan.reason : ''
  const shortVersion = plan?.plan_version ? plan.plan_version.slice(0, 12) : ''

  return (
    <section className="plan-summary-card" aria-label={t('研究计划与执行状态')}>
      <div className="plan-summary-head">
        <h3>
          {t('研究计划 · ')}
          {strategyLabels[plan?.strategy || ''] || t('历史任务')}
        </h3>
        {plan && (
          <span className="plan-version-chip" title={plan.plan_version}>
            {t('第 {0} 版', plan.revision)}
            {shortVersion ? ` · ${shortVersion}` : ''}
          </span>
        )}
      </div>

      {plan && translatedPlanReason && (
        <p style={{ margin: 0, fontSize: 13, color: 'var(--muted)' }}>
          {t('第 {0} 版：{1}', plan.revision, translatedPlanReason)}
        </p>
      )}

      {failure && status === 'failed' && (
        <div role="alert" className="plan-failure-box">
          <p style={{ margin: 0, fontWeight: 600 }}>
            {t('研究执行中断：')}
            {uiMessage(failure.message) || failure.category}
          </p>
          {!!failure.interrupted_batch?.length && (
            <p style={{ margin: 0 }}>
              {t('中断步骤：')}
              {failure.interrupted_batch
                .map((id) => stepNameById.get(id) || id)
                .join('、')}
            </p>
          )}
          <p style={{ margin: 0, fontSize: 12, color: 'var(--muted)' }}>
            {t('最后保存进度：')}
            {failure.checkpoint_seq} · {failure.at} · {failure.error_type}
          </p>
          <p style={{ margin: 0, fontSize: 12, color: 'var(--muted)' }}>
            {t('材料、分析与用量已保存。')}
          </p>
        </div>
      )}

      {!!operationalEvents?.length && (
        <details>
          <summary>
            {t('运行通知（')}
            {operationalEvents.length}）
          </summary>
          <p style={{ fontSize: 12, color: 'var(--muted)' }}>
            {t('研究结果已保存，以下事件保留在运行记录中。')}
          </p>
          {operationalEvents.map((event, index) => (
            <p key={index} style={{ fontSize: 12, overflowWrap: 'anywhere' }}>
              {event.at} · {event.error_type} · {event.message}
            </p>
          ))}
        </details>
      )}

      {methodStatus?.learning && (
        <WorkflowCandidates value={methodStatus.learning} sessionId={sessionId} status={status} />
      )}

      {methodStatus?.search_r1 && (
        <section aria-label={t('专用模型补证进度')} className="plan-method-card">
          <h4>{t('补证问题')} · Search-R1</h4>
          <p>
            {t(
              '已提出 {0} / {1} 轮补证，接纳 {2} 份材料',
              methodStatus.search_r1.rounds || 0,
              methodStatus.search_r1.round_limit || 0,
              methodStatus.search_r1.accepted_sources || 0
            )}
          </p>
          {methodStatus.search_r1.status === 'awaiting_acquisition' && (
            <p>{t('等待原计划执行检索：{0}', methodStatus.search_r1.selected_query || '')}</p>
          )}
          {methodStatus.search_r1.status === 'ready' && (
            <p>{t('补证阶段结束，继续分析与原文审核。')}</p>
          )}
          {methodStatus.search_r1.stop_reason === 'repeated_query' && (
            <p>{t('检索问题重复，已停止继续循环。')}</p>
          )}
          {methodStatus.search_r1.stop_reason === 'round_limit' && (
            <p>{t('已到补证轮次上限，未解决的问题保留。')}</p>
          )}
          {methodStatus.search_r1.status === 'paused' && (
            <p role="alert">
              {methodStatus.search_r1.stop_reason === 'native_model_route_unavailable'
                ? t('需要管理员配置固定版本的专用模型，研究进度已保留。')
                : t('专用模型补证已暂停：{0}', methodStatus.search_r1.stop_reason || t('等待处理'))}
            </p>
          )}
        </section>
      )}

      {methodStatus?.self_rag && (
        <section aria-label={t('原文选择进度')} className="plan-method-card">
          <h4>{t('原文选择')} · Self-RAG</h4>
          <p>
            {t(
              '已评分 {0} 份原文，当前保留 {1} 份材料',
              methodStatus.self_rag.considered_sources || 0,
              methodStatus.self_rag.available_sources || 0
            )}
          </p>
          <p style={{ fontSize: 12, color: 'var(--muted)' }}>
            {t('专用模型分数用于选择材料，事实仍以原文审核为准。')}
          </p>
          {methodStatus.self_rag.retrieval_decision === 'native_retrieval_declined' && (
            <p>{t('模型未请求额外评分，继续分析已取得的材料。')}</p>
          )}
          {methodStatus.self_rag.status === 'paused' && (
            <p role="alert">
              {methodStatus.self_rag.stop_reason === 'native_model_route_unavailable'
                ? t('需要管理员配置固定版本的专用模型，研究进度已保留。')
                : t('原文选择已暂停：{0}', methodStatus.self_rag.stop_reason || t('等待处理'))}
            </p>
          )}
        </section>
      )}

      {methodStatus?.lats && (
        <section aria-label={t('分支探索进度')} className="plan-method-card">
          <h4>{t('分支探索')} · LATS</h4>
          <p>
            {t('已探索 {0} / {1} 个步骤', methodStatus.lats.iterations, methodStatus.lats.iteration_limit)}
          </p>
          <p style={{ fontSize: 12, color: 'var(--muted)' }}>
            {t('依据新取得的材料安排后续步骤；资料数量不代表结论正确。')}
          </p>
          {methodStatus.lats.selected_node_id && (
            <p>{t('当前选择：{0}', methodStatus.lats.selected_node_id)}</p>
          )}
          {methodStatus.lats.status === 'stopped' && (
            <p role="status">{t('已到探索上限，保留未完成问题。')}</p>
          )}
          {methodStatus.lats.status === 'ready' && (
            <p role="status">{t('本轮没有待执行的取证分支，继续分析已保留材料。')}</p>
          )}
          {methodStatus.lats.status === 'waiting' && (
            <p role="status">{t('等待原计划中的有限重试。')}</p>
          )}
          {!!methodStatus.lats.observations?.length && (
            <details>
              <summary>{t('已取得材料')}</summary>
              {methodStatus.lats.observations.map((row, index) => (
                <p key={index}>
                  {t('{0}：新增 {1} 份材料，其中全文 {2} 份', row.node_id, row.new_materials, row.new_full_texts)}
                </p>
              ))}
            </details>
          )}
        </section>
      )}

      {methodStatus?.raptor && (
        <section aria-label={t('跨资料整理进度')} className="plan-method-card">
          <h4>{t('跨资料整理')} · RAPTOR</h4>
          <p>
            {t('已保留 {0} 个原文片段、{1} 层主题摘要', methodStatus.raptor.leaf_count || 0, methodStatus.raptor.layers || 0)}
          </p>
          <p style={{ fontSize: 12, color: 'var(--muted)' }}>
            {t('摘要仅用于定位材料，结论仍由原文核对。')}
          </p>
          {methodStatus.raptor.status === 'paused' && (
            <p role="alert">
              {methodStatus.raptor.stop_reason === 'raptor_summary_recovery_required'
                ? t('上次摘要调用的结果尚未确认，已保留用量并暂停，避免重复调用。')
                : methodStatus.raptor.stop_reason === 'raptor_model_or_dependency_unavailable'
                  ? t('本机缺少分层整理所需的模型或依赖，已保留研究进度。')
                  : methodStatus.raptor.stop_reason === 'raptor_embedding_revision_required'
                    ? t('需要管理员配置固定版本的本机嵌入模型，研究进度已保留。')
                    : methodStatus.raptor.stop_reason === 'raptor_leaf_limit_exceeded'
                      ? t('材料超过片段上限，请缩小样本或提高上限后重新研究。')
                      : t('分层整理已暂停：{0}', methodStatus.raptor.stop_reason || t('等待处理'))}
            </p>
          )}
        </section>
      )}

      {!!plan?.perspectives?.length && (
        <section aria-label={t('研究视角')} style={{ display: 'grid', gap: 10 }}>
          <div>
            <h4 style={{ margin: 0, fontWeight: 600 }}>{t('研究视角')}</h4>
            <p style={{ margin: '4px 0 0', fontSize: 12, color: 'var(--muted)' }}>
              {t('围绕同一问题组织取证，共享材料并保留未解问题。')}
            </p>
          </div>
          <ul
            style={{
              listStyle: 'none',
              margin: 0,
              padding: 0,
              display: 'grid',
              gap: 8,
              gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))',
            }}
          >
            {plan.perspectives.map((perspective) => {
              const completed = perspective.node_ids.filter((id) =>
                ['done', 'completed'].includes(live.get(id)?.status || '')
              ).length
              return (
                <li key={perspective.perspective_id} className="plan-method-card">
                  <p style={{ fontWeight: 600 }}>{perspective.label}</p>
                  <p>{perspective.question}</p>
                  <p style={{ fontSize: 12, color: 'var(--muted)' }}>{perspective.rationale}</p>
                  <p style={{ marginTop: 4, fontSize: 12 }} role="status">
                    {perspective.node_ids.length
                      ? t('已完成取证步骤 {0} / {1}；结论仍需核对', completed, perspective.node_ids.length)
                      : t('尚无可执行取证步骤')}
                  </p>
                </li>
              )
            })}
          </ul>
          {sessionId && (
            <ResearchKnowledgeMap
              key={sessionId}
              sessionId={sessionId}
              planVersion={plan.plan_version}
              status={status}
              onFollowUp={onFollowUp}
            />
          )}
        </section>
      )}

      <ol className="plan-step-list">
        {stepList.map((step) => {
          const current = live.get(step.node_id)
          const rootStage = 'node_type' in step && step.node_type === 'analyst'
          const stepStatus =
            ['canceled', 'failed'].includes(status || '') &&
            (!current || ['pending', 'running'].includes(current.status))
              ? status === 'canceled'
                ? 'canceled'
                : 'failed'
              : rootStage
                ? status === 'completed'
                  ? 'completed'
                  : 'pending'
                : current?.status || 'unknown'
          const statusLabel =
            ['canceled', 'failed'].includes(status || '') &&
            (!current || ['pending', 'running'].includes(current.status))
              ? status === 'canceled'
                ? t('任务已取消，保留最后步骤记录')
                : t('执行已中断，保留最后步骤记录')
              : rootStage
                ? status === 'completed'
                  ? t('根流程已交付报告')
                  : t('由根流程在取证后执行')
                : undefined
          const depNames = step.depends_on.map((id) => stepNameById.get(id) || id)

          return (
            <li key={step.node_id} className="plan-step-item">
              <div className="plan-step-top">
                <strong>{step.purpose}</strong>
                <StatusPill status={stepStatus} label={statusLabel} />
              </div>
              {step.query && (
                <p style={{ margin: 0, fontSize: 12.5, overflowWrap: 'anywhere' }}>{step.query}</p>
              )}
              <div className="plan-step-meta">
                <span>
                  {depNames.length ? t('前置：{0}', depNames.join('、')) : t('无前置步骤')}
                </span>
                <span>·</span>
                <span>{step.parallel ? t('允许有界并行') : t('串行')}</span>
                {step.condition !== 'always' && (
                  <>
                    <span>·</span>
                    <span>{t('条件：{0}', step.condition)}</span>
                  </>
                )}
              </div>
              {current?.last_error_category && (
                <p style={{ margin: 0, fontSize: 12, color: 'var(--warning)' }}>
                  {reasons[current.last_error_category] || current.last_error_category}：
                  {current.last_error}
                </p>
              )}
            </li>
          )
        })}
      </ol>

      {!!plan?.adjustments?.length && (
        <details>
          <summary>{t('计划调整及约束原因')}</summary>
          {plan.adjustments.map((item, index) => (
            <p key={index} style={{ fontSize: 12.5 }}>
              {(item.node_id && stepNameById.get(item.node_id)) || item.node_id} ·{' '}
              {reasons[item.reason] || item.reason}
            </p>
          ))}
        </details>
      )}

      {control && (
        <p className="plan-control-bar">
          {control.action === 'replan'
            ? t('继续补证')
            : control.action === 'pause'
              ? t('等待处理')
              : t('本轮停止')}
          ：{reasons[control.reason] || control.reason}
          {t('。已补证')}
          {control.revision_count}/{control.revision_limit}
          {t('轮；无新材料')}
          {control.no_gain_rounds}
          {t('轮。')}
        </p>
      )}

      {!!history?.length && (
        <details>
          <summary>
            {t('计划历史（')}
            {history.length}
            {t('版）')}
          </summary>
          {history.map((item) => (
            <p key={item.plan_version} style={{ fontSize: 12.5 }}>
              {t('第 {0} 版：{1}', item.revision, reasons[item.reason] || item.reason)} ·{' '}
              {strategyLabels[item.strategy] || item.strategy}
            </p>
          ))}
        </details>
      )}
    </section>
  )
}
