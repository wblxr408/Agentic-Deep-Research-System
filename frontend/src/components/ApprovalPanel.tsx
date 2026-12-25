import { useCallback, useEffect, useState } from 'react'
import { Icon } from './Interface'
import { responseErrorDetail, safeJson } from './http'
import { useToast } from './Toast'
import { t, useLocale } from '../i18n'

export interface ApprovalRecord {
  approval_id: string
  session_id: string
  node_id?: string | null
  tool_name: string
  risk_level: string
  reason?: string | null
  request_payload_json?: Record<string, unknown>
  status: string
  requested_at?: string | null
  resolved_at?: string | null
  resolved_by?: string | null
  comment?: string | null
}

/**
 * Structured Human-in-the-Loop Approval Panel (A2AB-06 / A2AB-08 v1.0).
 * Reads GET /api/v1/research/{session_id}/approvals and resolves via
 * POST /api/v1/research/{session_id}/approvals/{approval_id}.
 */
export function ApprovalPanel({
  sessionId,
  approverName,
  active,
  onResolved,
}: {
  sessionId: string
  approverName: string
  active: boolean
  onResolved: (resumed: boolean) => void
}) {
  useLocale()
  const { notify } = useToast()
  const [approvals, setApprovals] = useState<ApprovalRecord[]>([])
  const [comments, setComments] = useState<Record<string, string>>({})
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const loadApprovals = useCallback(async () => {
    if (!sessionId) return
    try {
      const response = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/approvals`)
      if (!response.ok) return
      const data = await safeJson<{ approvals?: ApprovalRecord[] }>(response)
      setApprovals((data?.approvals || []).filter((item) => item.status === 'pending'))
    } catch {
      /* ignore transient fetch failure */
    }
  }, [sessionId])

  useEffect(() => {
    if (!active || !sessionId) {
      setApprovals([])
      return
    }
    void loadApprovals()
  }, [active, sessionId, loadApprovals])

  const submitDecision = async (approvalId: string, action: 'approve' | 'reject') => {
    setBusyId(approvalId)
    setError(null)
    try {
      const response = await fetch(
        `/api/v1/research/${encodeURIComponent(sessionId)}/approvals/${encodeURIComponent(approvalId)}`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            action,
            approved_by: approverName || 'researcher',
            comment: comments[approvalId]?.trim() || null,
          }),
        }
      )
      if (!response.ok) {
        throw new Error(await responseErrorDetail(response, t('审批提交失败，请重试')))
      }
      const result = await safeJson<{ resumed?: boolean }>(response)
      setApprovals((prev) => prev.filter((item) => item.approval_id !== approvalId))
      notify(
        action === 'approve'
          ? t('审批已通过，正在恢复研究执行')
          : t('已拒绝该操作请求'),
        action === 'approve' ? 'success' : 'warning'
      )
      onResolved(Boolean(result?.resumed))
    } catch (err) {
      const msg = err instanceof Error ? err.message : t('审批提交失败，请重试')
      setError(msg)
      notify(msg, 'error')
    } finally {
      setBusyId(null)
    }
  }

  if (approvals.length === 0) return null

  return (
    <section className="approval-panel" aria-label={t('待人工审批')}>
      <div className="approval-panel-head">
        <h3>
          <Icon name="shield" size={17} />
          <span>{t('待人工审批')} ({approvals.length})</span>
        </h3>
      </div>
      <p className="field-hint">
        {t('高风险操作暂停，请核对工具调用内容后决定是否放行。')}
      </p>
      {error && <p className="composer-error" role="alert">{error}</p>}
      {approvals.map((item) => (
        <div key={item.approval_id} className="approval-card">
          <div className="approval-card-head">
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <strong>{item.tool_name}</strong>
              <span className="tag">
                {t('风险等级')}: {item.risk_level}
              </span>
              {item.node_id && <span className="tag">{item.node_id}</span>}
            </div>
          </div>
          {item.reason && <p style={{ margin: 0, fontSize: 13.5 }}>{item.reason}</p>}
          {item.request_payload_json && Object.keys(item.request_payload_json).length > 0 && (
            <pre className="approval-card-payload">
              {JSON.stringify(item.request_payload_json, null, 2)}
            </pre>
          )}
          <div className="approval-card-actions">
            <input
              type="text"
              value={comments[item.approval_id] || ''}
              onChange={(event) =>
                setComments((prev) => ({ ...prev, [item.approval_id]: event.target.value }))
              }
              placeholder={t('可选审批备注…')}
              disabled={busyId === item.approval_id}
            />
            <button
              type="button"
              className="btn-primary"
              disabled={busyId === item.approval_id}
              onClick={() => void submitDecision(item.approval_id, 'approve')}
            >
              <Icon name="check" size={15} />
              <span>{t('批准并继续')}</span>
            </button>
            <button
              type="button"
              className="btn-danger"
              disabled={busyId === item.approval_id}
              onClick={() => void submitDecision(item.approval_id, 'reject')}
            >
              <Icon name="close" size={15} />
              <span>{t('拒绝执行')}</span>
            </button>
          </div>
        </div>
      ))}
    </section>
  )
}
