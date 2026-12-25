import {useLocale,t,uiMessage} from '../i18n'
import { useRef, useState,useId } from 'react'
import type { ReactNode } from 'react'
import { Icon, Modal, safeDataUrl } from './Interface'
import type {LayoutBinding} from './ReportLayoutView'
import SourcePageGallery,{ChapterSourceFigures} from './SourcePageGallery'
import type {ChapterFigure,SourcePage} from './SourcePageGallery'
import type {RetainedCitation} from './RetainedCitations'

interface Point { label: string; value: number | null; metric_id?: string | null }
interface PublicationEvent {
  event_id:string;label:string;lower:string;upper:string;precision:string;date_label:string
  date_kind:string;date_basis:string;detail:string;citation_ids:string[]
  date_binding:{date_proofs:Array<{source_url:string;quote:string}>}
}
interface RelationEdge {
  source: string; target: string; label: string; kind?: string; status?: string
  citation_ids?:string[]
  relation?:string
  proofs?: Array<{ evidence_id: string; source_url: string; start?: number; end?: number; quote?: string }>
}
export interface DeliveryChart {
  rendered_assets?: Array<{kind:string;presentation:string;drawing_skill_id?:string;svg:string;png:string;pdf?:string;notes:string[];
    rendered_subset?:Record<string,number>;dpi:number;size_inches:{width:number;height:number}}
  >
  chart_id: string; title: string; kind: string; module?: string; unit_label: string
  snapshot_id?: string | null; points?: Point[]; total_points?: number; total_edges?: number; truncated?: boolean
  nodes?: Array<{ id: string; label: string;x?:number;y?:number;citation_ids?:string[] }>; edges?: RelationEdge[]; note: string
  citation_ids?: string[]
  events?:PublicationEvent[];total_events?:number
  columns?: string[]; rows?: Array<{ values: string[]; citation_ids: string[] }>
}
export interface DeliveryView {
  schema_version: string; artifact_id: string; title: string; template: string; theme: string
  report_markdown?: string
  delivery_complete?: boolean
  main_report_markdown?: string; appendix_markdown?: string
  task_id:string;source_media?:{status:string;pages:SourcePage[];reason?:string}
  citations?: Array<Omit<RetainedCitation,'source_title'> & {source_title?:string}>
  layout_binding?: LayoutBinding | null
  template_revision?:{template_id:string;version:number;modified_for_task:boolean}|null
  configuration_origin: string; pages: Array<{
    page_id: string; title: string; question: string; module: string | null; markdown: string
    content_match: string; citation_ids: string[]; charts: Array<{ chart_id: string; kind: string; drawing_skill_id?:string }>; gaps: string[]
    source_figures?:ChapterFigure[];source_figure_gap?:boolean;source_figure_heading_line?:number
    chart_heading_line?:number;timeline_gap?:string
  }>
  charts: DeliveryChart[]; drawing: { requested_mode: string; requested_skill_ids: string[]; status: string; reason?: string | null }
  formats: Array<{ format: string; status: string; alternative?: string | null }>
  audit?: { total_claims?: number; supported_claims?: number; checked_claims?: number; needs_review?: boolean
    claims?: Array<{ claim_id: string; text: string; status: string; reason: string; citation_ids?: string[] }> } | null
  gaps: string[]; statistics?: unknown; sources?: unknown
  module_results: Record<string, unknown>
}

