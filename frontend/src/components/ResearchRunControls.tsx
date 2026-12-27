import { uiDefinition, useLocale, t, uiMessage, systemMessage } from '../i18n'
import { useRef, useState } from 'react'
import { Icon, Modal } from './Interface'
import { ConfirmDialog } from './ConfirmDialog'
import { safeJson } from './http'
import ResearchSourceEditor, { type SourceAdjustment } from './ResearchSourceEditor'
import { TaskBudgetEditor } from './ResearchBudgetPicker'
import EvidenceDiscussion, {type Discussion, type DiscussionReply} from './EvidenceDiscussion'

export type SynthesisStage = 'analysis' | 'report' | 'audit' | 'supported'

export interface RunControlState {
  pause_diagnosis?: {
    discussion?: Discussion | null
    reason?: string
    summary: string
    phase: string
    next_step: string
    action: string
    action_label?: string
    findings: Array<{ text: string; detail: string }>
    blockers: string[]
    diagnosis_complete?: boolean
    automatic_recovery: {
      attempts: number
      limit: number
      status: string
      eligible: boolean
      policy_attempts?: number
      policy_limit?: number
      action?: string
    }
  } | null
  session_id: string
  execution_id?: string | null
  status: string
  runtime_status?: string | null
  stop_reason?: string | null
  user_control?: { state?: string } | null
  dispatch_status?: string | null
  source_adjustments_available?: boolean
  analysis_recovery_available?: boolean
  report_recovery_available?: boolean
  audit_recovery_available?: boolean
  publication_finalization_available?: boolean
  analysis_billing_recovery_available?: boolean
  interruption_recovery_available?: boolean
  interruption_recovery_reason?: string
  budget_recovery_available?: boolean
  budget_state?: { hard_stop_reason?: string | null; model_stop_reason?: string | null } | null
}

const reasons: Record<string, string> = uiDefinition({
  final_report_needs_revision: '报告内容需要修订',
  final_audit_budget_exhausted: '报告核对额度已用完',
  insufficient_context_budget: '当前分析的上下文额度不足',
  analysis_output_incomplete: '当前问题尚未分析完整',
  analysis_provider_unavailable: '模型服务暂时不可用',
  model_output_limit: '本次模型输出达到长度上限',
  token_limit: 'Token 额度已用完',
  cost_limit: '费用额度已用完',
  wall_clock_limit: '任务执行期限已到',
  tool_call_limit: '工具调用次数已用完',
  user_requested_pause: '由你暂停',
  final_audit_reservation_not_released: '报告核对尚未完成',
  awaiting_approval: '等待你的确认',
  llm_stream_interrupted: '模型输出连接中断',
  workflow_error: '执行遇到错误',
  worker_lease_expired: '研究执行已中断',
  execution_interrupted: '研究执行已中断',
  execution_deadline_expired: '原研究期限已结束',
})

const errors: Record<string, string> = uiDefinition({
  pause_execution_changed_reload: '任务已变化，请刷新。',
  pause_task_not_running: '任务当前不在运行。',
  resume_execution_changed_reload: '任务已变化，请刷新。',
  report_checkpoint_changed: '任务已变化，请刷新。',
  report_checkpoint_not_recoverable: '当前任务没有可继续的报告检查点。',
  report_original_allowance_exhausted: '原任务的额度或期限已用完，无法继续生成报告。',
  resume_checkpoint_changed: '进度已变化，请刷新。',
  resume_checkpoint_not_recoverable: '当前进度无法直接继续，请调整后重新开始。',
  resume_original_allowance_exhausted: '原任务额度或期限已用完，请调整后重新开始。',
  resume_receipts_pending: '上一步的用量仍在结算，请稍后继续。',
  resume_sources_changed: '资料访问已变化，请调整后重新开始。',
  resume_original_deadline_unavailable: '原任务的期限记录不完整，请重新开始。',
  resume_interruption_not_available: '当前没有可接续的取证边界，请刷新执行状态。',
  source_adjustment_checkpoint_unavailable: '这个进度无法再调整取证资料。',
  source_adjustment_read_unavailable: '本次任务剩余时间、读取次数或权限不足。',
  source_adjustment_evidence_not_retained: '选择中包含当前任务不可排除的资料，请刷新资料列表。',
  source_adjustment_conflicting_actions: '同一资料不能同时补充和排除。',
  source_adjustment_already_attempted: '本任务已尝试读取该链接，请尝试同一论文的其他公开入口。',
  source_adjustment_no_change: '所选链接已在原计划中。',
  source_adjustment_limit: '本次调整超过任务剩余的取证容量。',
  domain_blocked: '来源地址不是可读取的 HTTPS 公共地址。',
  source_out_of_scope: '此来源超出了本次研究的来源范围。',
  private_context_network_query_not_authorized: '这份来源未获当前任务的公开读取许可。',
  model_routing_configuration_changed: '原任务的模型配置已变化，请恢复对应设置。',
})

