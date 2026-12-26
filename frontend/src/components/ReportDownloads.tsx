import { t, useLocale, uiMessage } from '../i18n'
import { useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react'
import { Icon, safeDataUrl, safeExternalUrl } from './Interface'
import { copyToClipboard } from './http'
import { useToast } from './Toast'
import type { ExportFormat } from './ResearchPreferences'
import type { QuickExportKind } from './ReportPreExportEditor'

const draftNotice = '人工修订草稿 · 未经自动核验 / Manually Edited Draft — Unaudited'

const fileTypes = {
  markdown: ['md','text/markdown'],
  html: ['html','text/html'],
  pdf: ['pdf','application/pdf'],
  docx: ['docx','application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
  pptx: ['pptx','application/vnd.openxmlformats-officedocument.presentationml.presentation'],
  tex: ['tex','application/x-tex'],
  tex_pdf: ['tex.pdf','application/pdf'],
  tex_project: ['tex.zip','application/zip'],
} as const

interface CapabilitiesSnapshot {
  exports?: {
    pdf?: { available: boolean }
    docx?: { available: boolean }
    pptx?: { available: boolean }
    tex_pdf?: { available: boolean; reason?: string | null }
  }
}

export interface ReportArtifact {
  session_id: string
  query: string
  status: string
  report: string | null
  audit_status?: string | null
  created_at: string
  completed_at: string | null
  citations: unknown
  organization_research?: unknown
  organization_result?: unknown
  classification_versions?: unknown
  delivery_view?: {
    title?: string
    report_markdown?: string
    main_report_markdown?: string
    appendix_markdown?: string
    delivery_complete?: boolean
  } | null
  report_audit?: unknown
  report_editorial?: unknown
  budget_state?: unknown
  query_understanding?: unknown
  plan_manifest?: unknown
  plan_history?: unknown
  iteration_control?: unknown
  export_view?: unknown
}

const css = `
:root{--neutral-900:24 26 24;--neutral-200:229 227 219;--accent-500:28 30 36;--surface:#fff;--accent-soft:#eeeff3}
body{margin:0;background:#faf9f5;color:#181a18;font:16px/1.8 -apple-system,BlinkMacSystemFont,"Inter","PingFang SC","Microsoft YaHei",system-ui,sans-serif}
main{max-width:1180px;margin:32px auto;padding:36px;background:white;border:1px solid #e5e3db;border-radius:14px}
h1,h2,h3{line-height:1.4;margin:1.6em 0 .6em}h1{font-size:2em}h2{font-size:1.45em}h3{font-size:1.15em}
a{color:#2d5a9e;overflow-wrap:anywhere}p,li{overflow-wrap:anywhere}table{border-collapse:collapse;width:100%;margin:1em 0}
th,td{border:1px solid #e5e3db;text-align:left;padding:8px}th{background:#f3f1ea}details{padding:12px;border:1px solid #e5e3db;border-radius:10px;margin:12px 0}
summary{cursor:pointer;font-weight:600}pre{white-space:pre-wrap;overflow-wrap:anywhere;padding:14px;background:#f3f1ea;overflow:auto;border-radius:8px}
blockquote{margin-left:0;padding:12px 16px;border-left:3px solid #1c1e24;background:#f7f6f1}
@media(max-width:600px){main{margin:0;padding:16px;border:0}table{max-width:100%}}
@media print{body{background:white}main{border:0;margin:0;padding:0;max-width:none}[data-full-report],[data-print-duplicate="true"]{display:none!important}a{color:inherit}}
`

// Fixed application script operating only on exported report controls.
// Keep offlineScriptHash synchronized with offlineScript when editing.
const offlineScriptHash = 'sha256-yOOLwCZ1KJtP8RzMb3t6kfQSBvcc8Qk/u2w+COpFueQ='
const offlineScript = `
(()=>{
  const activate=(root,index)=>{
    const tabs=Array.from(root.querySelectorAll('[data-layout-tab]'));
    if(!tabs.length||index<0||index>=tabs.length)return;
    tabs.forEach((tab,i)=>{tab.setAttribute('aria-selected',String(i===index));tab.tabIndex=i===index?0:-1});
    root.querySelectorAll('[data-layout-panel]').forEach(panel=>{panel.hidden=Number(panel.dataset.layoutPanel)!==index});
  };
  document.querySelectorAll('.layout-report').forEach(root=>{const tab=root.querySelector('[data-layout-tab][aria-selected="true"]');if(tab)activate(root,Number(tab.dataset.layoutTab))});
  document.addEventListener('click',event=>{
    const target=event.target;if(!(target instanceof Element))return;
    const tab=target.closest('[data-layout-tab]'),nav=target.closest('[data-layout-nav]'),sort=target.closest('[data-layout-sort]');
    if(tab){const root=tab.closest('.layout-report');if(root)activate(root,Number(tab.dataset.layoutTab))}
    if(nav){const root=nav.closest('.layout-report');if(root)activate(root,Number(nav.dataset.layoutNav));const panel=document.getElementById(nav.getAttribute('href').slice(1));if(panel&&panel.tagName==='DETAILS')panel.open=true}
    if(sort){
      const box=sort.closest('[data-layout-table]'),table=box&&box.querySelector('table'),body=table&&table.tBodies[0];
      if(!body)return;
      const column=Number(sort.dataset.layoutSort),head=sort.closest('th'),previous=head&&head.getAttribute('aria-sort'),direction=previous==='ascending'?-1:1;
      table.querySelectorAll('th[aria-sort]').forEach(item=>item.removeAttribute('aria-sort'));
      if(head)head.setAttribute('aria-sort',direction===1?'ascending':'descending');
      Array.from(body.rows).map((row,index)=>({row,index})).sort((a,b)=>{
        const left=a.row.cells[column]?.textContent||'',right=b.row.cells[column]?.textContent||'';
        return left.localeCompare(right,undefined,{numeric:true,sensitivity:'base'})*direction||a.index-b.index;
      }).forEach(item=>body.append(item.row));
    }
    const link=target.closest('a[href^="#report-source-"]');
    if(link){const destination=document.getElementById(link.getAttribute('href').slice(1));const panel=destination&&destination.closest('[data-layout-panel]'),root=panel&&panel.closest('.layout-report');if(root&&panel)activate(root,Number(panel.dataset.layoutPanel));for(let item=destination;item;item=item.parentElement)if(item.tagName==='DETAILS')item.open=true}
  });
  document.addEventListener('input',event=>{
    const field=event.target;if(!(field instanceof HTMLInputElement)||!field.matches('[data-layout-filter]'))return;
    const box=field.closest('[data-layout-table]'),term=field.value.trim().toLocaleLowerCase();
    if(box)box.querySelectorAll('tbody tr').forEach(row=>{row.hidden=!!term&&!(row.dataset.layoutSearch||row.textContent).toLocaleLowerCase().includes(term)});
  });
  document.addEventListener('keydown',event=>{
    const tab=event.target;if(!(tab instanceof HTMLButtonElement)||!tab.matches('[data-layout-tab]')||!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
    const root=tab.closest('.layout-report'),tabs=root&&Array.from(root.querySelectorAll('[data-layout-tab]'));if(!root||!tabs||!tabs.length)return;
    const i=tabs.indexOf(tab),next=event.key==='Home'?0:event.key==='End'?tabs.length-1:(i+(event.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;
    event.preventDefault();activate(root,next);tabs[next].focus();
  });
  let details=[],hidden=[];
  window.addEventListener('beforeprint',()=>{
    details=Array.from(document.querySelectorAll('details')).map(item=>[item,item.open]);
    hidden=Array.from(document.querySelectorAll('[data-layout-panel],tbody tr')).map(item=>[item,item.hidden]);
    details.forEach(([item])=>{item.open=true});hidden.forEach(([item])=>{item.hidden=false});
  });
  window.addEventListener('afterprint',()=>{
    details.forEach(([item,open])=>{item.open=open});hidden.forEach(([item,wasHidden])=>{item.hidden=wasHidden});details=[];hidden=[];
  });
})();
`

function slugFilename(title: string | undefined, fallbackId: string): string {
  const raw = (title || '')
    .trim()
    .replace(/[\\/:*?"<>|]+/g, ' ')
    .replace(/\s+/g, '-')
    .slice(0, 48)
    .replace(/^-+|-+$/g, '')
  return raw || `research-${fallbackId.slice(0, 8)}`
}

export default function ReportDownloads({
  result,
  auditStatus = result.audit_status,
  reportElement,
  onDownloaded,
  overrideMarkdown,
  isEditing = false,
  hasUnsavedEdits = false,
  onToggleEdit,
  beforeExport,
  preparedExportRef,
}: {
  result: ReportArtifact
  auditStatus?: string | null
  reportElement: HTMLDivElement | null
  onDownloaded?: (format:ExportFormat)=>void
  overrideMarkdown?: string | null
  isEditing?: boolean
  hasUnsavedEdits?: boolean
  onToggleEdit?: () => void
  beforeExport?: () => Promise<boolean>
  preparedExportRef?: Ref<(kind: QuickExportKind) => Promise<void>>
}) {
  useLocale()
  const { notify } = useToast()

  const [error, setError] = useState('')
  const [packaging, setPackaging] = useState(false)
  const [pdfBusy, setPdfBusy] = useState<string | null>(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const [capabilities, setCapabilities] = useState<CapabilitiesSnapshot | null>(null)
  const [retry,setRetry] = useState<{format:keyof typeof fileTypes; part:'main'|'appendix'; style?:string}|null>(null)
  const [accessChanged,setAccessChanged] = useState(false)
  const menuWrapRef = useRef<HTMLDivElement>(null)
  const downloadController = useRef(new AbortController())
  useEffect(()=>{
    const controller = new AbortController()
    downloadController.current = controller
    return ()=>controller.abort()
  },[])

  useEffect(() => {
    if (!menuOpen) return
    const onPointerDown = (event: MouseEvent) => {
      if (menuWrapRef.current && !menuWrapRef.current.contains(event.target as Node)) {
        setMenuOpen(false)
      }
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMenuOpen(false)
        menuWrapRef.current?.querySelector('button')?.focus({preventScroll:true})
      }
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [menuOpen])

  useEffect(() => {
    if (!menuOpen || capabilities) return
    let active = true
    void fetch('/api/v1/health/capabilities')
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (active && data) setCapabilities(data as CapabilitiesSnapshot)
      })
      .catch(() => {})
    return () => {
      active = false
    }
  }, [menuOpen, capabilities])

  const hasReportContent = Boolean(result.report && result.report.trim())
  // A click can still hold pre-save props when PATCH and the result refresh finish.
  const manualDraft = result.status === 'completed' && (hasUnsavedEdits || auditStatus === 'manually_edited_unaudited')
  const finalDelivery = result.status === 'completed' && hasReportContent && !manualDraft &&
    auditStatus !== 'unaudited' && result.delivery_view?.delivery_complete === true
  const draftExport = hasReportContent && !finalDelivery
  const canRenderFile = finalDelivery || manualDraft
  const canDownload = !accessChanged && hasReportContent && ['completed', 'paused'].includes(result.status)
  const rejectAccessChange = (status:number) => {
    if (status === 409) {
      setError(t('当前版本尚未通过交付检查或已变化。可导出本地 Markdown 或 HTML 草稿。'))
      return true
    }
    if (![401,403,404,410].includes(status)) return false
    setAccessChanged(true)
    setError(t('权限或交付状态已变化，请重新读取报告。'))
    return true
  }
  const baseFilename = slugFilename(result.delivery_view?.title || result.query, result.session_id)
  const activeMarkdown = overrideMarkdown ?? result.report ?? result.delivery_view?.report_markdown ?? ''

  async function prepareExport() {
    if (!canDownload || downloadController.current.signal.aborted) return false
    try {
      if (beforeExport && !(await beforeExport())) return false
      return !downloadController.current.signal.aborted
    } catch {
      setError(t('保存失败，已停止导出。'))
      return false
    }
  }

  async function handleCopyMarkdown() {
    if (!(await prepareExport()) || !activeMarkdown) return
    const ok = await copyToClipboard(activeMarkdown)
    notify(
      ok ? t('已复制 Markdown 报告') : t('复制失败，请手动选择复制'),
      ok ? 'success' : 'error'
    )
  }

  async function downloadFile(format:keyof typeof fileTypes, part:'main'|'appendix'='main', style?:string) {
    if (pdfBusy || !(await prepareExport())) return
    return downloadPreparedFile(format, part, style)
  }

  async function downloadPreparedFile(format:keyof typeof fileTypes, part:'main'|'appendix'='main', style?:string) {
    if (pdfBusy || !canDownload || downloadController.current.signal.aborted) return
    setMenuOpen(false)
    setError('')
    setRetry(null)
    // The server rechecks publication eligibility against the saved revision.
    setPdfBusy(format)
    const [extension,mime] = fileTypes[format]
    const params = new URLSearchParams()
    if (format === 'pdf') params.set('part', part)
    if (style) params.set('style', style)
    if (manualDraft && format !== 'tex_pdf') params.set('allow_draft', 'true')
    const query = params.toString() ? '?' + params.toString() : ''
    const signal = downloadController.current.signal
    const request = new AbortController()
    const cancel = ()=>request.abort()
    signal.addEventListener('abort',cancel)
    const timer = window.setTimeout(cancel,120000)
    try {
      const response = await fetch(
        `/api/v1/research/${encodeURIComponent(result.session_id)}/report.${extension}${query}`,
        {signal:request.signal,cache:'no-store'}
      )
      if (!response.ok) {
        if (rejectAccessChange(response.status)) return
        const reason = (await response.json().catch(()=>null))?.detail
        const reasons:Record<string,string> = {
          tex_engine_unavailable:t('服务器未安装 TeX 排版引擎。'),
          tex_compile_timeout:t('TeX 排版超时。'),
          tex_compile_failed:t('TeX 编译失败。'),
          tex_compile_busy:t('排版引擎繁忙，请稍后重试。'),
        }
        if (format==='tex_pdf' && Object.prototype.hasOwnProperty.call(reasons,reason)) {
          throw new Error(reasons[reason])
        }
        throw new Error(t('本次导出未完成，可以重试或改用其他格式。'))
      }
      const blob = await response.blob()
      if (signal.aborted) return
      if (!blob.size || blob.type.split(';')[0]!==mime) throw new Error(t('导出内容与所选格式不符。'))
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${baseFilename}${manualDraft ? '-draft' : ''}${format==='pdf'?'-'+part:''}.${extension}`
      document.body.append(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      if (!manualDraft && part==='main' && format !== 'docx') onDownloaded?.(format==='tex_project'?'tex':format)
    } catch (failure) {
      if (signal.aborted) return
      setRetry({format,part,style})
      setError(request.signal.aborted || failure instanceof TypeError || !(failure instanceof Error)
        ? t('本次导出未完成，可以重试或改用其他格式。') : uiMessage(failure.message))
    } finally {
      window.clearTimeout(timer)
      signal.removeEventListener('abort',cancel)
      setPdfBusy(null)
    }
  }

  async function downloadPackage() {
    if (packaging || !finalDelivery || accessChanged) return
    setPackaging(true)
    setError('')
    setRetry(null)
    try {
      if (!(await prepareExport())) return
      const response = await fetch(
        `/api/v1/research/${encodeURIComponent(result.session_id)}/source-package`,
        {signal:downloadController.current.signal,cache:'no-store'}
      )
      if (rejectAccessChange(response.status)) return
      if (!response.ok) throw new Error(t('资料包暂时无法下载，请重新读取报告后重试。'))
      const blob = await response.blob()
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${baseFilename}-sources.zip`
      document.body.append(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (failure) {
      setError(
        failure instanceof Error
          ? uiMessage(failure.message)
          : t('资料包暂时无法下载，请重新读取报告后重试。')
      )
    } finally {
      setPackaging(false)
    }
  }

  type LocalFormat = 'md' | 'json' | 'html' | 'print' | 'main-md' | 'appendix-md' | 'print-main' | 'print-appendix'

  async function download(format: LocalFormat) {
    if (await prepareExport()) return downloadPrepared(format)
  }

  async function downloadPrepared(format: LocalFormat) {
    setMenuOpen(false)
    setRetry(null)
    try {
      setError('')
      if (!canDownload || !result.report) throw new Error(t('研究完成并取得有效报告后才能下载。'))
      let content: string
      const readerReport = activeMarkdown
      // A save can finish while this handler still holds the old render's props.
      // Only the server can rebuild the disclosed JSON and split the appendix.
      let snapshot = result
      if (readerReport !== result.report && ['json', 'main-md', 'appendix-md'].includes(format)) {
        const response = await fetch(`/api/v1/research/${encodeURIComponent(result.session_id)}`, {
          signal: downloadController.current.signal, cache: 'no-store',
        })
        if (rejectAccessChange(response.status)) return
        if (!response.ok) throw new Error(t('无法读取保存后的报告。'))
        snapshot = await response.json() as ReportArtifact
        if (snapshot.report !== readerReport) throw new Error(t('报告版本已变化，请刷新后再导出。'))
      }
      const printing = format === 'print' || format.startsWith('print-')
      if (format === 'main-md') content = snapshot.delivery_view?.main_report_markdown || readerReport
      else if (format === 'appendix-md') {
        content = snapshot.delivery_view?.appendix_markdown || ''
        if (!content) throw new Error(t('本报告没有单独的技术附录。'))
      } else if (format === 'md') content = readerReport
      else if (format === 'json') {
        if (!snapshot.export_view) throw new Error(t('尚未取得服务端生成的导出视图，请重新读取报告。'))
        content = JSON.stringify(snapshot.export_view, null, 2)
      } else {
        if (!reportElement) throw new Error(t('报告预览尚未就绪，请稍后重试。'))
        const clone = reportElement.cloneNode(true) as HTMLDivElement
        clone.querySelector('.pre-export-editor-shell')?.remove()
        clone.querySelector<HTMLElement>('[data-report-paper]')?.style.removeProperty('display')
        if (format === 'print-main' || format === 'print-appendix') {
          const first = clone.querySelector('.reader-prose > [data-appendix-start]')
          const appendix = clone.querySelector('[data-report-appendix]')
          if (first?.parentElement && appendix) {
            const range = document.createRange()
            range.selectNodeContents(first.parentElement)
            range.setStartBefore(first)
            appendix.prepend(range.extractContents())
          }
        }
        if (format === 'print-main') {
          clone
            .querySelectorAll('[data-report-appendix],[data-full-report]')
            .forEach((element) => element.remove())
        }
        if (format === 'print-appendix') {
          const appendix = clone.querySelector('[data-report-appendix]')
          if (!appendix) throw new Error(t('本报告没有单独的技术附录。'))
          const sources = clone.querySelector('[data-report-references]')
          const styles = Array.from(clone.querySelectorAll('style'))
          clone.replaceChildren(...styles, appendix, ...(sources ? [sources] : []))
        }
        const usedReferences = new Set(
          Array.from(readerReport.matchAll(/\[(?:citation:)?(\d+)\]/g), (match) => 'citation:' + match[1])
        )
        const citationRows = Array.isArray(result.citations) ? result.citations : []
        const missing = citationRows.filter((citation: unknown) => {
          if (!citation || typeof citation !== 'object' || !('citation_id' in citation)) return false
          if (!usedReferences.has(String(citation.citation_id))) return false
          const id = String(citation.citation_id).replace(/[^a-zA-Z0-9-]/g, '-')
          return !clone.querySelector(`[id="report-source-${id}"]`)
        }) as Array<{
          citation_id: string
          source_title?: string
          source_url?: string
          extracted_evidence?: string
        }>
        if (missing.length) {
          const references = document.createElement('details')
          const heading = document.createElement('summary')
          const list = document.createElement('ol')
          references.setAttribute('data-report-references', '')
          heading.textContent = t('参考资料')
          references.append(heading, list)
          missing.forEach((citation) => {
            const item = document.createElement('li')
            item.id = 'report-source-' + citation.citation_id.replace(/[^a-zA-Z0-9-]/g, '-')
            item.textContent = `[${citation.citation_id.replace('citation:', '')}] ${citation.source_title || ''}`
            const url = safeExternalUrl(citation.source_url)
            if (url) {
              const link = document.createElement('a')
              link.href = url
              link.textContent = ' · ' + t('查看来源')
              link.target = '_blank'
              link.rel = 'noopener noreferrer'
              item.append(link)
            }
            if (citation.extracted_evidence) {
              const quote = document.createElement('p')
              quote.textContent = citation.extracted_evidence
              item.append(quote)
            }
            list.append(item)
          })
          clone.append(references)
        }
        clone.querySelectorAll<HTMLElement>('.citation-button[data-citation-id]').forEach((element) => {
          const id = element.dataset.citationId || ''
          const link = document.createElement('a')
          link.href = '#report-source-' + id.replace(/[^a-zA-Z0-9-]/g, '-')
          link.textContent = element.textContent
          link.className = 'citation-button'
          element.replaceWith(link)
        })
        clone
          .querySelectorAll(
            '[data-app-only],button:not([data-report-offline]),script,iframe,object,embed,.evidence-cards,.reader-toc-rail,.reader-progress-track,.citation-popover'
          )
          .forEach((element) => element.remove())
        clone
          .querySelectorAll('[data-report-page],tbody tr')
          .forEach((element) => element.removeAttribute('hidden'))
        clone.querySelectorAll<HTMLInputElement>('[data-layout-filter]').forEach((element) => {
          element.value = ''
          element.removeAttribute('value')
        })
        clone
          .querySelectorAll('[data-chart-edge]')
          .forEach((element) => element.setAttribute('stroke', 'var(--accent)'))
        clone
          .querySelectorAll('[data-chart-radius]')
          .forEach((element) => element.setAttribute('r', element.getAttribute('data-chart-radius') || '4'))
        clone.querySelectorAll('[data-chart-bar]').forEach((element) => {
          element.setAttribute('opacity', '1')
          element.removeAttribute('stroke')
        })
        clone.querySelectorAll('[data-chart-selection]').forEach((element) => element.remove())
        clone.querySelectorAll('[role="button"]').forEach((element) => {
          element.removeAttribute('role')
          element.removeAttribute('tabindex')
          element.removeAttribute('aria-pressed')
        })
        clone.querySelectorAll('details').forEach((element) =>
          element.classList.contains('layout-section') || element.hasAttribute('data-chart-table')
            ? element.setAttribute('open', '')
            : element.removeAttribute('open')
        )
        clone.querySelectorAll<HTMLElement>('.source-page-offline').forEach((element) => {
          element.style.display = 'block'
        })
        clone.querySelectorAll('img').forEach((element) => {
          const safeSrc = safeDataUrl(element.getAttribute('src') || element.src, [
            'image/png',
            'image/jpeg',
            'image/webp',
            'image/gif',
            'image/svg+xml',
          ])
          if (!safeSrc) {
            const label = document.createElement('p')
            label.textContent = t('外部图片未打包：{0}', element.alt || element.src)
            element.replaceWith(label)
          } else {
            element.setAttribute('src', safeSrc)
          }
        })
        const doc = document.implementation.createHTMLDocument(
          result.delivery_view?.title || result.query
        )
        doc.documentElement.lang = document.documentElement.lang || 'zh-CN'
        const charset = doc.createElement('meta')
        charset.setAttribute('charset', 'utf-8')
        doc.head.prepend(charset)
        const viewport = doc.createElement('meta')
        viewport.name = 'viewport'
        viewport.content = 'width=device-width,initial-scale=1'
        doc.head.append(viewport)
        const csp = doc.createElement('meta')
        csp.httpEquiv = 'Content-Security-Policy'
        csp.content = `default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src '${offlineScriptHash}'; base-uri 'none'; form-action 'none'`
        doc.head.append(csp)
        const style = doc.createElement('style')
        style.textContent = css
        doc.head.append(style)
        if (draftExport) {
          const notice = doc.createElement('aside')
          notice.textContent = manualDraft ? draftNotice : t('草稿：审核尚未完成，不能作为已验收报告。')
          notice.style.cssText = 'border:2px solid currentColor;padding:12px;font-size:16px;font-weight:bold'
          doc.body.append(notice)
        }
        const main = doc.createElement('main')
        main.append(...Array.from(clone.childNodes))
        doc.body.append(main)
        const script = doc.createElement('script')
        script.textContent = offlineScript
        doc.body.append(script)
        content = '<!doctype html>\n' + doc.documentElement.outerHTML
      }

      if (manualDraft && (format === 'main-md' || format === 'appendix-md')) {
        content = `> **${draftNotice}**\n\n${content}`
      }
      if (printing) {
        const frame = document.createElement('iframe')
        frame.title = t('报告打印')
        frame.setAttribute('sandbox', 'allow-same-origin allow-modals')
        frame.style.cssText = 'position:fixed;width:1px;height:1px;left:-10000px;border:0'
        frame.onload = () => {
          try {
            const target = frame.contentWindow
            if (!target) throw new Error(t('无法打开打印视图。'))
            frame.contentDocument
              ?.querySelectorAll('details')
              .forEach((element) => element.setAttribute('open', ''))
            target.addEventListener('afterprint', () => frame.remove(), { once: true })
            target.focus()
            target.print()
          } catch {
            frame.remove()
            setError(t('浏览器未允许打印；请下载HTML后在浏览器中打印。'))
          }
        }
        frame.srcdoc = content
        document.body.append(frame)
        return
      }

      const mime =
        format === 'html' ? 'text/html' : format === 'json' ? 'application/json' : 'text/markdown'
      const objectUrl = URL.createObjectURL(new Blob([content], { type: mime + ';charset=utf-8' }))
      const extension = format.endsWith('-md') ? 'md' : format
      const suffix =
        (draftExport ? '-draft' : '') + (format.endsWith('-md') ? '-' + format.replace('-md', '') : '')
      const anchor = document.createElement('a')
      anchor.href = objectUrl
      anchor.download = `${baseFilename}${suffix}.${extension}`
      document.body.append(anchor)
      anchor.click()
      anchor.remove()
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
      if (!draftExport && format==='html') onDownloaded?.('html')
    } catch (failure) {
      setError(
        failure instanceof Error ? uiMessage(failure.message) : t('报告导出失败，请重试。')
      )
    }
  }

  // ReportPreview runs the same beforeExport hook first. Use the current
  // revision and the same file, print and offline renderers as the menu.
  useImperativeHandle(preparedExportRef, () => async (kind: QuickExportKind) => {
    if (kind === 'print') return downloadPrepared(kind)
    if (kind === 'md' || kind === 'html') {
      return manualDraft ? downloadPreparedFile(kind === 'md' ? 'markdown' : kind) : downloadPrepared(kind)
    }
    if (kind === 'ieee_tex') return downloadPreparedFile('tex', 'main', 'ieee')
    return downloadPreparedFile(kind)
  })

  return (
    <div className="report-downloads" aria-label={t('报告下载')}>
      {draftExport && (
        <span className="tag" style={{ color: 'var(--warning)' }} title={t('草稿：审核尚未完成，不能作为已验收报告。')}>
          {manualDraft ? t('修订草稿 · 未经自动核验') : t('草稿')}
        </span>
      )}
      {onToggleEdit && (
        <button
          type="button"
          className={`btn-secondary report-edit-trigger ${isEditing ? 'is-editing' : ''}`}
          aria-pressed={isEditing}
          disabled={!canDownload}
          onClick={onToggleEdit}
          title={t('导出前手动修改正文、表格与图表')}
        >
          <Icon name="edit" size={14} />
          <span>{isEditing ? t('正在编辑') : t('编辑正文')}</span>
          {hasUnsavedEdits && <i className="report-edit-dirty-dot" aria-label={t('有未保存修改')} />}
        </button>
      )}
      <button
        type="button"
        className="btn-secondary"
        aria-label={t('一键复制 Markdown')}
        title={t('一键复制 Markdown')}
        disabled={!canDownload}
        onClick={() => void handleCopyMarkdown()}
      >
        <Icon name="copy" size={14} />
        <span>{t('复制 Markdown')}</span>
      </button>

      <div className="dropdown-wrap" ref={menuWrapRef}>
        <button
          type="button"
          className="btn-primary"
          disabled={!canDownload || !!pdfBusy || packaging}
          aria-label={pdfBusy || packaging ? t('正在导出…') : manualDraft ? t('导出修订草稿') : t('导出')}
          title={!canDownload ? t('等待完整交付确认后再导出。') : undefined}
          aria-expanded={menuOpen}
          aria-haspopup="menu"
          onClick={() => { setError(''); setRetry(null); setMenuOpen((prev) => !prev) }}
        >
          <Icon name="download" size={14} />
          <span>{pdfBusy || packaging ? t('正在导出…') : manualDraft ? t('导出修订草稿') : t('导出')}</span>
          <Icon name="chevron" size={13} />
        </button>

        {menuOpen && (
          <div className="dropdown-menu" role="menu">
            {onToggleEdit && (
              <>
                <button
                  type="button"
                  className="dropdown-item"
                  onClick={() => {
                    setMenuOpen(false)
                    if (!isEditing) onToggleEdit()
                  }}
                >
                  <Icon name="edit" size={14} />
                  <span>{t('导出前手动修改与校对…')}</span>
                </button>
                <div className="dropdown-sep" />
              </>
            )}
            <button
              type="button"
              className="dropdown-item"
              disabled={!canRenderFile || !!pdfBusy || capabilities?.exports?.docx?.available === false}
              onClick={() => void downloadFile('docx')}
            >
              <Icon name="download" size={14} />
              <span>{t('下载 Word 文档 (.docx)')}</span>
            </button>
            <button type="button" className="dropdown-item" disabled={!canRenderFile || !!pdfBusy} onClick={() => void downloadFile('pdf')}>
              <Icon name="download" size={14} />
              <span>{t('下载主文 PDF')}</span>
            </button>
            <button type="button" className="dropdown-item" disabled={!canRenderFile || !!pdfBusy} onClick={() => void downloadFile('pptx')}>
              <Icon name="download" size={14} />
              <span>{t('下载 PPTX 演示文稿')}</span>
            </button>
            <button
              type="button"
              className="dropdown-item"
              disabled={!finalDelivery || capabilities?.exports?.tex_pdf?.available === false}
              title={
                capabilities?.exports?.tex_pdf?.available === false
                  ? t('当前服务器未安装 TeX 引擎，可选 PDF 或 Word 导出')
                  : undefined
              }
              onClick={() => void downloadFile('tex_pdf')}
            >
              <Icon name="download" size={14} />
              <span>
                {capabilities?.exports?.tex_pdf?.available === false
                  ? t('TeX PDF（服务器未装 TeX）')
                  : t('下载 TeX 编译 PDF')}
              </span>
            </button>
            <button type="button" className="dropdown-item" disabled={!canRenderFile} onClick={()=>void downloadFile('tex')}>
              <Icon name="source" size={14}/>{t('下载 TeX 源码')}
            </button>
            <button type="button" className="dropdown-item" disabled={!canRenderFile} onClick={()=>void downloadFile('tex', 'main', 'ieee')}>
              <Icon name="source" size={14}/>{t('下载 IEEE 双栏 LaTeX (.tex)')}
            </button>
            <button type="button" className="dropdown-item" disabled={!canRenderFile} onClick={()=>void downloadFile('tex_project')}>
              <Icon name="folder" size={14}/>{t('下载 TeX 工程包（含图）')}
            </button>
            <button type="button" className="dropdown-item" disabled={!canDownload} onClick={() => download('print')}>
              <Icon name="source" size={14} />
              <span>{t('打印 / 另存 PDF')}</span>
            </button>
            <div className="dropdown-sep" />
            <button type="button" className="dropdown-item" disabled={!canDownload} onClick={() => canRenderFile ? void downloadFile('markdown') : download('md')}>
              <Icon name="source" size={14} />
              <span>{t('下载 Markdown')}</span>
            </button>
            <button type="button" className="dropdown-item" disabled={!canDownload} onClick={() => canRenderFile ? void downloadFile('html') : download('html')}>
              <Icon name="source" size={14} />
              <span>{t('下载 HTML')}</span>
            </button>
            {finalDelivery && <button type="button" className="dropdown-item" onClick={()=>download('html')}>
              <Icon name="source" size={14}/>{t('下载交互版 HTML')}
            </button>}
            <button type="button" className="dropdown-item" disabled={!canDownload} onClick={() => download('json')}>
              <Icon name="database" size={14} />
              <span>{t('下载研究数据')}</span>
            </button>
            <button type="button" className="dropdown-item" disabled={!finalDelivery || packaging} onClick={() => { setMenuOpen(false); void downloadPackage() }}>
              <Icon name="folder" size={14} />
              <span>{packaging ? t('正在打包…') : t('下载资料包')}</span>
            </button>
            {result.delivery_view?.appendix_markdown && (
              <>
                <div className="dropdown-sep" />
                <button type="button" className="dropdown-item" disabled={!canRenderFile || !!pdfBusy} onClick={() => void downloadFile('pdf','appendix')}>
                  <span>{t('下载技术附录 PDF')}</span>
                </button>
                <button type="button" className="dropdown-item" disabled={!canDownload} onClick={() => download('main-md')}>
                  <span>{t('下载主文 Markdown')}</span>
                </button>
                <button type="button" className="dropdown-item" disabled={!canDownload} onClick={() => download('appendix-md')}>
                  <span>{t('下载技术附录 Markdown')}</span>
                </button>
                <button type="button" className="dropdown-item" disabled={!canDownload} onClick={() => download('print-main')}>
                  <span>{t('打印主文')}</span>
                </button>
                <button type="button" className="dropdown-item" disabled={!canDownload} onClick={() => download('print-appendix')}>
                  <span>{t('打印技术附录')}</span>
                </button>
              </>
            )}
          </div>
        )}
      </div>

      {error && (
        <p role="alert" className="composer-error" style={{ margin: 0, padding: '6px 10px', fontSize: 12 }}>
          {uiMessage(error)}
          {retry && <button type="button" className="choice-text-button" onClick={()=>void downloadFile(retry.format,retry.part,retry.style)}>
            {t('重试导出')}
          </button>}
          {retry?.format==='tex_pdf' && <button type="button" className="choice-text-button" onClick={()=>void downloadFile('tex')}>
            {t('改为下载 TeX 源码')}
          </button>}
          {retry && retry.format!=='markdown' && <button type="button" className="choice-text-button" onClick={()=>void downloadFile('markdown')}>
            {t('改为下载 Markdown')}
          </button>}
          {accessChanged && <button type="button" className="choice-text-button" onClick={()=>window.location.reload()}>
            {t('重新读取')}
          </button>}
          <button type="button" className="btn-ghost" aria-label={t('关闭提示')} onClick={()=>setError('')}><Icon name="close" size={14}/></button>
        </p>
      )}
    </div>
  )
}