export const deliveryStyles = `
.adrs-delivery{--d-paper:var(--surface,#ffffff);--d-ink:var(--ink,#181a18);--d-muted:var(--muted,#606760);--d-soft:var(--accent-soft,#eeeff3);--d-line:var(--line,rgba(22,24,22,.12));--d-accent:var(--accent,#1c1e24);color:var(--d-ink);background:var(--d-paper);padding:0;font:15.5px/1.88 var(--sans,system-ui,sans-serif)}


.adrs-delivery h2{font-family:var(--font-editorial,var(--display,Georgia,serif));font-size:24px;font-weight:500;line-height:1.38;margin:0 0 12px;letter-spacing:-0.015em}.adrs-delivery h3{font-size:17.5px;font-weight:600;margin:18px 0 10px}
.adrs-delivery nav{display:flex;gap:7px;flex-wrap:wrap;margin:14px 0}.adrs-delivery a{color:var(--d-accent)}
.adrs-delivery nav a,.adrs-delivery button{border:1px solid var(--d-line);border-radius:var(--radius-sm,8px);padding:6px 12px;color:var(--d-ink);background:var(--d-paper);cursor:pointer;font-size:13px;transition:border-color 150ms cubic-bezier(.16,1,.3,1),background-color 150ms,color 150ms}
.adrs-delivery nav [aria-current="page"]{background:var(--d-soft);border-color:var(--d-accent);color:var(--d-accent);font-weight:600}
.adrs-delivery article{scroll-margin-top:24px;border-top:1px solid var(--line);padding-top:20px}
.adrs-delivery figure,.adrs-delivery details{padding:16px 18px;border:1px solid var(--d-line);border-radius:var(--cindy-radius-md,12px);margin:16px 0;background:color-mix(in srgb,var(--surface-subtle,#f3f1ea) 40%,var(--d-paper))}
.adrs-delivery figcaption{font-weight:600}.adrs-delivery p{margin:8px 0}.adrs-delivery summary{cursor:pointer;font-weight:600}
.adrs-delivery table{border-collapse:collapse;width:100%;font-size:13.5px;font-variant-numeric:tabular-nums}.adrs-delivery th,.adrs-delivery td{padding:9px 12px;border:0;border-bottom:1px solid var(--d-line);text-align:left;overflow-wrap:anywhere}.adrs-delivery th{font-weight:600;background:color-mix(in srgb,var(--surface-subtle,#f3f1ea) 70%,transparent);border-bottom:1.5px solid var(--line-strong,var(--d-line))}.adrs-delivery tbody tr:hover{background:color-mix(in srgb,var(--d-soft) 40%,transparent)}
.adrs-delivery pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;max-height:480px;overflow:auto}
.adrs-delivery .gap{padding:10px 14px;background:var(--d-soft);border-left:3px solid var(--d-accent);border-radius:0 8px 8px 0}
.adrs-delivery .chart-frame{overflow:auto}.adrs-delivery .chart-frame>svg{width:100%;min-width:460px;display:block}.adrs-delivery .chart-frame>svg text{fill:var(--d-ink);font:12px var(--mono,ui-monospace,system-ui,sans-serif)}.adrs-delivery .chart-frame>svg rect{transition:opacity 160ms,filter 160ms}.adrs-delivery .chart-frame>svg g[role="button"]:hover rect{filter:brightness(1.08)}
.adrs-delivery:fullscreen{overflow:auto;border-radius:0;padding:32px}.adrs-delivery [hidden]{display:none}
@media(max-width:600px){.adrs-delivery{padding:12px}.adrs-delivery h2{font-size:20px}}
@media print{.adrs-delivery{--d-paper:#fff!important;--d-ink:#111!important;--d-soft:#eee!important;--d-line:#aaa!important;--d-accent:#333!important}
.adrs-delivery [data-app-only]{display:none!important}.adrs-delivery [data-report-page]{display:block!important;break-before:page}
.adrs-delivery pre{max-height:none;overflow:visible}.adrs-delivery figure{break-inside:avoid}}
`