export default function ResearchRunControls({
  value,
  onRefresh,
  onResumed,
  onRestart,
  onSynthesis,
  onNavigate,
  synthesisBusy,
}: {
  value: RunControlState
  onRefresh: () => Promise<void>
  onResumed: (execution: string) => Promise<void>
  onRestart: () => void
  onSynthesis: (stage: SynthesisStage, billingResolvedFor?: string) => void
  onNavigate?: (view: 'settings' | 'documents') => void
  synthesisBusy: boolean
}) {
  useLocale()

  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [confirmBilling, setConfirmBilling] = useState(false)
  const [confirmCancel, setConfirmCancel] = useState(false)
  const [editSources, setEditSources] = useState(false)
  const pending = useRef(false)
  const ids = useRef<Record<string, string>>({})

  const pausing = value.status === 'running' && value.user_control?.state === 'requested'
  const userPaused = value.status === 'paused' && value.runtime_status === 'user_paused'
  const reason =
    value.stop_reason ||
    value.budget_state?.model_stop_reason ||
    value.budget_state?.hard_stop_reason ||
    value.runtime_status ||
    ''

  async function act(
    action: 'pause' | 'resume' | 'cancel' | 'interruption/resume' | 'report/resume',
    sources?: SourceAdjustment | DiscussionReply
  ) {
    if (pending.current) return
    pending.current = true
    setBusy(action)
    setError('')
    ids.current[action] ??= crypto.randomUUID()
    try {
      const response = await fetch(`/api/v1/research/${value.session_id}/${action}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          request_id: sources && 'discussion_id' in sources ? undefined : sources ? crypto.randomUUID() : ids.current[action],
          execution_id: value.execution_id,
          ...sources,
        }),
      })
      const data = (await safeJson<{execution_id?: string; detail?: string | { category?: string }}>(response)) || {}
      if (!response.ok) {
        const key = typeof data.detail === 'string' ? data.detail : data.detail?.category || ''
        throw new Error(errors[key] || t('操作未完成，请刷新后重试。'))
      }
      if (sources) setEditSources(false)
      if (action === 'resume' || action === 'interruption/resume' || action === 'report/resume') {
        await onResumed(String(data.execution_id || ''))
      } else {
        await onRefresh()
      }
    } catch (problem) {
      setError(
        problem instanceof Error ? uiMessage(problem.message) : t('操作未完成，请重试。')
      )
    } finally {
      pending.current = false
      setBusy('')
    }
  }

  const findingMessage = (item: { text: string; detail: string }, field: 'text' | 'detail') =>
    value.pause_diagnosis?.reason === 'final_report_needs_revision' &&
    !item.text.startsWith('已自动修改并核对 ')
      ? item[field]
      : systemMessage(item[field])

  const stopped = ['paused', 'failed'].includes(value.status)
  const billingBlocked = stopped && value.pause_diagnosis?.reason === 'model_provider_billing_blocked'
  const canFinalize = value.status === 'paused' && !userPaused && !billingBlocked &&
    value.publication_finalization_available
  const throttledPlanner = value.interruption_recovery_reason === 'planner_rate_limited'
  const resumeLabel = value.interruption_recovery_reason === 'search_retry'
    ? t('从检索继续')
    : value.interruption_recovery_reason === 'budget_checkpoint'
      ? t('从检查点继续')
      : t(throttledPlanner ? '继续取证' : '恢复中断研究')
  const canRenew = stopped && !billingBlocked && (value.budget_recovery_available ||
    (value.status === 'paused' && value.pause_diagnosis?.action === 'budget'))
  const discussion = value.status === 'paused' && value.pause_diagnosis?.action === 'discuss'
    ? value.pause_diagnosis.discussion : null

  return (
    <section className="run-controls" aria-label={t('研究执行控制')}>
      {discussion ? (
        <EvidenceDiscussion key={discussion.id} discussion={discussion} busy={!!busy || !value.execution_id}
          onReply={reply => void act('reply' in reply ? 'report/resume' : 'resume', reply)} />
      ) : (
      <div className="run-control-status" role="status">
        <Icon name={stopped ? 'pause' : 'network'} size={17} />
        <span>
          {value.interruption_recovery_available
            ? t(
                throttledPlanner
                  ? '规划服务限流，可继续固定取证流程'
                  : '执行已中断，可从保存进度继续'
              )
            : pausing
              ? t('暂停中 · 当前步骤完成后停止')
              : userPaused
                ? t('由你暂停')
                : stopped
                  ? systemMessage(value.pause_diagnosis?.summary || '') ||
                    t('系统停止 · {0}', reasons[reason] || t('系统正在整理停止原因'))
                  : value.dispatch_status === 'queued'
                    ? t('已保存，等待接单')
                    : value.status === 'running'
                      ? t('研究正在执行')
                      : value.status === 'completed'
                        ? t('研究已完成')
                        : value.status === 'canceled'
                          ? t('研究已终止')
                          : t('等待执行')}
        </span>
        {canFinalize && (
          <span id="publication-scope">{t('重新生成时仅保留通过核验的段落。')}</span>
        )}
      </div>
      )}

      <div className="run-control-actions">
        {!discussion && <>
        {canRenew && value.execution_id && (
          <TaskBudgetEditor sessionId={value.session_id} status={value.status}
            recoveryExecutionId={value.execution_id} disabled={synthesisBusy || !!busy}
            onSaved={onRefresh} />
        )}
        {value.interruption_recovery_available && (
          <button
            type="button"
            className="btn-primary"
            disabled={!!busy}
            onClick={() => void act('interruption/resume')}
          >
            <Icon name="play" size={15} />
            {busy === 'interruption/resume'
              ? t('正在接续…')
              : resumeLabel}
          </button>
        )}
        {value.status === 'running' && !value.interruption_recovery_available && (
          <button
            type="button"
            className="btn-secondary"
            disabled={!!busy || pausing}
            onClick={() => void act('pause')}
          >
            <Icon name="pause" size={15} />
            {busy === 'pause' ? t('正在暂停…') : pausing ? t('暂停中') : t('暂停')}
          </button>
        )}
        {userPaused && !canRenew && !value.interruption_recovery_available && (
          <button
            type="button"
            className="btn-primary"
            disabled={!!busy}
            onClick={() => void act('resume')}
          >
            <Icon name="play" size={15} />
            {busy === 'resume' ? t('正在继续…') : t('继续研究')}
          </button>
        )}
        {stopped && value.source_adjustments_available && (
          <button
            type="button"
            className={userPaused ? 'btn-secondary' : 'btn-primary'}
            disabled={!!busy}
            onClick={() => {
              setError('')
              setEditSources(true)
            }}
          >
            {t('补充或排除资料')}
          </button>
        )}
        {!userPaused && !billingBlocked && value.analysis_recovery_available && (
          <button
            type="button"
            className="btn-primary"
            disabled={synthesisBusy || !!busy}
            onClick={() => onSynthesis('analysis')}
          >
            {t('继续分析')}
          </button>
        )}
        {!userPaused && value.report_recovery_available && (
          <button
            type="button"
            className="btn-primary"
            disabled={synthesisBusy || !!busy}
            onClick={() => onSynthesis('report')}
          >
            {t('继续生成报告')}
          </button>
        )}
        {!userPaused && value.audit_recovery_available && (
          <button
            type="button"
            className="btn-primary"
            disabled={synthesisBusy || !!busy}
            onClick={() => onSynthesis('audit')}
          >
            {t('继续核对')}
          </button>
        )}
        {canFinalize && (
          <button
            type="button"
            className="btn-primary"
            aria-describedby="publication-scope"
            disabled={synthesisBusy || !!busy}
            onClick={() => onSynthesis('supported')}
          >
            {t('仅用已核验内容生成报告')}
          </button>
        )}
        </>}
        {['pending', 'running', 'paused'].includes(value.status) && (
          <button
            type="button"
            className="btn-danger"
            disabled={!!busy}
            onClick={() => setConfirmCancel(true)}
          >
            {busy === 'cancel' ? t('正在终止…') : t('终止')}
          </button>
        )}
        {!discussion && !billingBlocked && ['paused', 'failed', 'canceled', 'completed'].includes(value.status) && (
          <button type="button" className="btn-secondary" onClick={onRestart}>
            <span>{t('调整后重新开始')}</span>
            <Icon name="arrow" size={14} />
          </button>
        )}
      </div>

      {!discussion && stopped && !userPaused && value.pause_diagnosis && (
        <div className="stop-diagnosis" aria-label={t('系统自动诊断')}>
          <div className="stop-diagnosis-heading">
            <strong>
              {value.pause_diagnosis.diagnosis_complete === false ? t('排查未完成') : t('已自动排查')}{' '}
              · {systemMessage(value.pause_diagnosis.phase)}
            </strong>
            {value.pause_diagnosis.automatic_recovery.attempts > 0 && (
              <span>
                {t('已尝试自动恢复 ')}
                {value.pause_diagnosis.automatic_recovery.attempts}
                {t(' 次')}
              </span>
            )}
          </div>
          {(value.pause_diagnosis.automatic_recovery.policy_attempts ?? 0) > 0 && (
            <p>
              {systemMessage(value.pause_diagnosis.automatic_recovery.action || '')}{' '}
              {t(' · 本类已尝试 ')}
              {value.pause_diagnosis.automatic_recovery.policy_attempts}/
              {value.pause_diagnosis.automatic_recovery.policy_limit}
              {t(' 次')}
            </p>
          )}
          {value.pause_diagnosis.findings.length > 0 && (
            <ul>
              {value.pause_diagnosis.findings.slice(0, 3).map((item, index) => (
                <li key={index}>
                  <p>{findingMessage(item, 'text')}</p>
                  <span>{findingMessage(item, 'detail')}</span>
                </li>
              ))}
            </ul>
          )}
          {value.pause_diagnosis.findings.length > 3 && (
            <details>
              <summary>
                {t('其余 ')}
                {value.pause_diagnosis.findings.length - 3}
                {t(' 项问题')}
              </summary>
              <ul>
                {value.pause_diagnosis.findings.slice(3).map((item, index) => (
                  <li key={index}>
                    <p>{findingMessage(item, 'text')}</p>
                    <span>{findingMessage(item, 'detail')}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
          <p>{systemMessage(value.pause_diagnosis.next_step, value.pause_diagnosis.blockers)}</p>
          <div className="run-control-actions">
            {value.pause_diagnosis.action === 'settings' && (
              <button
                type="button"
                className={billingBlocked ? 'btn-primary' : 'btn-secondary'}
                onClick={() =>
                  onNavigate
                    ? onNavigate('settings')
                    : (window.location.href = `?view=settings&session=${encodeURIComponent(value.session_id)}`)
                }
              >
                {t('设置模型')}
              </button>
            )}
            {billingBlocked && value.analysis_billing_recovery_available && value.execution_id && (
              <button
                type="button"
                className="btn-secondary"
                disabled={synthesisBusy || !!busy}
                onClick={() => setConfirmBilling(true)}
              >
                {t('余额已恢复，继续原任务')}
              </button>
            )}
            {value.pause_diagnosis.action === 'sources' && !value.source_adjustments_available && (
              <button
                type="button"
                className="btn-secondary"
                onClick={() =>
                  onNavigate
                    ? onNavigate('documents')
                    : (window.location.href = '?view=documents')
                }
              >
                {t('选择资料')}
              </button>
            )}
          </div>
        </div>
      )}

      <Modal open={confirmBilling} onClose={() => setConfirmBilling(false)} title={t('确认模型余额已恢复')}>
        <p>{t('确认原模型账户的余额已恢复后，可以从已保存的分析继续。本次请求沿用原有资料、额度和截止时间。')}</p>
        <div className="run-control-actions" style={{ marginTop: 16, justifyContent: 'flex-end' }}>
          <button type="button" className="btn-secondary" onClick={() => setConfirmBilling(false)}>
            {t('取消')}
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={synthesisBusy || !value.execution_id}
            onClick={() => {
              if (!value.execution_id) return
              setConfirmBilling(false)
              onSynthesis('analysis', value.execution_id)
            }}
          >
            {t('确认并继续分析')}
          </button>
        </div>
      </Modal>

      <ConfirmDialog
        open={confirmCancel}
        title={t('终止当前研究？')}
        message={t('终止后当前执行将停止，已收集的阶段记录和引用仍会保留。')}
        confirmLabel={t('确认终止')}
        danger
        busy={busy === 'cancel'}
        onConfirm={() => {
          setConfirmCancel(false)
          void act('cancel')
        }}
        onCancel={() => setConfirmCancel(false)}
      />

      {editSources && (
        <ResearchSourceEditor
          sessionId={value.session_id}
          busy={busy === 'resume'}
          error={uiMessage(error)}
          onClose={() => {
            setEditSources(false)
            setError('')
          }}
          onSubmit={(sources) => void act('resume', sources)}
        />
      )}

      {error && !editSources && (
        <p role="alert" className="composer-error">
          {uiMessage(error)}
        </p>
      )}
    </section>
  )
}
