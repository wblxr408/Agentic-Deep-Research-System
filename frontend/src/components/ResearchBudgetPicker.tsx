import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { t, useLocale } from '../i18n'
import { playSound } from '../lib/soundscape'
import { Modal } from './Interface'
import { safeJson } from './http'
import { setupRequest } from './researchSetup'
import type { ResearchSetup } from './researchSetup'
import { applyScopeTier } from './ResearchScopeRibbon'
import type { ScopeTierKey } from './ResearchScopeRibbon'
import './researchBudget.css'

export interface ResearchLimits {
  max_total_tokens: number
  max_tool_calls: number
  max_wall_clock_seconds: number
}

const initialCeiling: ResearchLimits = {
  max_total_tokens: 2_000_000,
  max_tool_calls: 256,
  max_wall_clock_seconds: 21_600,
}
const revisionCeiling: ResearchLimits = {
  max_total_tokens: 20_000_000,
  max_tool_calls: 256,
  max_wall_clock_seconds: 604_800,
}
const pilotLimits: ResearchLimits = {
  max_total_tokens: 36_000,
  max_tool_calls: 12,
  max_wall_clock_seconds: 300,
}
const standardLimits: ResearchLimits = {
  max_total_tokens: 80_000,
  max_tool_calls: 32,
  max_wall_clock_seconds: 900,
}
const fallbackLongFormLimits: ResearchLimits = {
  max_total_tokens: 240_000,
  max_tool_calls: 96,
  max_wall_clock_seconds: 2700,
}
const deepWebLimits: ResearchLimits = {
  max_total_tokens: 600_000,
  max_tool_calls: 192,
  max_wall_clock_seconds: 5400,
}

interface Advice {
  unlimited?: boolean
  complexity: string
  headroom_percent: number
  estimated: ResearchLimits
  recommended: ResearchLimits
  defaults: ResearchLimits
  long_form?: ResearchLimits
  default_basis?: 'workload' | 'output_length'
  basis: {
    entity_count: number
    module_count: number
    depth: string
    illustrated: boolean
    workload?: {
      source_read_capacity: number
      target_discovered_urls?: number
      target_fetched_pages?: number
      collection_seconds?: number
      analysis_seconds?: number
      delivery_seconds?: number
    }
  }
}

interface BudgetView {
  session_id: string
  execution_id: string
  status: string
  revision: number
  limits: ResearchLimits | null
  advice: Advice
  unlimited?: boolean
  revision_limits?: ResearchLimits
  budget_recovery_available?: boolean
  usage: { tokens: number; tool_calls: number; elapsed_seconds: number }
  adjustments: unknown[]
}

const names: Record<string, string> = {
  budget_task_not_found: '这项研究暂时无法调整额度',
  budget_pause_required: '先暂停研究，再调整额度',
  budget_execution_changed: '任务已进入另一轮执行，请刷新后再调整',
  budget_revision_changed: '额度已被修改，请刷新后再调整',
  budget_request_conflict: '这次保存请求已变化，请刷新后再调整',
  budget_requests_inflight: '仍有调用正在结算，请稍后再保存',
  budget_below_used_allowance: '新上限需覆盖已用额度与已过时长',
  budget_original_deadline_unavailable: '原任务的期限记录不完整，请重新开始。',
  budget_new_research_required: '本轮已达可调上限，请新建研究。',
}

async function budgetRequest<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, options)
  } catch {
    throw new Error(t('连接中断，请重试。'))
  }
  const value = await safeJson<T & { detail?: unknown }>(response)
  if (!value) throw new Error(t('暂时无法处理额度，请重试。'))
  if (!response.ok) {
    throw new Error(
      typeof value.detail === 'string' && names[value.detail]
        ? t(names[value.detail])
        : t('请检查额度数值')
    )
  }
  return value
}

function Summary({ limits }: { limits: ResearchLimits }) {
  return (
    <span className="budget-inline">
      {limits.max_total_tokens.toLocaleString()} Token <span>·</span>{' '}
      {t('{0} 次工具请求', limits.max_tool_calls)} <span>·</span>{' '}
      {t('{0} 分钟', Math.round(limits.max_wall_clock_seconds / 60))}
    </span>
  )
}