const flowRelations:Record<string,string>={data_flow:'数据流',control_flow:'控制流',dependency:'依赖',feedback:'反馈'}
function MechanismDiagram({chart}:{chart:DeliveryChart}) {
  const marker='mechanism-'+useId().replace(/:/g,'')
  const nodes=chart.nodes||[],edges=chart.edges||[]
  const positions=new Map(nodes.map(node=>[node.id,{x:(node.x??.5)*760,y:20+(node.y??.5)*420}]))
  const colors:Record<string,string>={data_flow:'#0072B2',control_flow:'#009E73',dependency:'#8c564b',feedback:'#CC79A7'}
  return <svg viewBox="0 0 760 480" role="img" aria-label={chart.title}>
    <defs>{Object.entries(colors).map(([kind,color])=><marker key={kind} id={marker+kind} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill={color}/></marker>)}</defs>
    {edges.map((edge,index)=>{
      const a=positions.get(edge.source),b=positions.get(edge.target)
      if(!a||!b)return null
      const dx=b.x-a.x,dy=b.y-a.y,self=edge.source===edge.target,side=a.x>456?-1:1
      const fraction=Math.min(dx?78/Math.abs(dx):Infinity,dy?22/Math.abs(dy):Infinity)
      const x1=self?a.x+side*78:a.x+dx*fraction,y1=self?a.y-10:a.y+dy*fraction
      const x2=self?x1:b.x-dx*fraction,y2=self?a.y+10:b.y-dy*fraction
      const path=self?`M${x1} ${y1} C${a.x+side*150} ${a.y-55},${a.x+side*150} ${a.y+55},${x2} ${y2}`:`M${x1} ${y1} L${x2} ${y2}`
      const rel = edge.relation || 'data_flow'
      return <g key={index}><path d={path} stroke={colors[rel]} fill="none" strokeWidth="2" strokeDasharray={rel==='feedback'?'8 4 2 4':rel==='dependency'?'2 4':rel==='control_flow'?'7 4':undefined} markerEnd={`url(#${marker+rel})`}/>
        <text x={self?a.x+side*122:(x1+x2)/2} y={self?a.y:(y1+y2)/2-6} textAnchor="middle" stroke="var(--paper)" strokeWidth="3" paintOrder="stroke">{edge.label.slice(0,12)}{edge.label.length>12?'…':''}</text><title>{flowRelations[edge.relation||'']}: {edge.label}</title></g>
    })}
    {nodes.map(node=>{
      const point=positions.get(node.id)!,label=node.label.length>24?node.label.slice(0,23)+'…':node.label
      return <g key={node.id}><rect x={point.x-78} y={point.y-22} width="156" height="44" rx="7" fill="var(--paper)" stroke="var(--accent)"/>
        <text x={point.x} y={point.y+(label.length>12?-4:4)} textAnchor="middle">{label.slice(0,12)}{label.length>12&&<tspan x={point.x} dy="16">{label.slice(12)}</tspan>}</text><title>{node.label}</title></g>
    })}
    {Object.entries(colors).map(([kind,color],index)=><g key={kind}><line x1={95+index*165} x2={120+index*165} y1="451" y2="451" stroke={color} strokeWidth="2"/><text x={126+index*165} y="455">{t(flowRelations[kind])}</text></g>)}
  </svg>
}

function MechanismTable({chart}:{chart:DeliveryChart}) {
  const nodes=chart.nodes||[],names=new Map(nodes.map(node=>[node.id,node.label]))
  const refs=(ids?:string[])=>ids?.map(id=>`[${id.replace('citation:','')}]`).join(' ')
  return <><table><thead><tr><th>{t('组件')}</th><th>{t('来源')}</th></tr></thead><tbody>{nodes.map(node=><tr key={node.id}><td>{node.label}</td><td>{refs(node.citation_ids)}</td></tr>)}</tbody></table>
    <table><thead><tr><th>{t('起点')}</th><th>{t('关系')}</th><th>{t('终点')}</th><th>{t('说明')}</th><th>{t('来源')}</th></tr></thead><tbody>{chart.edges?.map((edge,index)=><tr key={index}><td>{names.get(edge.source)}</td><td>{t(flowRelations[edge.relation||'']||'关系')}</td><td>{names.get(edge.target)}</td><td>{edge.label}</td><td>{refs(edge.citation_ids)}</td></tr>)}</tbody></table></>
}

