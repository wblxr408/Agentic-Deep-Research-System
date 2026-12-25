// @vitest-environment jsdom
import React from 'react'
import {afterEach,expect,test,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,within} from '@testing-library/react'
import ReportDeliveryView,{type DeliveryView} from '../src/components/ReportDeliveryView'
import ReportDownloads from '../src/components/ReportDownloads'
import ReportPreview from '../src/components/ReportPreview'

afterEach(()=>{cleanup();vi.restoreAllMocks();vi.unstubAllGlobals()})
const asset='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
const figures=['1','2'].map(n=>({figure_id:'source-figure-'+n.repeat(32),label:'Figure '+n,
  width:20,height:30,png:'data:image/png;base64,'+(n==='1'?'YQ==':'Yg=='),
  layout:{caption:'Caption '+n,region_bbox:[],caption_bbox:[]}}))
const ref={requirement_id:'mechanism:work-a',output_id:'work-a',asset_id:asset,page:4,
  figure_id:figures[0].figure_id,title:'Paper A',citation_ids:['citation:1'],evidence_id:'a',after_offset:10}
const page={page_id:'page-1',module:'deep_dive',title:'Architecture',question:'',markdown:'Body [1].',
  content_match:'exact_title',citation_ids:['citation:1'],source_figures:[ref],charts:[],gaps:[]}
const view={schema_version:'v1',artifact_id:'test',title:'Report',task_id:'task',template:'custom',theme:'plain',
  configuration_origin:'frozen_task',charts:[],pages:[page],source_media:{status:'rendered',pages:[{
    asset_id:asset,page:4,presentation:'original_pdf_figure_groups',figures,titles:['Paper A'],
    source_url:'https://example.org/a',captions:[],output_ids:['work-a'],evidence_ids:['a']}]},
  citations:[{citation_id:'citation:1',locator:{evidence_id:'a',start:0,end:15},source_title:'Paper A',source_url:'https://example.org/a'}],
  drawing:{status:'ready',requested_mode:'builtin',requested_skill_ids:[]},formats:[],gaps:[],module_results:{}} satisfies DeliveryView

test('the chapter and downloaded offline HTML retain only their assigned original crop',async()=>{
  const {container}=render(<ReportDeliveryView view={view} renderMarkdown={value=><p>{value}</p>}/>)
  const article=screen.getByRole('article')
  expect(within(article).getByText('Caption 1')).toBeTruthy()
  expect(within(article).queryByText('Caption 2')).toBeNull()
  expect(within(article).getByRole('link',{name:'[1]'}).getAttribute('href')).toBe('#report-source-citation-1')
  let exported:Blob|undefined
  vi.stubGlobal('URL',class extends URL {
    static createObjectURL(blob:Blob){exported=blob;return 'blob:report'}
    static revokeObjectURL(){}
  })
  vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(()=>{})
  render(<ReportDownloads result={{session_id:'task',query:'Why?',status:'completed',report:'Body [1].',
    created_at:'',completed_at:null,citations:view.citations,delivery_view:{delivery_complete:true}}}
    reportElement={container as HTMLDivElement}/>)
  fireEvent.click(screen.getByRole('button',{name:'导出'}))
  fireEvent.click(screen.getByRole('button',{name:'下载 HTML'}))
  const reader=new FileReader()
  const content=await new Promise<string>((resolve,reject)=>{
    reader.onload=()=>resolve(String(reader.result));reader.onerror=reject;reader.readAsText(exported!)
  })
  const doc=new DOMParser().parseFromString(content,'text/html')
  expect(Array.from(doc.querySelectorAll('article img'),img=>img.getAttribute('src'))).toEqual([figures[0].png])
  expect(doc.querySelector('[data-report-appendix]')?.textContent).toContain('Caption 2')
})

test('an unavailable assigned crop leaves a visible gap in its chapter',()=>{
  const missing={...view,source_media:{...view.source_media,pages:[{...view.source_media.pages[0],figures:[figures[1]]}]}}
  render(<ReportDeliveryView view={missing} renderMarkdown={value=><p>{value}</p>}/>)
  const article=screen.getByRole('article')
  expect(within(article).getByText('论文图块尚未可用')).toBeTruthy()
  expect(within(article).queryByText('Caption 2')).toBeNull()
})

test('the default continuous reader keeps the crop within its original chapter',()=>{
  vi.stubGlobal('IntersectionObserver',class {observe(){} disconnect(){}})
  const report='## Intro\n\nOpening.\n\n## Architecture\n\nBody [1].\n\n## Conclusion\n\nClosing.'
  const continuous={...view,template:'markdown-v1',report_markdown:report,
    pages:[{...page,source_figure_heading_line:5}]}
  render(<ReportPreview report={report} citations={view.citations} deliveryView={continuous}/>)
  const article=screen.getByRole('article')
  const caption=within(article).getByText('Caption 1')
  expect(within(article).getByRole('heading',{name:'Architecture'}).compareDocumentPosition(caption)
    & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(caption.compareDocumentPosition(within(article).getByRole('heading',{name:'Conclusion'}))
    & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(within(article).queryByText('Caption 2')).toBeNull()
})

test('continuous reader print inputs keep the main crop and the full technical appendix in their own parts',()=>{
  vi.stubGlobal('IntersectionObserver',class {observe(){} disconnect(){}})
  const report='## Architecture\n\nBody [1].\n\n## 技术附录\n\nAppendix explanation.'
  const continuous={...view,template:'markdown-v1',report_markdown:report,appendix_markdown:'## 技术附录\n\nAppendix explanation.',
    pages:[{...page,source_figure_heading_line:1}]}
  const {container}=render(<ReportPreview report={report} citations={view.citations} deliveryView={continuous}/>)
  render(<ReportDownloads result={{session_id:'test',query:'Architecture',status:'completed',report,
    citations:view.citations,created_at:'',completed_at:null,delivery_view:continuous}} reportElement={container as HTMLDivElement}/>)
  function printInput(button:string){
    fireEvent.click(screen.getByRole('button',{name:'导出'}))
    fireEvent.click(screen.getByRole('button',{name:button}))
    const frame=document.querySelector('iframe')!
    const content=new DOMParser().parseFromString(frame.srcdoc,'text/html')
    frame.remove()
    return content
  }
  const main=printInput('打印主文')
  expect(Array.from(main.querySelectorAll('main img'),img=>img.getAttribute('src'))).toEqual([figures[0].png])
  expect(main.body.textContent).not.toContain('Appendix explanation.')
  const appendix=printInput('打印技术附录')
  expect(appendix.body.textContent).toContain('Appendix explanation.')
  expect(Array.from(appendix.querySelectorAll('main img'),img=>img.getAttribute('src'))).toEqual(figures.map(f=>f.png))
})
