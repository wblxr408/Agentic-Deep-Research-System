// @vitest-environment jsdom
import React from 'react'
import {afterEach,expect,test,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,within} from '@testing-library/react'
import ReportPreview from '../src/components/ReportPreview'
import ReportDownloads from '../src/components/ReportDownloads'
import type {DeliveryView} from '../src/components/ReportDeliveryView'

afterEach(()=>{cleanup();vi.restoreAllMocks();vi.unstubAllGlobals()})
const source={citation_id:'citation:1',source_title:'Paper',source_url:'https://example.org/paper'}
const event={event_id:'work',label:'Early experiment',lower:'2024-01-01',upper:'2024-12-31',precision:'year',
  date_label:'2024（年精度）',date_kind:'publication',date_basis:'publisher',detail:'Experimental result.',
  citation_ids:[source.citation_id],date_binding:{date_proofs:[{source_url:source.source_url,quote:'2024'}]}}
const chart={chart_id:'figure-selected',title:'Experiment history',kind:'timeline',unit_label:'Events',
  events:[event],note:'Source dates',citation_ids:[source.citation_id]}
const page={page_id:'page-2',title:'History',question:'',module:'evolution',markdown:'Body [1].',
  content_match:'original_section',citation_ids:[source.citation_id],charts:[{chart_id:chart.chart_id,kind:'timeline'}],
  gaps:[],chart_heading_line:5}
const report='## Intro\n\nOpening.\n\n## History\n\nBody [1].\n\n## Closing\n\nConclusion.\n\n## 技术附录\n\nAppendix text.'
const view={schema_version:'v1',artifact_id:'current',task_id:'t',title:'Report',template:'markdown-v1',theme:'plain',
  report_markdown:report,appendix_markdown:'## 技术附录\n\nAppendix text.',configuration_origin:'frozen_task',pages:[page],
  charts:[{...chart,chart_id:'unselected',title:'Unrequested chart'},chart],citations:[source],
  drawing:{status:'ready',requested_mode:'builtin',requested_skill_ids:[]},formats:[],gaps:[],module_results:{}} satisfies DeliveryView

test('continuous report, downloaded HTML and main print use only the chapter’s selected timeline',async()=>{
  vi.stubGlobal('IntersectionObserver',class {observe(){} disconnect(){}})
  const {container}=render(<ReportPreview report={report} citations={[source]} deliveryView={view}/>)
  const article=screen.getByRole('article')
  const timeline=within(article).getByRole('img',{name:'发表事件时间轴 1'})
  expect(within(article).getByRole('heading',{name:'History'}).compareDocumentPosition(timeline)
    & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(timeline.compareDocumentPosition(within(article).getByRole('heading',{name:'Closing'}))
    & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  render(<ReportDownloads result={{session_id:'t',query:'History',status:'completed',report,
    citations:[source],created_at:'',completed_at:null,delivery_view:view}} reportElement={container as HTMLDivElement}/>)
  let archive:Blob|undefined
  vi.stubGlobal('URL',class extends URL {
    static createObjectURL(blob:Blob){archive=blob;return 'blob:report'}
    static revokeObjectURL(){}
  })
  vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(()=>{})
  function choose(name:string){
    fireEvent.click(screen.getByRole('button',{name:'导出'}));fireEvent.click(screen.getByRole('button',{name}))
  }
  choose('下载 HTML')
  const reader=new FileReader()
  const html=await new Promise<string>((resolve,reject)=>{
    reader.onload=()=>resolve(String(reader.result));reader.onerror=reject;reader.readAsText(archive!)
  })
  choose('打印主文')
  const frame=document.querySelector('iframe')!
  const printed=new DOMParser().parseFromString(frame.srcdoc,'text/html')
  const offline=new DOMParser().parseFromString(html,'text/html')
  for(const doc of [printed,offline]){
    const figures=doc.querySelectorAll('.reader-prose figure.report-chart')
    expect(figures).toHaveLength(1)
    expect(figures[0].textContent).toContain('Early experiment')
    expect(figures[0].textContent).toContain('2024（年精度）')
    expect(figures[0].textContent).toContain('[1]')
    expect(doc.querySelector('main')?.textContent).not.toContain('Unrequested chart')
  }
  expect(printed.querySelector('main')?.textContent).not.toContain('Appendix text.')
  expect(offline.querySelector('main')?.textContent).toContain('Appendix text.')
  frame.remove()
})

test('an explicitly requested empty timeline displays its reason on the report page',()=>{
  const reason='正文没有引用可用于时间轴的成果。'
  const draft={...view,template:'custom',delivery_complete:false,charts:[],
    pages:[{...page,charts:[],gaps:[reason],timeline_gap:reason}]}
  render(<ReportPreview report={report} citations={[source]} deliveryView={draft}/>)
  expect(within(document.querySelector<HTMLElement>('[data-report-page]')!).getByText(reason)).toBeTruthy()
})
