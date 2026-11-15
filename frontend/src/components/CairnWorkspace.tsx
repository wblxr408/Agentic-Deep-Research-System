import { useState } from 'react'
import type { ReactNode } from 'react'
import { useLocale } from '../i18n'
import { EvidenceDialog } from './EvidenceViewer'
import { Icon } from './Interface'
import type { RetainedCitation } from './RetainedCitations'
import styles from './CairnWorkspace.module.css'

interface Props {
  title: string
  sessionId?: string | null
  citations?: RetainedCitation[]
  internalSources?: boolean
  status?: ReactNode
  section?: 'workflow' | 'records'
  onSection?: (view: 'workflow' | 'report' | 'records') => void
  onNew?: () => void
  onRefresh?: () => void
  refreshing?: boolean
  hidden?: boolean
  children: ReactNode
}

// Source: https://agent.kombai.com/kombai-inspiration-library/sections/card/web/169/index.html
export default function CairnWorkspace({ title, sessionId, citations = [], internalSources, status, section = 'workflow',
  onSection, onNew, onRefresh, refreshing, hidden, children }: Props) {
  const zh = useLocale() === 'zh'
  const [citation, setCitation] = useState<RetainedCitation | null>(null)
  const sources = zh ? '研究来源' : 'Research sources'
  const workflow = zh ? '研究流程' : 'Workflow'
  const report = zh ? '图文报告' : 'Report'
  const records = zh ? '研究记录' : 'Research records'

  return <div className={styles.shell} hidden={hidden}>
    <div className={styles.workspace}>
      <div className={styles.col}>
        <section className={styles.panel} aria-label={sources}>
          <div className={styles['panel-head']}><h2>{sources}</h2></div>
          <div className={styles['panel-body']}>
            <div className={styles['src-row']}><Icon name="search" size={17}/><span className={styles.label}>{zh ? '公开网页' : 'Public web'}</span></div>
            {internalSources && <div className={styles['src-row']}><Icon name="database" size={17}/><span className={styles.label}>{zh ? '补充检索内部资料' : 'Include private documents'}</span></div>}
            <div className={styles['src-divider']} />
            {citations.map((item, index) => <button className={styles['src-row']} type="button" key={item.citation_id} onClick={() => setCitation(item)} title={item.source_title}>
              <span className={styles.filetag} aria-hidden="true">{index + 1}</span>
              <span className={`${styles.label} ${styles.file}`}>{item.source_title}</span>
            </button>)}
            {!citations.length && <p className={styles['src-row']}>{zh ? '引用会随研究结果显示。' : 'Citations appear with the research results.'}</p>}
          </div>
        </section>
      </div>

      <div className={styles.col}>
        <section className={styles.panel} aria-label={section === 'records' ? records : workflow} title={title}>
          <div className={styles['panel-head']}>
            <h2>{section === 'records' ? records : workflow}</h2><span className={styles.spacer} />
            {onRefresh && <button type="button" className={styles.pillbtn} onClick={onRefresh} disabled={refreshing}>{zh ? (refreshing ? '正在刷新' : '刷新记录') : (refreshing ? 'Refreshing' : 'Refresh')}</button>}
            {onNew && <button type="button" className={styles.pillbtn} onClick={onNew}><Icon name="plus" />{zh ? '新研究' : 'New research'}</button>}
          </div>
          <div className={`${styles['panel-body']} ${styles['chat-scroll']}`}>{children}</div>
        </section>
      </div>

      <div className={styles.col}>
        <section className={styles.panel} aria-label={zh ? '研究交付' : 'Research delivery'}>
          <div className={styles['panel-head']}><h2>{zh ? '研究交付' : 'Research delivery'}</h2></div>
          <div className={styles['panel-body']}>
            <section className={styles['studio-section']}>
              {status}
              {onSection ? <div className={styles['notes-grid']}>
                <button type="button" className={`${styles['btn-outline']} ${styles.tile}`} aria-pressed={section === 'workflow'} onClick={() => onSection('workflow')}>{workflow}</button>
                <button type="button" className={`${styles['btn-outline']} ${styles.tile}`} onClick={() => onSection('report')}>{report}</button>
                <button type="button" className={`${styles['btn-outline']} ${styles.tile}`} aria-pressed={section === 'records'} onClick={() => onSection('records')}>{records}</button>
              </div> : <p>{zh ? '开始研究后可查看执行状态、图文报告和研究记录。' : 'Start a study to see its status, report and research records.'}</p>}
            </section>
          </div>
        </section>
      </div>
    </div>
    <EvidenceDialog key={`${sessionId ?? ''}:${citation?.citation_id ?? ''}`} citation={citation} sessionId={sessionId} onClose={() => setCitation(null)} />
  </div>
}