function BudgetMode({
  unlimited,
  disabled,
  manualDisabled = false,
  onChoose,
}: {
  unlimited: boolean
  disabled: boolean
  manualDisabled?: boolean
  onChoose: (unlimited: boolean) => void
}) {
  return (
    <div className="history-filter-chips" role="group" aria-label={t('额度模式')}>
      <button
        type="button"
        aria-pressed={unlimited}
        disabled={disabled}
        onClick={() => {
          playSound('ui.toggle')
          onChoose(true)
        }}
      >
        {t('无上限')}
      </button>
      <button
        type="button"
        aria-pressed={!unlimited}
        disabled={disabled || manualDisabled}
        onClick={() => {
          playSound('ui.toggle')
          onChoose(false)
        }}
      >
        {t('手动设置')}
      </button>
    </div>
  )
}

const cleared = (next: ResearchLimits) =>
  !next.max_total_tokens && !next.max_tool_calls && !next.max_wall_clock_seconds

function AdviceView({
  value,
  onAdopt,
  disabled = false,
}: {
  value: Advice
  onAdopt: () => void
  disabled?: boolean
}) {
  const en = useLocale() === 'en'
  const workload = value.basis.workload
  return (
    <div className="budget-advice">
      <div className="budget-advice-heading">
        <strong>{t('建议额度')}</strong>
        <span>
          {t(
            ({ simple: '简单', moderate: '适中', complex: '复杂' } as Record<string, string>)[
              value.complexity
            ] || '适中'
          )}
        </span>
      </div>
      <Summary limits={value.recommended} />
      <p>{t('基础估算另加 {0}%，用于补证、重试与核对。', value.headroom_percent)}</p>
      <details>
        <summary>{t('估算依据')}</summary>
        <p>{t('{0} 个对象 · {1} 个分析模块', value.basis.entity_count, value.basis.module_count)}</p>
        <p>{t('基础估算')}</p>
        <Summary limits={value.estimated} />
        {workload?.target_discovered_urls != null && workload.target_fetched_pages != null && (
          <p>
            {en
              ? `Up to ${workload.target_discovered_urls} candidates, targeting ${workload.target_fetched_pages} pages of text`
              : `候选上限 ${workload.target_discovered_urls} 页，正文目标 ${workload.target_fetched_pages} 页`}
          </p>
        )}
        {workload?.collection_seconds != null && workload.analysis_seconds != null && workload.delivery_seconds != null && (
          <>
            <p>
              {t('取证')} · {t('{0} 分钟', Math.ceil(workload.collection_seconds / 60))}
            </p>
            <p>
              {t('分析')} · {t('{0} 分钟', Math.ceil(workload.analysis_seconds / 60))}
            </p>
            <p>
              {t('报告与核对')} · {t('{0} 分钟', Math.ceil(workload.delivery_seconds / 60))}
            </p>
          </>
        )}
      </details>
      <button
        type="button"
        className="btn-secondary"
        disabled={disabled}
        onClick={() => {
          playSound('scope.select')
          onAdopt()
        }}
      >
        {t('采用建议')}
      </button>
    </div>
  )
}