function EventTimeline({events,selected,choose}:{events:PublicationEvent[];selected:string;choose:(id:string)=>void}) {
  const lower=Math.min(...events.map(event=>Date.parse(event.lower))),upper=Math.max(...events.map(event=>Date.parse(event.upper)))
  if(!Number.isFinite(lower)||!Number.isFinite(upper))return <p className="gap">{t('时间轴日期不可用')}</p>
  const span=Math.max(86400000,upper-lower),x=(date:string)=>250+(Date.parse(date)-lower)/span*450
  return <>{Array.from({length:Math.ceil(events.length/8)},(_,panel)=>{
    const rows=events.slice(panel*8,panel*8+8),height=rows.length*64+65
    return <div key={panel}>
      <svg viewBox={`0 0 760 ${height}`} role="img" aria-label={`${t('发表事件时间轴')} ${panel+1}`} style={{width:'100%',minWidth:650}}>
        <line x1="250" x2="700" y1="27" y2="27" stroke="var(--accent)"/>
        <text x="250" y="18">{events.find(event=>Date.parse(event.lower)===lower)?.lower}</text>
        <text x="700" y="18" textAnchor="end">{events.find(event=>Date.parse(event.upper)===upper)?.upper}</text>
        {rows.map((event,index)=>{
          const y=70+index*64,start=x(event.lower),end=x(event.upper)
          return <g key={event.event_id} role="button" tabIndex={0} aria-label={`${event.label} ${event.date_label}`}
            aria-pressed={selected===event.event_id} onClick={()=>choose(event.event_id)}
            onKeyDown={key=>{if(key.key==='Enter'||key.key===' '){key.preventDefault();choose(event.event_id)}}}>
            <title>{event.label} · {event.date_label}{event.detail?' · '+event.detail:''}</title>
            <text x="240" y={y+4} textAnchor="end">{event.label.slice(0,18)}{event.label.length>18?'…':''}</text>
            <line x1={start} x2={end} y1={y} y2={y} stroke="var(--accent)" strokeWidth={selected===event.event_id?8:5}/>
            <circle cx={start} cy={y} r="4" fill="var(--accent)"/>
            <text x={start>570?700:start} y={y+23} textAnchor={start>570?'end':'start'}>{event.date_label}{event.date_kind==='preprint_version'?' · '+t('预印本版本'):''}</text>
          </g>
        })}
      </svg>
      <p>{panel*8+1}—{Math.min((panel+1)*8,events.length)}／{events.length} · {t('各分面使用同一时间范围；横线表示日期精度范围，不连接事件。')}</p>
    </div>
  })}</>
}

function EventTable({events}:{events:PublicationEvent[]}) {
  return <table><thead><tr><th>{t('成果')}</th><th>{t('日期与口径')}</th><th>{t('机制')}</th><th>{t('来源')}</th></tr></thead>
    <tbody>{events.map(event=><tr key={event.event_id}><td>{event.label}</td><td>{event.date_label}<br/>
      {t(event.date_kind==='preprint_version'?'预印本版本日期':'发表日期')}</td><td>{event.detail||t('未取得机制说明')}</td>
      <td>{event.citation_ids.map(id=>`[${id.replace('citation:','')}]`).join(' ')}
        <details><summary>{t('日期依据')}</summary>{event.date_binding.date_proofs.map((proof,index)=><p key={index}>{proof.quote}<br/><SafeSource url={proof.source_url}/></p>)}</details>
      </td></tr>)}</tbody></table>
}

