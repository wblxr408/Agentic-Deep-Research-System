import type { ReactNode } from 'react'
import { useLocale } from '../i18n'
import { Icon } from './Interface'
import styles from './BasaltReport.module.css'

interface Props {
  title: string
  citationCount: number
  status: string
  history: ReactNode
  downloads: ReactNode
  onWorkspace: () => void
  onRecords: () => void
  children: ReactNode
}

// Source: https://agent.kombai.com/kombai-inspiration-library/sections/hero/web/78/index.html
export default function BasaltReport({ title, citationCount, status, history, downloads, onWorkspace, onRecords, children }: Props) {
  const zh = useLocale() === 'zh'
  const destinations = [
    ['body', zh ? '报告正文' : 'Findings', 'book'],
    ['citations', zh ? '引用与来源' : 'Evidence', 'source'],
    ['history', zh ? '报告历史' : 'Versions', 'layers'],
    ['export', zh ? '导出报告' : 'Export', 'download'],
  ]

  return <div className={styles.shell}>
    <div className={styles.topnav} role="group" aria-label={zh ? '报告操作' : 'Report actions'}>
      <button type="button" className={styles.b1} onClick={onRecords}>{zh ? '研究执行记录' : 'Research run records'}</button>
      <button type="button" className={styles.b2} onClick={onWorkspace}>{zh ? '返回研究流程' : 'Back to research workflow'}</button>
    </div>

    <header className={styles.hero}>
      <div className={styles['hero-grid']} aria-hidden="true" />
      <img className={styles['hero-art']} src="/research-process/images/basalt-report-art.svg" alt="" />
      <div className={styles['hero-copy']}><h1>{title}</h1><p className={styles.sub}>{status}<br />
        <i>{zh ? `${citationCount} 条引用` : `${citationCount} citations`}</i></p></div>
    </header>

    <div className={styles.sheet}>
      <section aria-label={zh ? '报告索引' : 'Report index'}>
        <div className={styles.chead}>
          <span className={styles['chead-side']}><Icon name="book" /></span>
          <div className={styles['chead-main']}><h2>{zh ? '报告索引' : 'Report index'}</h2></div>
          <span className={styles['chead-side']}><Icon name="book" /></span>
        </div>
        <div className={styles.tgrid}>{destinations.map(([id, label, icon], index) => <a className={styles.tcard} key={id} href={`#adrs-report-${id}`}>
          <div className={styles['tcard-top']}><span className={styles['tcard-ic']}><Icon name={icon} size={17} /></span><span className={styles['tcard-n']}>{String(index + 1).padStart(2, '0')}</span></div>
          <h3>{label}</h3>
        </a>)}</div>
      </section>

      <div className={styles.reader}>
        <section id="adrs-report-history" aria-label={destinations[2][1]}>{history}</section>
        <section id="adrs-report-export" aria-label={destinations[3][1]}>{downloads ?? <p>{zh ? '报告生成后可导出。' : 'Exports are available when the report is ready.'}</p>}</section>
        <section id="adrs-report-body" aria-label={destinations[0][1]}>{children}</section>
      </div>
    </div>
  </div>
}