function LimitFields({
  value = { max_total_tokens: 0, max_tool_calls: 0, max_wall_clock_seconds: 0 },
  onChange,
  disabled = false,
  ceiling = initialCeiling,
}: {
  value?: ResearchLimits
  onChange: (limits: ResearchLimits) => void
  disabled?: boolean
  ceiling?: ResearchLimits
}) {
  const maxMinutes = Math.floor(ceiling.max_wall_clock_seconds / 60)
  return (
    <div className="budget-fields">
      <label>
        {t('总 Token')}{' '}
        <small className="field-hint">(4,000 – {ceiling.max_total_tokens.toLocaleString()})</small>
        <input
          aria-label={t('总 Token')}
          type="number"
          min={4000}
          max={ceiling.max_total_tokens}
          step={1}
          disabled={disabled}
          value={value.max_total_tokens || ''}
          onChange={(event) => onChange({ ...value, max_total_tokens: Number(event.target.value) })}
        />
      </label>
      <label>
        {t('工具请求次数')}{' '}
        <small className="field-hint">(1 – {ceiling.max_tool_calls})</small>
        <input
          aria-label={t('工具请求次数')}
          type="number"
          min={1}
          max={ceiling.max_tool_calls}
          step={1}
          disabled={disabled}
          value={value.max_tool_calls || ''}
          onChange={(event) => onChange({ ...value, max_tool_calls: Number(event.target.value) })}
        />
      </label>
      <label>
        {t('任务时限（分钟）')}{' '}
        <small className="field-hint">(1 – {maxMinutes.toLocaleString()})</small>
        <input
          aria-label={t('任务时限（分钟）')}
          type="number"
          min={1}
          max={maxMinutes}
          step={1}
          disabled={disabled}
          value={value.max_wall_clock_seconds ? Math.round(value.max_wall_clock_seconds / 60) : ''}
          onChange={(event) =>
            onChange({ ...value, max_wall_clock_seconds: Number(event.target.value) * 60 })
          }
        />
      </label>
    </div>
  )
}

export function validLimits(value: ResearchLimits, ceiling = initialCeiling) {
  return (
    Number.isInteger(value.max_total_tokens) &&
    value.max_total_tokens >= 4000 &&
    value.max_total_tokens <= ceiling.max_total_tokens &&
    Number.isInteger(value.max_tool_calls) &&
    value.max_tool_calls >= 1 &&
    value.max_tool_calls <= ceiling.max_tool_calls &&
    Number.isInteger(value.max_wall_clock_seconds) &&
    value.max_wall_clock_seconds >= 60 &&
    value.max_wall_clock_seconds <= ceiling.max_wall_clock_seconds
  )
}

export default function ResearchBudgetPicker({
  value,
  onChange,
  disabled = false,
}: {
  value: ResearchSetup
  onChange: (value: ResearchSetup) => void
  disabled?: boolean
}) {
  useLocale()
  const [open, setOpen] = useState(false)
  const [request, setRequest] = useState<Record<string, unknown> | null>(null)
  let serialized = ''
  try {
    const body = setupRequest(value)
    delete body.budget_limits
    serialized = JSON.stringify(body)
  } catch {
    serialized = ''
  }
  useEffect(() => {
    if (value.query.trim().length < 5 || !serialized) {
      setRequest(null)
      return
    }
    const timer = setTimeout(() => setRequest(JSON.parse(serialized)), 400)
    return () => clearTimeout(timer)
  }, [serialized, value.query])

  const advice = useQuery<Advice>({
    queryKey: ['research-budget-advice', request],
    enabled: !!request,
    queryFn: async ({ signal }) =>
      budgetRequest<Advice>('/api/v1/research/budget/recommendation', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(request),
        signal,
      }),
    staleTime: 60000,
    refetchOnWindowFocus: false,
    retry: false,
  })

  const adviceIsCurrent = !!request && serialized === JSON.stringify(request)
  const currentAdvice = adviceIsCurrent ? advice.data : undefined
  const limits = value.budgetLimits
  const choose = (budgetLimits?: ResearchLimits) => onChange({ ...value, budgetLimits })
  const longForm = currentAdvice?.long_form ?? fallbackLongFormLimits

  const presets: Array<{ label: string; tier: ScopeTierKey; limits: ResearchLimits }> = [
    { label: t('轻量快速'), tier: 'pilot', limits: pilotLimits },
    { label: t('标准深度'), tier: 'standard', limits: standardLimits },
    { label: t('全面长文'), tier: 'comprehensive', limits: longForm },
    { label: t('全网深潜'), tier: 'deep_web', limits: deepWebLimits },
  ]

  return (
    <section className="research-budget-picker" aria-label={t('研究额度')}>
      <div className="budget-picker-heading">
        <span>{t('本次额度')}</span>
        {limits ? (
          <Summary limits={limits} />
        ) : (
          <span>{t('时长、Token、工具次数和费用均无上限')}</span>
        )}
        <button
          type="button"
          className="choice-text-button"
          disabled={disabled}
          aria-expanded={open}
          onClick={() => {
            playSound('ui.toggle')
            setOpen(!open)
          }}
        >
          {open ? t('收起') : t('调整额度')}
        </button>
      </div>
      {open && (
        <div className="budget-editor-body">
          <BudgetMode
            unlimited={!limits}
            disabled={disabled}
            onChoose={(unlimited) =>
              choose(unlimited ? undefined : limits ?? currentAdvice?.recommended ?? standardLimits)
            }
          />
          {limits && (
            <div className="history-filter-chips" role="group" aria-label={t('常用额度档位')}>
              {presets.map((preset, index) => (
                <button
                  key={preset.label}
                  type="button"
                  disabled={disabled}
                  aria-pressed={
                    value.budgetLimits?.max_total_tokens === preset.limits.max_total_tokens &&
                    value.budgetLimits.max_tool_calls === preset.limits.max_tool_calls &&
                    value.budgetLimits.max_wall_clock_seconds === preset.limits.max_wall_clock_seconds
                  }
                  onClick={() => {
                    playSound('scope.select', { pitchIndex: index })
                    onChange(applyScopeTier(value, preset.tier, preset.limits))
                  }}
                >
                  {preset.label}
                </button>
              ))}
            </div>
          )}
          {limits && (
            <LimitFields
              value={limits}
              disabled={disabled}
              onChange={(next) => choose(cleared(next) ? undefined : next)}
            />
          )}
          {limits && <p>{t('任务时限控制最长执行时间。完成时间取决于取证和模型响应。')}</p>}
          {limits && !validLimits(limits) && <p role="alert">{t('请检查额度数值')}</p>}
          {currentAdvice && (
            <AdviceView
              value={currentAdvice}
              disabled={disabled}
              onAdopt={() => choose(currentAdvice.recommended)}
            />
          )}
          {adviceIsCurrent && advice.isFetching && !currentAdvice && (
            <p role="status">{t('正在估算额度…')}</p>
          )}
          {adviceIsCurrent && advice.error && (
            <p role="alert">
              {t('暂时无法取得建议')}{' '}
              <button
                type="button"
                className="choice-text-button"
                disabled={disabled}
                onClick={() => void advice.refetch()}
              >
                {t('重试')}
              </button>
            </p>
          )}
        </div>
      )}
    </section>
  )
}

