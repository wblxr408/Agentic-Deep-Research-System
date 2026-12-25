import { useLocale, t, uiMessage } from '../i18n'
import { useRef, useState } from 'react'
import { ConfirmDialog } from './ConfirmDialog'
import { safeJson } from './http'

export default function ResearchCancellation({
  sessionId,
  executionId,
  status,
  inflight,
  onRefresh,
}: {
  sessionId: string
  executionId: string | null
  status: string
  inflight?: number
  onRefresh: () => Promise<void>
}) {
  useLocale()

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [confirmOpen, setConfirmOpen] = useState(false)
  const pending = useRef(false)
  const requestId = useRef(crypto.randomUUID())

  async function cancel() {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      const response = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_id: requestId.current, execution_id: executionId }),
      })
      const result = (await safeJson<Record<string, any>>(response)) || {}
      if (!response.ok) {
        throw new Error(
          typeof result.detail === 'string' ? result.detail : t('取消结果尚未确认，请刷新任务状态。')
        )
      }
      try {
        await onRefresh()
      } catch {
        setError(t('取消已保存，任务状态刷新未完成；可重新读取。'))
      }
    } catch (problem) {
      setError(
        problem instanceof Error ? uiMessage(problem.message) : t('取消结果尚未确认，可使用同一请求重试。')
      )
    } finally {
      pending.current = false
      setBusy(false)
    }
  }

  const canceled = status === 'canceled'
  const allowed = ['pending', 'running', 'paused'].includes(status)
  if (!canceled && !allowed) return null

  return (
    <section data-app-only className="card p-4 text-sm" aria-label={t('任务取消')}>
      {canceled ? (
        <>
          <p className="font-medium">{t('研究已取消')}</p>
          <p className="my-2 text-xs text-xmgray-500">
            {t('已停止后续调度。已发出的服务请求可能继续结算，已取得的资料和用量仍保留；取消不生成完成报告。')}
          </p>
          {!!inflight && (
            <p className="text-xs">
              {t('尚有')}
              {inflight}
              {t('条模型收据未结算，不能据此判断服务仍在执行；缺少结算时保留未知用量。')}
            </p>
          )}
          <button
            type="button"
            className="btn-ghost mt-2 text-xs"
            disabled={busy}
            onClick={async () => {
              setBusy(true)
              setError('')
              try {
                await onRefresh()
              } catch {
                setError(t('刷新未完成，请稍后重试。'))
              } finally {
                setBusy(false)
              }
            }}
          >
            {t('刷新状态与用量')}
          </button>
        </>
      ) : (
        <>
          <button
            type="button"
            className="btn-danger text-sm"
            disabled={busy}
            onClick={() => setConfirmOpen(true)}
          >
            {busy ? t('正在取消…') : t('取消本次研究')}
          </button>
          <p className="mt-2 text-xs text-xmgray-500">
            {t('保留当前资料和已用额度，停止新的研究步骤；已经发出的调用仍按实际或保守用量结算。')}
          </p>
        </>
      )}
      {error && (
        <p role="alert" className="mt-2 text-xs text-red-700">
          {uiMessage(error)}
        </p>
      )}
      <ConfirmDialog
        open={confirmOpen}
        title={t('终止当前研究？')}
        message={t('终止后当前执行将停止，已收集的阶段记录和引用仍会保留。')}
        confirmLabel={t('确认终止')}
        danger
        busy={busy}
        onConfirm={() => {
          setConfirmOpen(false)
          void cancel()
        }}
        onCancel={() => setConfirmOpen(false)}
      />
    </section>
  )
}
