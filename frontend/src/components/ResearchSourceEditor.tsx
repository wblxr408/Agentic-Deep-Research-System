import { useState } from 'react'
import { t, uiMessage, useLocale } from '../i18n'
import { Modal } from './Interface'
import { useIngestion } from './IngestionPanel'

export interface SourceAdjustment {
  add_source_urls: string[]
  exclude_evidence_ids: string[]
}

export default function ResearchSourceEditor({ sessionId, busy, error, onClose, onSubmit }: {
  sessionId: string; busy: boolean; error: string; onClose: () => void; onSubmit: (value: SourceAdjustment) => void;
}) {
  useLocale()
  const [urls, setUrls] = useState('')
  const [excluded, setExcluded] = useState<string[]>([])
  const ledger = useIngestion(sessionId)
  const sources = Object.values(ledger.data?.view?.sources || {}).filter(source =>
    source.source_type === 'web' && !source.excluded_from_analysis && source.evidence_ids.length > 0)
  const added = [...new Set(urls.split(/\r?\n/).map(url => url.trim()).filter(Boolean))]
  const valid = added.length <= 5 && excluded.length <= 30 && added.every(url => {
    try { const value = new URL(url); return value.protocol === 'https:' && !value.username && !value.password }
    catch { return false }
  })
  return <Modal open onClose={onClose} title={t('调整本次研究的资料')}>
    <p>{t('原任务会沿用已保存进度和剩余额度。排除的来源仍可下载。')}</p>
    <label className="choice-field"><span>{t('补充公开论文或资料链接')}</span>
      <textarea aria-label={t('补充公开论文或资料链接')} rows={3} maxLength={10240} value={urls} onChange={event => setUrls(event.target.value)}
        placeholder="https://…"/>
      <small>{t('每行一个 HTTPS 链接，最多五个。')}</small>
    </label>
    {ledger.isPending && <p role="status">{t('正在读取已保存资料…')}</p>}
    {ledger.error && <p role="alert">{uiMessage(ledger.error.message)}</p>}
    {sources.length > 0 && <fieldset><legend>{t('从本次分析排除')}</legend><div className="research-source-options">
      {sources.map(source => {
        const id = source.evidence_ids[0]
        return <label key={source.source_id}><input type="checkbox" checked={excluded.includes(id)}
          onChange={event => setExcluded(event.target.checked ? [...excluded, id] : excluded.filter(item => item !== id))}/>
          {source.title || source.source_url || t('保留来源')}</label>
      })}
    </div></fieldset>}
    {!valid && <p role="alert">{t('请检查 HTTPS 链接和选择数量。一次最多补充五份、排除三十份。')}</p>}
    {error && <p role="alert">{error}</p>}
    <div className="run-control-actions"><button type="button" className="btn-secondary" onClick={onClose}>{t('取消')}</button>
      <button type="button" className="btn-primary" disabled={busy || !valid || (!added.length && !excluded.length)}
        onClick={() => onSubmit({add_source_urls:added,exclude_evidence_ids:excluded})}>
        {busy ? t('正在继续…') : t('应用并继续研究')}</button></div>
  </Modal>
}