function RevisionForm({ view, onSaved }: { view: BudgetView; onSaved: () => Promise<void> }) {
  const [limits, setLimits] = useState<ResearchLimits | null>(view.unlimited ? null : view.limits)
  const [saved, setSaved] = useState(false)
  const choose = (next: ResearchLimits | null) => {
    setLimits(next)
    setSaved(false)
  }
  const request = useRef<{ signature: string; id: string } | null>(null)
  const save = useMutation({
    mutationFn: async () => {
      const signature = JSON.stringify(limits)
      if (request.current?.signature !== signature) {
        request.current = { signature, id: crypto.randomUUID() }
      }
      return budgetRequest<BudgetView>(`/api/v1/research/${view.session_id}/budget`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          limits,
          expected_revision: view.revision,
          execution_id: view.execution_id,
          request_id: request.current!.id,
        }),
      })
    },
    onSuccess: async () => {
      setSaved(true)
      await onSaved()
    },
  })
  const editable =
    view.status === 'paused' || (view.status === 'failed' && view.budget_recovery_available)
  const ceiling = view.revision_limits ?? revisionCeiling
  const { tokens, tool_calls, elapsed_seconds } = view.usage
  const exhausted =
    tokens >= ceiling.max_total_tokens ||
    tool_calls > ceiling.max_tool_calls ||
    elapsed_seconds >= ceiling.max_wall_clock_seconds
  const disabled = !editable || save.isPending
  const valid = !limits || validLimits(limits, ceiling)
  const coversUsage =
    !limits ||
    (limits.max_total_tokens > tokens &&
      limits.max_tool_calls >= tool_calls &&
      limits.max_wall_clock_seconds > elapsed_seconds)
  return (
    <div className="budget-editor-body">
      <p className="budget-usage">
        {t('已用 {0} Token · {1} 次工具请求', tokens.toLocaleString(), tool_calls)}
        <br />
        {t('已过 {0} 分 {1} 秒，暂停时间计入总时长。', Math.floor(elapsed_seconds / 60), elapsed_seconds % 60)}
      </p>
      {!editable && (
        <p>{t(view.status === 'failed' ? '这项研究暂时无法调整额度' : '先暂停研究，再调整额度')}</p>
      )}
      <BudgetMode
        unlimited={!limits}
        disabled={disabled}
        manualDisabled={exhausted}
        onChoose={(unlimited) => choose(unlimited ? null : limits ?? view.advice.recommended)}
      />
      {!limits && <p>{t('时长、Token、工具次数和费用均无上限')}</p>}
      {editable && exhausted && limits && (
        <p>{t('本次用量已超出手动设置范围，可选择无上限后保存。')}</p>
      )}
      {limits && (
        <LimitFields
          value={limits}
          ceiling={ceiling}
          disabled={disabled || exhausted}
          onChange={(next) => choose(cleared(next) ? null : next)}
        />
      )}
      {!disabled && !exhausted && (!valid || !coversUsage) && (
        <p role="alert">{t(valid ? '新上限需覆盖已用额度与已过时长' : '请检查额度数值')}</p>
      )}
      {!exhausted && (
        <AdviceView
          value={view.advice}
          disabled={disabled}
          onAdopt={() => choose(view.advice.recommended)}
        />
      )}
      {!!view.adjustments.length && <p>{t('已保存 {0} 次额度调整', view.adjustments.length)}</p>}
      {save.error && <p role="alert">{save.error.message}</p>}
      {saved && <p role="status">{t('额度已保存，累计用量保留。')}</p>}
      <button
        type="button"
        className="btn-primary"
        disabled={disabled || !valid || !coversUsage}
        onClick={() => save.mutate()}
      >
        {save.isPending ? t('保存中…') : t('保存额度')}
      </button>
    </div>
  )
}

