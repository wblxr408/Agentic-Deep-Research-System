import { useCallback, useEffect, useState } from 'react'
import { t, useLocale } from '../i18n'
import { playSound } from '../lib/soundscape'
import { copyToClipboard } from './http'
import { Icon, Modal, TraceLoader } from './Interface'
import { useToast } from './Toast'

interface ShareLinkItem {
  id: string
  token_preview: string
  protected: boolean
  expires_at: string | null
  view_count: number
  created_at: string | null
}

export function ReportShareModal({
  open,
  sessionId,
  reportTitle,
  onClose,
}: {
  open: boolean
  sessionId: string
  reportTitle: string
  onClose: () => void
}) {
  const locale = useLocale()
  const en = locale === 'en'
  const { notify } = useToast()

  const [expiresHours, setExpiresHours] = useState<number | null>(168)
  const [passcode, setPasscode] = useState('')
  const [creating, setCreating] = useState(false)
  const [freshUrl, setFreshUrl] = useState<string | null>(null)
  const [links, setLinks] = useState<ShareLinkItem[]>([])
  const [loading, setLoading] = useState(false)

  const loadLinks = useCallback(async () => {
    if (!sessionId) return
    setLoading(true)
    try {
      const res = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/shares`)
      if (res.ok) {
        const data = (await res.json()) as { items?: ShareLinkItem[] }
        setLinks(data.items || [])
      }
    } finally {
      setLoading(false)
    }
  }, [sessionId])

  useEffect(() => {
    if (open) {
      setFreshUrl(null)
      void loadLinks()
    }
  }, [open, loadLinks])

  async function handleCreate() {
    setCreating(true)
    try {
      const res = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/shares`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          expires_in_hours: expiresHours,
          passcode: passcode.trim() || null,
        }),
      })
      if (!res.ok) throw new Error(en ? 'Could not create share link' : '创建分享链接失败')
      const data = (await res.json()) as { token: string }
      const url = `${window.location.origin}/?share=${encodeURIComponent(data.token)}`
      setFreshUrl(url)
      setPasscode('')
      await copyToClipboard(url)
      playSound('card.snap')
      notify(en ? 'Read-only share link copied to clipboard' : '已生成只读分享链接并复制到剪贴板', 'success')
      void loadLinks()
    } catch (err) {
      notify(err instanceof Error ? err.message : t('操作未完成'), 'error')
    } finally {
      setCreating(false)
    }
  }

  async function handleRevoke(id: string) {
    const res = await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/shares/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    })
    if (res.ok) {
      playSound('ui.click')
      notify(en ? 'Share link revoked' : '已撤销该分享链接', 'info')
      void loadLinks()
    }
  }

  return (
    <Modal open={open} onClose={onClose} title={en ? 'Share Read-Only Report' : '生成只读分享链接'}>
      <div className="share-modal-body">
        <p className="field-hint" style={{ marginTop: 0 }}>
          {en
            ? `Anyone with the link can read "${reportTitle.slice(0, 60)}" and inspect its citations without signing in.`
            : `获得链接的成员无需登录即可阅读「${reportTitle.slice(0, 36)}」正文与引用来源，不会暴露你的账号或私有配置。`}
        </p>

        <div className="share-form-grid">
          <label className="deck-field">
            <span>{en ? 'Expiration' : '有效期'}</span>
            <select
              className="input-field"
              value={expiresHours === null ? 'never' : String(expiresHours)}
              onChange={(e) => setExpiresHours(e.target.value === 'never' ? null : Number(e.target.value))}
            >
              <option value="24">{en ? '24 hours' : '24 小时'}</option>
              <option value="168">{en ? '7 days' : '7 天'}</option>
              <option value="720">{en ? '30 days' : '30 天'}</option>
              <option value="never">{en ? 'Never expires' : '长期有效'}</option>
            </select>
          </label>
          <label className="deck-field">
            <span>{en ? 'Access passcode (optional)' : '访问口令（可选，至少 4 位）'}</span>
            <input
              type="text"
              className="input-field"
              value={passcode}
              maxLength={64}
              placeholder={en ? 'Leave blank for open link' : '留空表示持链接直接阅读'}
              onChange={(e) => setPasscode(e.target.value)}
            />
          </label>
        </div>

        <button
          type="button"
          className="btn-primary"
          disabled={creating || (passcode.trim().length > 0 && passcode.trim().length < 4)}
          onClick={() => void handleCreate()}
        >
          {creating ? <TraceLoader /> : <Icon name="external" size={14} />}
          <span>{en ? 'Create & Copy Read-Only Link' : '生成并复制只读链接'}</span>
        </button>

        {freshUrl && (
          <div className="share-fresh-box">
            <code>{freshUrl}</code>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => {
                void copyToClipboard(freshUrl)
                notify(en ? 'Copied' : '已复制', 'success')
              }}
            >
              <Icon name="copy" size={13} />
              <span>{en ? 'Copy' : '复制'}</span>
            </button>
          </div>
        )}

        {loading ? (
          <p className="field-hint">{t('读取分享记录…')}</p>
        ) : (
          links.length > 0 && (
            <div className="share-active-list">
              <strong>{en ? 'Active links' : '当前有效链接'}</strong>
              {links.map((item) => (
                <div key={item.id} className="share-active-row">
                  <div>
                    <code>{item.token_preview}</code>
                    <small>
                      {item.protected ? (en ? 'Passcode · ' : '需口令 · ') : ''}
                      {en ? `${item.view_count} views` : `${item.view_count} 次浏览`}
                    </small>
                  </div>
                  <button
                    type="button"
                    className="btn-ghost"
                    style={{ color: 'var(--danger)' }}
                    onClick={() => void handleRevoke(item.id)}
                  >
                    {en ? 'Revoke' : '撤销'}
                  </button>
                </div>
              ))}
            </div>
          )
        )}
      </div>
    </Modal>
  )
}