export function Chart({ chart, kind,skillId,expanded=false,renderTable }: { chart: DeliveryChart; kind: string;skillId?:string;expanded?:boolean;renderTable?:(chart:DeliveryChart)=>ReactNode }) {
  useLocale()

  const [selected, setSelected] = useState('')
  const [enlarged,setEnlarged]=useState(false)
  const points = chart.points || [], nodes = chart.nodes || [], edges = chart.edges || []
  const width = 760, plotLeft = 190, plotRight = 725
  const max = Math.max(1, ...points.map(point => point.value || 0))
  const positions = new Map(nodes.map((node, index) => [node.id, {
    x: 380 + 255 * Math.cos(index * Math.PI * 2 / Math.max(1, nodes.length)),
    y: 225 + 160 * Math.sin(index * Math.PI * 2 / Math.max(1, nodes.length)),
  }]))
  const choose = (value: string) => setSelected(current => current === value ? '' : value)
  const selectedPoint = points.find(point => point.label === selected)
  const asset=chart.rendered_assets?.find(item=>item.presentation===kind&&(!skillId||item.drawing_skill_id===skillId)) || chart.rendered_assets?.[0]
  function downloadData() {
    const rows:unknown[][]=chart.events?.length
      ? [[t('成果'),t('日期下界'),t('日期上界'),t('日期精度'),t('日期类型'),t('机制'),t('来源')],
          ...chart.events.map(event=>[event.label,event.lower,event.upper,event.precision,event.date_kind,event.detail,event.citation_ids.join(' ')])]
      : chart.kind==='flow' ? [[t('类型'),t('起点'),t('关系'),t('终点'),t('说明'),t('来源')],
          ...nodes.map(node=>[t('组件'),node.label,'','','',(node.citation_ids||[]).join(' ')]),
          ...edges.map(edge=>[t('连线'),nodes.find(node=>node.id===edge.source)?.label,edge.relation,
            nodes.find(node=>node.id===edge.target)?.label,edge.label,(edge.citation_ids||[]).join(' ')])]
      : chart.rows
      ? [[...(chart.columns||[]),t("来源")],...chart.rows.map(row=>[...row.values,row.citation_ids.join(' ')])]
      : points.length ? [[t("条目"),chart.unit_label],...points.map(point=>[point.label,point.value])]
      : [[t("起点"),t("终点"),t("关系"),t("来源")],...edges.map(edge=>[nodes.find(node=>node.id===edge.source)?.label||edge.source,nodes.find(node=>node.id===edge.target)?.label||edge.target,edge.label,(edge.proofs||[]).map(proof=>proof.source_url).join(' ')])]
    const cell=(value:unknown)=>{let text=value===null||value===undefined?'':String(value);if(typeof value==='string'&&/^[=+@\-\t\r]/.test(text))text="'"+text;return '"'+text.replace(/"/g,'""')+'"'}
    const url=URL.createObjectURL(new Blob(['\ufeff'+rows.map(row=>row.map(cell).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}))
    const anchor=document.createElement('a');anchor.href=url;anchor.download=chart.chart_id+'.csv';anchor.click();window.setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
  return <figure className="report-chart">
    <figcaption>{chart.title}{chart.unit_label&&<> · {chart.unit_label}</>}</figcaption>
    {!expanded&&<div data-app-only className="chart-actions"><button type="button" onClick={()=>setEnlarged(true)}><Icon name="fit" size={16}/>{t("放大")}</button><button type="button" onClick={downloadData}><Icon name="download" size={16}/>{t("数据 CSV")}</button></div>}
    {chart.note&&<details className="chart-method"><summary>{t("统计口径")}</summary><p>{chart.note}</p></details>}
    {!expanded&&<Modal open={enlarged} onClose={()=>setEnlarged(false)} title={chart.title} wide><Chart chart={chart} kind={kind} skillId={skillId} expanded renderTable={renderTable}/></Modal>}
    {asset && (() => {
      const svgUrl = safeDataUrl(asset.svg, ['image/svg+xml'])
      const pngUrl = safeDataUrl(asset.png, ['image/png'])
      const pdfUrl = safeDataUrl(asset.pdf, ['application/pdf'])
      return <>
        {svgUrl && <img src={svgUrl} alt={chart.title} style={{width:'100%',height:'auto'}} />}
      {!!asset.notes?.length&&<details data-app-only><summary>{t("绘图记录")}</summary>{asset.notes.map((note,index)=><p key={index}>{note}</p>)}</details>}
        <div data-app-only className={svgUrl || pngUrl || pdfUrl ? 'flex gap-3 text-sm' : 'hidden'}>
          {svgUrl && <a href={svgUrl} download={`${chart.chart_id}-${kind}.svg`}>{t("下载SVG")}</a>}
          {pngUrl && <a href={pngUrl} download={`${chart.chart_id}-${kind}.png`}>{t("下载PNG")}</a>}
          {pdfUrl && <a href={pdfUrl} download={`${chart.chart_id}-${kind}.pdf`}>{t("下载图表PDF")}</a>}
      </div>
      </>
    })()}
    {chart.rows && (renderTable?renderTable(chart):<div className="chart-frame"><table>
      <thead><tr>{chart.columns?.map(column=><th key={column}>{column}</th>)}<th>{t("来源")}</th></tr></thead>
      <tbody>{chart.rows.map((row,index)=><tr key={index}>{row.values.map((value,column)=><td key={column}>{value}</td>)}
        <td>{row.citation_ids.map(id=>`[${id.replace('citation:','')}]`).join(' ')}</td></tr>)}</tbody>
    </table></div>)}
    {chart.truncated && <p>{t("图中展示前")}{points.length || edges.length}{t("项，共")}{chart.total_points || chart.total_edges}{t("项。")}</p>}
    {!asset && kind !== 'table' && !chart.rows && <div className="chart-frame">
      {kind==='flow'?<MechanismDiagram chart={chart}/>:kind==='timeline'&&chart.events?.length ? <EventTimeline events={chart.events} selected={selected} choose={choose}/>
      : kind === 'network' ? <svg viewBox="0 0 760 450" role="img" aria-label={chart.title}>
        {edges.map((edge, index) => {
          const from = positions.get(edge.source), to = positions.get(edge.target)
          return from && to ? <line data-chart-edge key={index} x1={from.x} y1={from.y} x2={to.x} y2={to.y}
            stroke={selected && ![edge.source, edge.target].includes(selected) ? '#a0a0a0' : 'var(--accent)'} strokeWidth="1.5" opacity=".7"><title>{edge.label} · {edge.status}</title></line> : null
        })}
        {nodes.map(node => {
          const position = positions.get(node.id)!
          return <g key={node.id} role="button" tabIndex={0} aria-label={node.label} aria-pressed={selected === node.id}
            onClick={() => choose(node.id)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); choose(node.id) } }}>
            <circle data-chart-radius="6" cx={position.x} cy={position.y} r={selected === node.id ? 9 : 6} fill="var(--accent)" />
            <text x={position.x + 10} y={position.y + 4}>{node.label.slice(0, 18)}{node.label.length > 18 ? '…' : ''}</text><title>{node.label}</title>
          </g>
        })}
      </svg> : kind === 'line' || kind === 'timeline' ? <svg viewBox="0 0 760 350" role="img" aria-label={chart.title}>
        <line x1="60" x2="730" y1="280" y2="280" stroke="var(--line-strong,#999)" />
        {[0, .5, 1].map(ratio => <g key={ratio}><line x1="60" x2="730" y1={280-ratio*220} y2={280-ratio*220} stroke="var(--line,#bbb)" strokeDasharray="3 4" /><text x="5" y={284-ratio*220}>{(max*ratio).toLocaleString()}</text></g>)}
        {points.map((point, index) => {
          const x = 60 + index * 670 / Math.max(1, points.length-1), y = 280 - (point.value || 0) / max * 220
          const previous = points[index-1], previousX = 60 + (index-1)*670/Math.max(1,points.length-1)
          return <g key={`${point.label}-${index}`}>
            {point.value !== null && previous && previous.value !== null && <line x1={previousX} y1={280-previous.value/max*220} x2={x} y2={y} stroke="var(--accent)" strokeWidth="2" />}
            {point.value !== null ? <circle data-chart-radius="4" cx={x} cy={y} r={selected === point.label ? 6 : 4} fill="var(--accent)" role="button" tabIndex={0} aria-label={`${point.label}: ${point.value}`}
              onClick={() => choose(point.label)} onKeyDown={event => { if (event.key === 'Enter') choose(point.label) }}><title>{point.label}: {point.value}</title></circle>
              : <text x={x} y="266" textAnchor="middle">?</text>}
            {(index % Math.max(1, Math.ceil(points.length/10)) === 0 || index === points.length-1) && <text x={x} y="310" textAnchor="middle">{point.label}</text>}
          </g>
        })}
      </svg> : <svg viewBox={`0 0 ${width} ${Math.max(90,Math.min(points.length,30)*30+35)}`} role="img" aria-label={chart.title}>
        <line x1={plotLeft} x2={plotLeft} y1="5" y2={Math.min(points.length,30)*30+10} stroke="var(--line-strong,#999)" />
        {points.slice(0,30).map((point, index) => <g key={`${point.label}-${index}`} role="button" tabIndex={0}
          aria-label={`${point.label}: ${point.value === null ? t("未覆盖") : point.value}`} onClick={() => choose(point.label)}
          onKeyDown={event => { if (event.key === 'Enter') choose(point.label) }}>
          <text x={plotLeft-8} y={index*30+23} textAnchor="end">{point.label.slice(0,23)}{point.label.length>23?'…':''}</text>
          <rect data-chart-bar x={plotLeft} y={index*30+8} width={(point.value || 0)/max*(plotRight-plotLeft-50)} height="20" rx="4" fill="var(--accent)" opacity={selected && selected !== point.label ? 0.45 : 0.92} stroke={selected===point.label?'var(--ink)':undefined} />
          <text x={plotLeft+(point.value||0)/max*(plotRight-plotLeft-50)+6} y={index*30+23}>{point.value === null ? t("未覆盖") : point.value}</text>
          <title>{point.label}: {point.value === null ? t("未覆盖") : point.value}</title>
        </g>)}
      </svg>}
    </div>}
    {points.length > 30 && kind === 'bar' && <p>{t("条形图展示前30项，数据表保留本视图全部条目。")}</p>}
    {selected && <p data-chart-selection role="status">{chart.events?.find(event=>event.event_id===selected)?.label||nodes.find(node => node.id === selected)?.label || selected}
      {selectedPoint && `：${selectedPoint.value === null ? t("未覆盖") : selectedPoint.value}`}</p>}
    {!chart.rows && <details data-chart-table={kind==='table'?'true':undefined} open={kind === 'table'}><summary>{t("查看图表数据")}</summary>
      {chart.kind==='flow'?<MechanismTable chart={chart}/>:chart.events?.length ? <EventTable events={chart.events}/>:renderTable?renderTable(chart):<>{points.length > 0 && <div style={{overflowX:'auto'}}><table><thead><tr><th>{t("条目")}</th><th>{chart.unit_label}</th></tr></thead><tbody>
        {points.map((point,index) => <tr key={index}><td>{point.label}</td><td>{point.value === null ? t("未覆盖") : point.value}</td></tr>)}
      </tbody></table></div>}
      {edges.length > 0 && <table><thead><tr><th>{t("关系观察")}</th><th>{t("参与方")}</th><th>{t("状态与依据")}</th></tr></thead><tbody>{edges.map((edge,index)=><tr key={index}>
        <td>{edge.label}<br />{edge.kind}</td><td>{nodes.find(node=>node.id===edge.source)?.label} → {nodes.find(node=>node.id===edge.target)?.label}</td>
        <td>{edge.proofs?.map((proof, i)=><p key={i}>{proof.quote}<br /><SafeSource url={proof.source_url} /></p>)}</td>
      </tr>)}</tbody></table>}</>}
    </details>}
  </figure>
}

function SafeSource({url}:{url:string}) {
  useLocale()

  try { const link = new URL(url); if (['http:','https:'].includes(link.protocol)) return <a href={link.href} target="_blank" rel="noopener noreferrer">{t("查看来源")}</a> } catch { /* retained label only */ }
  return <span>{url}</span>
}

export function PageVisuals({page,view,chartById,citationEvidence,renderCitation}:{
  page:DeliveryView['pages'][number];view:DeliveryView;chartById:Map<string,DeliveryChart>
  citationEvidence:Map<string,string|undefined>;renderCitation?:(id:string)=>ReactNode
}) {
  useLocale()
  return <>
    {page.timeline_gap&&<p>{t(page.timeline_gap)}</p>}
    {page.source_figure_gap&&<p>{t('论文图块尚未可用')}</p>}
    {!!page.source_figures?.length&&<ChapterSourceFigures references={page.source_figures} pages={view.source_media?.pages||[]}
      citations={citationEvidence} taskId={view.task_id} renderCitation={renderCitation}/>}
    {['ready','rendered'].includes(view.drawing.status)&&page.charts.map(reference=>{
      const chart=chartById.get(reference.chart_id)
      return chart?<Chart key={`${reference.chart_id}-${reference.kind}-${reference.drawing_skill_id||'default'}`}
        chart={chart} kind={reference.kind} skillId={reference.drawing_skill_id}/>:null
    })}
  </>
}

export default function ReportDeliveryView({view,renderMarkdown}:{view:DeliveryView;renderMarkdown:(text:string)=>ReactNode}) {
  useLocale()

  const [current,setCurrent]=useState(0), [all,setAll]=useState(false), [error,setError]=useState('')
  const root=useRef<HTMLDivElement>(null)
  const idPrefix=`delivery-${view.artifact_id.slice(0,12)}`
  const chartById=new Map(view.charts.map(chart=>[chart.chart_id,chart]))
  const citationEvidence=new Map(view.citations?.map(row=>[row.citation_id,row.locator?.evidence_id]))
  async function fullscreen() {
    try { if (document.fullscreenElement) await document.exitFullscreen(); else await root.current?.requestFullscreen(); setError('') }
    catch { setError(t("当前浏览器未允许全屏；可使用全部页面阅读或下载HTML。")) }
  }
  return <div ref={root} className="adrs-delivery" aria-label={t("图文研究报告")}>
    <style>{deliveryStyles}</style>
    <h2>{view.title}</h2>
    <div data-app-only className="flex flex-wrap gap-2"><button type="button" onClick={()=>setAll(value=>!value)}>{all?t("逐页阅读"):t("显示全部页面")}</button><button type="button" onClick={()=>void fullscreen()}>{t("全屏 / 退出")}</button></div>
    {error&&<p role="alert">{uiMessage(error)}</p>}
    <nav aria-label={t("报告目录")}>{view.pages.map((page,index)=><a key={page.page_id} href={`#${idPrefix}-${page.page_id}`} aria-current={current===index?'page':undefined}
      onClick={()=>setCurrent(index)}>{index+1}. {page.title}</a>)}</nav>
    {view.pages.map((page,index)=><article key={page.page_id} id={`${idPrefix}-${page.page_id}`} data-report-page hidden={!all&&current!==index}>
      <p className="text-xs">{index+1} / {view.pages.length}</p><h2>{page.title}</h2>
      {page.question&&<p><strong>{t("本页问题：")}</strong>{page.question}</p>}
      {page.markdown&&<div>{renderMarkdown(page.markdown)}</div>}
      <PageVisuals page={page} view={view} chartById={chartById} citationEvidence={citationEvidence}/>
    </article>)}
    {!all&&view.pages.length>1&&<div data-app-only className="mt-4 flex items-center gap-3"><button type="button" disabled={current===0} onClick={()=>setCurrent(value=>Math.max(0,value-1))}>{t("上一页")}</button>
      <span>{current+1} / {view.pages.length}</span><button type="button" disabled={current>=view.pages.length-1} onClick={()=>setCurrent(value=>Math.min(view.pages.length-1,value+1))}>{t("下一页")}</button></div>}
    {(view.appendix_markdown||!!view.source_media?.pages.length) && <details data-report-appendix><summary>{t("技术附录：方法、实验与资源")}</summary>
      {view.appendix_markdown&&renderMarkdown(view.appendix_markdown)}
      <SourcePageGallery taskId={view.task_id} pages={view.source_media?.pages||[]}/>
    </details>}
    {!!view.citations?.length && <details open data-report-references aria-label={t("参考资料")}><summary>{t("参考资料")}</summary>
      {view.citations.map(citation=><p id={`report-source-${citation.citation_id.replace(/[^a-zA-Z0-9-]/g,'-')}`} key={citation.citation_id}>[{citation.citation_id.replace('citation:','')}] {citation.source_title}<br /><SafeSource url={citation.source_url}/></p>)}
    </details>}
  </div>
}