export function TaskBudgetEditor({
  sessionId,
  status,
  onSaved,
  recoveryExecutionId,
  disabled = false,
}: {
  sessionId: string
  status: string
  onSaved: () => Promise<void>
  recoveryExecutionId?: string
  disabled?: boolean
}) {
  useLocale()
  const [open, setOpen] = useState(false)
  const [saved, setSaved] = useState(false)
  const current = useQuery<BudgetView>({
    queryKey: ['research-budget', sessionId, status, recoveryExecutionId],
    enabled: open,
    queryFn: async () => budgetRequest<BudgetView>(`/api/v1/research/${sessionId}/budget`),
    retry: false,
    refetchOnWindowFocus: false,
  })
  if (['completed', 'canceled'].includes(status) || (status === 'failed' && !recoveryExecutionId)) {
    return null
  }
  const view = current.data
  const changed =
    view &&
    (view.session_id !== sessionId ||
      view.status !== status ||
      (recoveryExecutionId && view.execution_id !== recoveryExecutionId))
  return (
    <>
      <button
        type="button"
        disabled={disabled}
        className={recoveryExecutionId ? 'btn-primary' : 'choice-text-button'}
        onClick={() => {
          setSaved(false)
          setOpen(true)
        }}
      >
        {t('调整额度')}
      </button>
      {saved && <p role="status">{t('额度已保存，累计用量保留。')}</p>}
      <Modal open={open} onClose={() => setOpen(false)} title={t('研究额度')}>
        {view && !changed && !current.isFetching && !current.error && (
          <RevisionForm
            key={`${view.execution_id}-${view.revision}`}
            view={view}
            onSaved={async () => {
              await onSaved()
              setSaved(true)
              setOpen(false)
            }}
          />
        )}
        {changed && !current.isFetching && <p role="alert">{t(names.budget_execution_changed)}</p>}
        {current.isFetching && <p role="status">{t('正在读取额度…')}</p>}
        {current.error && (
          <p role="alert">
            {current.error.message}
            <button
              type="button"
              className="choice-text-button"
              onClick={() => void current.refetch()}
            >
              {t('重试')}
            </button>
          </p>
        )}
      </Modal>
    </>
  )
}
