import { useCallback, useEffect, useState } from 'react'
import { useLocale } from '../i18n'
import { playSound } from '../lib/soundscape'
import { SHOWCASE_REPORTS } from '../lib/showcaseReports'
import BrandMark from './BrandMark'
import { Modal, TraceLoader } from './Interface'
import ReportPreview from './ReportPreview'
import type { RetainedCitation } from './RetainedCitations'

/** Public read-only view rendered when `?share=<token>` is in the URL */
export function SharedReportView({ token, onGoHome }: { token: string; onGoHome: () => void }) {
  const locale = useLocale()
  const en = locale === 'en'
  const [data, setData] = useState<{
    title: string
    query: string
    report: string
    citations: RetainedCitation[]
    view_count: number
    expires_at?: string | null
  } | null>(null)
  const [needsPasscode, setNeedsPasscode] = useState(false)
  const [passcode, setPasscode] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  const fetchShared = useCallback(
    async (code?: string) => {
      setLoading(true)
      setError('')
      try {
        const res = await fetch(`/api/v1/research/shared/${encodeURIComponent(token)}`, {
          headers: code ? { 'X-Share-Passcode': code } : undefined,
        })
        if (res.status === 401) {
          setNeedsPasscode(true)
          setLoading(false)
          return
        }
        if (res.status === 403) {
          setNeedsPasscode(true)
          setError(en ? 'Incorrect passcode.' : '访问口令不正确，请重试。')
          setLoading(false)
          return
        }
        if (res.status === 410) {
          setError(en ? 'This shared report link has expired.' : '该分享链接已过期。')
          setLoading(false)
          return
        }
        if (!res.ok) {
          setError(en ? 'Shared report not found or revoked.' : '该分享链接不存在或已被作者撤销。')
          setLoading(false)
          return
        }
        setNeedsPasscode(false)
        setData(await res.json())
      } catch {
        setError(en ? 'Unable to load shared report.' : '暂时无法加载分享报告。')
      } finally {
        setLoading(false)
      }
    },
    [token, en]
  )

  useEffect(() => {
    void fetchShared()
  }, [fetchShared])

  return (
    <div className="app-shell">
      <header className="site-header">
        <button type="button" className="brand" onClick={onGoHome}>
          <BrandMark size={26} />
          <span>DeepIntel<span className="brand-period">.</span></span>
          <span className="brand-edition-tag">{en ? 'SHARED' : '只读分享'}</span>
        </button>
        <button type="button" className="btn-secondary" onClick={onGoHome}>
          {en ? 'Open DeepIntel' : '进入工作台'}
        </button>
      </header>
      <main id="main-content" className="research-workspace">
        {loading ? (
          <div className="reader-empty">
            <TraceLoader />
            <p>{en ? 'Loading shared report…' : '正在加载只读报告…'}</p>
          </div>
        ) : needsPasscode ? (
          <div className="share-passcode-gate">
            <h2>{en ? 'Passcode Protected Report' : '此报告受口令保护'}</h2>
            <p>{en ? 'Enter the access passcode shared by the report author.' : '请输入作者提供的访问口令以查看报告全文。'}</p>
            <form
              onSubmit={(e) => {
                e.preventDefault()
                void fetchShared(passcode)
              }}
            >
              <input
                type="password"
                className="input-field"
                value={passcode}
                onChange={(e) => setPasscode(e.target.value)}
                placeholder={en ? 'Enter passcode' : '输入访问口令'}
                autoFocus
              />
              <button type="submit" className="btn-primary" disabled={!passcode.trim()}>
                {en ? 'Unlock Report' : '解锁阅读'}
              </button>
            </form>
            {error && <p className="composer-error" role="alert">{error}</p>}
          </div>
        ) : error || !data ? (
          <div className="reader-empty">
            <h3>{error || (en ? 'Unavailable' : '报告不可访问')}</h3>
            <button type="button" className="btn-primary" onClick={onGoHome}>
              {en ? 'Back to DeepIntel' : '返回首页'}
            </button>
          </div>
        ) : (
          <ReportPreview
            report={data.report}
            queryTitle={data.title}
            citations={data.citations}
            readOnly
          />
        )}
      </main>
    </div>
  )
}

/** Zero-API-key interactive showcase gallery modal so new users see ADRS output immediately */
export function ShowcaseReportModal({
  open,
  initialId,
  onClose,
  onTryQuery,
}: {
  open: boolean
  initialId?: string
  onClose: () => void
  onTryQuery?: (query: string) => void
}) {
  const locale = useLocale()
  const en = locale === 'en'
  const [activeId, setActiveId] = useState(initialId || SHOWCASE_REPORTS[0].id)

  useEffect(() => {
    if (initialId) setActiveId(initialId)
  }, [initialId])

  const sample = SHOWCASE_REPORTS.find((s) => s.id === activeId) || SHOWCASE_REPORTS[0]

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={en ? 'Interactive Sample Reports (No API Key Required)' : '成品样板报告（免配置即时体验）'}
      wide
    >
      <div className="showcase-modal-body">
        <div className="showcase-switcher">
          {SHOWCASE_REPORTS.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`studio-mini-pill ${item.id === sample.id ? 'is-active' : ''}`}
              onClick={() => {
                playSound('ui.tab')
                setActiveId(item.id)
              }}
            >
              <span>{en ? item.tagEn : item.tagZh}</span>
            </button>
          ))}
          {onTryQuery && (
            <button
              type="button"
              className="btn-primary"
              style={{ marginLeft: 'auto', height: 30, padding: '0 12px', fontSize: 12 }}
              onClick={() => {
                onTryQuery(en ? sample.queryEn : sample.queryZh)
                onClose()
              }}
            >
              <span>{en ? 'Use This Prompt' : '用同款问题发起研究'}</span>
            </button>
          )}
        </div>
        <ReportPreview
          report={en ? sample.markdownEn : sample.markdownZh}
          queryTitle={en ? sample.titleEn : sample.titleZh}
          citations={sample.citations}
          crawlStats={sample.crawlStats}
          reportAudit={sample.audit}
          readOnly
        />
      </div>
    </Modal>
  )
}
