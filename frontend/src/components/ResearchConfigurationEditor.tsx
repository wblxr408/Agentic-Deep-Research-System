import { t, useLocale, uiMessage } from '../i18n'
import { useRef, useState, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import ResearchComposer from './ResearchComposer'
import { choiceProblem } from './ResearchOptionsEditor'
import { setupFromRequest, setupRequest } from './researchSetup'
import { requestResearchPreview } from './researchPreview'
import type { ResearchSetup } from './researchSetup'
import type { UnderstandingSnapshot } from './QueryUnderstandingPanel'
import '../card-deck.css'

class MethodRouteRequiredError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'MethodRouteRequiredError'
  }
}

async function post(path: string, body: unknown) {
  const response = await fetch(`/api/v1/research${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const value = await response
    .json()
    .catch(() => ({ detail: t('暂时没有收到完整结果，请重试。') }))
  if (!response.ok) {
    if (value.detail?.category === 'research_method_configuration_required') {
      throw new MethodRouteRequiredError(
        value.detail.method === 'raptor'
          ? t('跨资料整理需要配置固定版本的本机嵌入模型。请完成配置，或取消该选项后开始研究。')
          : t('所选研究方法需要配置固定版本的专用模型。请在模型设置中完成路由配置，或取消该选项后开始研究。')
      )
    }
    throw new Error(
      typeof value.detail === 'string'
        ? value.detail
        : t('请检查对象、日期和报告选择后重新预览。')
    )
  }
  return value
}

export default function ResearchConfigurationEditor({
  query,
  parameters,
  previewSessionId,
  ownerId,
  operationScopeId,
  onStarted,
  followupQuestion,
}: {
  query: string
  parameters?: Record<string, unknown>
  previewSessionId?: string
  ownerId?: string
  operationScopeId?: string
  onStarted: (sessionId: string) => void
  followupQuestion?: string
}) {
  useLocale()

  const [value, setValue] = useState(() =>
    setupFromRequest(parameters, query, previewSessionId, ownerId, operationScopeId)
  )
  const [preview, setPreview] = useState<{ key: string; value: UnderstandingSnapshot } | null>(null)
  const [busy, setBusy] = useState(false)
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState('')
  const [routeError, setRouteError] = useState(false)
  const pending = useRef(false)
  const current = useRef(value)
  const input = useRef<HTMLTextAreaElement>(null)
  current.current = value
  const panel = useRef<HTMLDetailsElement>(null)

  useEffect(() => {
    if (!followupQuestion) return
    setValue((previous) => ({
      ...previous,
      query: query + '\n\n' + t('继续研究的问题：') + followupQuestion,
    }))
    setPreview(null)
    setError('')
    setRouteError(false)
    if (panel.current) panel.current.open = true
    input.current?.focus()
  }, [followupQuestion, query])

  const skills = useQuery<{ items: Array<{ id: string; name: string; enabled: boolean }> }>({
    queryKey: ['skills'],
    queryFn: async () => {
      const response = await fetch('/api/v1/skills')
      if (!response.ok) throw new Error(t('暂时无法读取研究方法'))
      return response.json()
    },
  })

  const key = JSON.stringify(value)
  const previewMatches = preview?.key === key
  const ready = previewMatches && !!preview?.value.ready

  function change(next: ResearchSetup) {
    current.current = next
    setValue(next)
    setError('')
    setRouteError(false)
  }

  async function perform(start: boolean) {
    if (pending.current) return
    const problem = choiceProblem(value)
    if (problem) {
      setError(uiMessage(problem.message))
      return
    }
    pending.current = true
    setBusy(true)
    setStarting(start)
    setError('')
    setRouteError(false)
    try {
      const body = setupRequest(value)
      if (start) {
        if (!ready || !preview) throw new Error(t('请先预览当前选择。'))
        const created = await post('', {
          ...body,
          query_preview_id: preview.value.interpretation_id,
        })
        if (typeof created.session_id !== 'string') throw new Error(t('新研究尚未创建，请重试。'))
        onStarted(created.session_id)
      } else {
        setPreview(null)
        const snapshot = await requestResearchPreview(body)
        if (JSON.stringify(current.current) !== key) {
          throw new Error(t('预览期间配置已变化，请重新预览。'))
        }
        setPreview({ key, value: snapshot })
      }
    } catch (cause) {
      setRouteError(cause instanceof MethodRouteRequiredError)
      setError(cause instanceof Error ? uiMessage(cause.message) : t('暂时无法处理，请重试。'))
    } finally {
      pending.current = false
      setBusy(false)
      setStarting(false)
    }
  }

  return (
    <details ref={panel} className="restart-choices" aria-label={t('调整后重新研究')}>
      <summary>
        {t('调整后重新研究')}
        <small>{t('从当前选择开始')}</small>
      </summary>
      <div className="restart-stepper" role="status" aria-label={t('重新研究步骤')}>
        <span className={`restart-step-pill ${ready ? 'is-done' : 'is-active'}`}>
          {ready ? '✓ ' : '1. '}
          {t('预览更新计划')}
        </span>
        <span aria-hidden="true">→</span>
        <span className={`restart-step-pill ${ready ? 'is-active' : ''}`}>
          2. {t('创建新研究')}
        </span>
        {!ready && (
          <span>{t('修改范围或追问后，先点「预览计划」解锁启动按钮。')}</span>
        )}
      </div>
      {routeError && (
        <div style={{ padding: '8px 24px 0' }}>
          <a href="?view=settings" className="btn-secondary">
            {t('前往模型牌组配置专用路由')}
          </a>
        </div>
      )}
      <ResearchComposer
        restart
        value={value}
        onChange={change}
        inputRef={input}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
            event.preventDefault()
            void perform(ready)
          }
        }}
        onStart={() => void perform(true)}
        onPreview={() => void perform(false)}
        busy={busy}
        starting={starting}
        understanding={preview?.value || null}
        previewCurrent={previewMatches}
        error={uiMessage(error)}
        skills={skills.data?.items || []}
      />
    </details>
  )
}
