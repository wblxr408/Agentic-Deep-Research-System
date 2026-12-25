// @vitest-environment jsdom
import React from 'react'
import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ResearchDashboard from '../src/components/ResearchDashboard'
import ResearchKnowledgeMap from '../src/components/ResearchKnowledgeMap'
import { ResearchProgress } from '../src/components/ResearchProgress'
import { researchPreview } from './research-fixtures'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

function mount(element: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}>{element}</QueryClientProvider>)
}

const base = '/api/v1/research'
const prefs = base + '/preferences/me'
const respond = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status })

test('a broad term can be scoped directly in the preview before research starts', async () => {
  const requests: {query:string;query_options:{additional_constraints:string}}[] = []
  vi.stubGlobal('fetch', async (path: string, options: RequestInit = {}) => {
    if (path === prefs) return respond({version: 0, preferences: {}})
    if (path !== base + '/understanding') return respond({}, 404)
    requests.push(JSON.parse(String(options.body)))
    return respond({...researchPreview, slots: {...researchPreview.slots,
      scale: {status: 'needs_definition', quantities: [], message: '范围待定'}}})
  })
  mount(<ResearchDashboard ownerId="alice" />)
  fireEvent.change(screen.getByRole('textbox', {name: '研究问题'}), {target: {value: '分析大型企业的团队结构'}})
  fireEvent.click(await screen.findByRole('button', {name: '预览计划'}))
  const field = await screen.findByRole('textbox', {name: '规模与补充约束'})
  fireEvent.change(field, {target: {value: '员工至少 500 人，限国内团队'}})
  fireEvent.click(screen.getByRole('button', {name: '更新研究计划'}))
  await waitFor(() => expect(requests).toHaveLength(2))
  expect(requests[1].query).toBe('分析大型企业的团队结构')
  expect(requests[1].query_options.additional_constraints).toBe('员工至少 500 人，限国内团队')
})

test('an exhausted perspective opens its evidence without handing its original question back as a follow-up', async () => {
  const follow = vi.fn()
  vi.stubGlobal('fetch', async () => respond({questions: [
    {perspective_id:'a', label:'结构', question:'哪些团队在协作？', evidence_ids:[]},
    {perspective_id:'b', label:'变化', question:'何时开始？', evidence_ids:[],
      curation:{summary:'待查',evidence_ids:[],followup_questions:['何时组建实验室？']}},
  ], materials: [], followup_policy: {limit:3, offered:1, reason:'open_questions'}}))
  mount(<ResearchKnowledgeMap sessionId="one" planVersion="v2" status="completed" onFollowUp={follow}/>)
  fireEvent.click(screen.getByRole('button', {name:'查看问题与资料'}))
  const questions = await screen.findAllByRole('article')
  for (const question of questions)
    within(question).queryAllByRole('button').forEach(button=>fireEvent.click(button))
  expect(follow.mock.calls).toEqual([['何时组建实验室？']])
})

test('personal format suggestions require a decision and the chosen version applies to a new preview only', async () => {
  const actions: unknown[] = [], previews: {delivery:{formats:string[]};output_length:string}[] = []
  const preferences = {preferred_depth:'long', preferred_report_format:'html', learn_from_exports:true}
  vi.stubGlobal('fetch', async (path: string, options: RequestInit = {}) => {
    if (path === prefs && !options.method)
      return respond({version: 4, preferences, suggestion: {format:'pptx', count:3}})
    if (path === prefs + '/feedback') {
      actions.push(JSON.parse(String(options.body)))
      return respond({version:5, preferences:{...preferences,preferred_report_format:'pptx'},suggestion:null})
    }
    if (path === prefs) {
      actions.push(JSON.parse(String(options.body)))
      return respond({version:6, preferences:{},suggestion:null})
    }
    if (path === base + '/understanding') {
      previews.push(JSON.parse(String(options.body)))
      return respond(researchPreview)
    }
    return respond({},404)
  })
  mount(<ResearchDashboard ownerId="alice"/>)
  fireEvent.click(await screen.findByRole('button', {name:'研究偏好'}))
  const accept = await screen.findByRole('button', {name:'采用建议格式'})
  expect(actions).toEqual([])
  fireEvent.change(screen.getByRole('textbox', {name:'研究问题'}), {target:{value:'全球芯片国产化进度'}})
  fireEvent.click(screen.getByRole('button', {name:'预览计划'}))
  await waitFor(() => expect(previews).toHaveLength(1))
  expect(previews[0].delivery.formats).toEqual(['markdown','html'])
  expect(previews[0].output_length).toEqual('long')
  await waitFor(() => expect((accept as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(accept)
  await waitFor(() => expect(actions).toEqual([{action:'accept',format:'pptx',expected_version:4}]))
  const apply = await screen.findByRole('button', {name:'应用到当前研究'})
  await waitFor(() => expect((apply as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(apply)
  fireEvent.click(screen.getByRole('button', {name:'预览计划'}))
  await waitFor(() => expect(previews).toHaveLength(2))
  expect(previews[1].delivery.formats).toEqual(['markdown','pptx'])
  const reset = await screen.findByRole('button', {name:'清除研究偏好'})
  await waitFor(() => expect((reset as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(reset)
  await waitFor(() => expect(actions[1]).toEqual({expected_version:5}))
})

test('TeX engine errors have a source download recovery, and only opted-in, delivered content counts', async () => {
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} })
  const actions: unknown[] = [], downloads:string[] = []
  vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(function(this:HTMLAnchorElement) {
    downloads.push(this.download)
  })
  vi.stubGlobal('URL',class extends URL { static createObjectURL(){return 'blob:report'} static revokeObjectURL(){} })
  vi.stubGlobal('fetch', async (path: string, options: RequestInit = {}) => {
    if (path === prefs) return respond({version:1, preferences:{learn_from_exports:true}})
    if (path === base + '/one/tool-calls') return respond([])
    if (path === base + '/one') return respond({session_id:'one',query:'材料规模研究',status:'completed',report:'研究正文',citations:[],
      delivery_view:{delivery_complete:true,template:'markdown-v1',pages:[],charts:[]}})
    if (path === base + '/one/report.tex.pdf') return respond({detail:'tex_engine_unavailable'},503)
    if (path === base + '/one/report.tex') return new Response('report',{headers:{'content-type':'application/x-tex'}})
    if (path === base + '/one/report.tex.zip') return new Response('archive',{headers:{'content-type':'application/zip'}})
    if (path === prefs+'/feedback') {
      actions.push(JSON.parse(String(options.body)))
      return respond({version:2,preferences:{learn_from_exports:true}})
    }
    return respond({},404)
  })
  mount(<ResearchDashboard ownerId="alice" externalSessionId="one"/>)
  fireEvent.click(await screen.findByRole('button',{name:'导出'}))
  fireEvent.click(screen.getByRole('button',{name:'下载 TeX 编译 PDF'}))
  await screen.findByRole('button',{name:'改为下载 TeX 源码'})
  expect(downloads).toEqual([])
  expect(actions).toEqual([])
  fireEvent.click(screen.getByRole('button',{name:'改为下载 TeX 源码'}))
  await waitFor(() => expect(downloads).toEqual(['材料规模研究.tex']))
  expect(actions).toEqual([{action:'download',session_id:'one',format:'tex'}])
  fireEvent.click(await screen.findByRole('button',{name:'导出'}))
  fireEvent.click(screen.getByRole('button',{name:'下载 TeX 工程包（含图）'}))
  await waitFor(()=>expect(downloads[1]).toBe('材料规模研究.tex.zip'))
  expect(actions[1]).toEqual({action:'download',session_id:'one',format:'tex'})
})

test('unattributed draft text from a shared browser is never restored into another owner’s research', async () => {
  vi.stubGlobal('fetch', async (path:string) => path === prefs ? respond({version:0,preferences:{}}) : respond({},404))
  const alice = mount(<ResearchDashboard ownerId="alice" />)
  fireEvent.change(screen.getByRole('textbox', {name:'研究问题'}), {target:{value:'个人研究计划，请勿共享'}})
  alice.unmount()
  mount(<ResearchDashboard ownerId="bob" />)
  const input = screen.getByRole('textbox',{name:'研究问题'}) as HTMLTextAreaElement
  expect(input.value).toBe('')
})

test('interactive HTML is an export choice only after the owner enables learning', async () => {
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} })
  vi.stubGlobal('URL',class extends URL { static createObjectURL(){return 'blob:report'} static revokeObjectURL(){} })
  const clicks = vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(()=>{})
  const feedback: unknown[] = []
  for (const enabled of [false,true]) {
    vi.stubGlobal('fetch', async (path:string, options:RequestInit={})=>{
      if (path === prefs) return respond({version:1, preferences:{learn_from_exports:enabled}})
      if (path === base + '/two') return respond({session_id:'two',query:'城市轨道交通',status:'completed',report:'原始报告',citations:[],
        delivery_view:{delivery_complete:true,template:'markdown-v1',pages:[],charts:[]}})
      if (path === base + '/two/tool-calls') return respond([])
      if (path === prefs+'/feedback') {
        feedback.push(JSON.parse(String(options.body)))
        return respond({version:2,preferences:{learn_from_exports:true}})
      }
      return respond({},404)
    })
    const app = mount(<ResearchDashboard ownerId="auditor" externalSessionId="two"/>)
    fireEvent.click(await screen.findByRole('button',{name:'导出'}))
    fireEvent.click(screen.getByRole('button',{name:'下载交互版 HTML'}))
    expect(clicks).toHaveBeenCalledTimes(enabled ? 2 : 1)
    expect(feedback).toEqual(enabled ? [{action:'download',session_id:'two',format:'html'}] : [])
    app.unmount()
  }
})

test('long report progress distinguishes completed batches from selected sources', () => {
  const progress = {completed_batches:3,total_batches:8,selected_sources:28,total_sources:43,reused_batches:2}
  mount(<ResearchProgress phase="报告" active queued={false} billingBlocked={false} longReport={progress}/>)
  const batches = screen.getByRole('progressbar',{name:'报告处理批次'}) as HTMLProgressElement
  const selected = screen.getByRole('meter',{name:'纳入整理的来源'}) as HTMLMeterElement
  expect([batches.value,batches.max,selected.value,selected.max]).toEqual([3,8,28,43])
})

test('applying a preference leaves the manually configured chapters and formats intact', async () => {
  const previews: {delivery:{formats:string[];template:string;pages:{title:string}[]}}[]=[]
  vi.stubGlobal('fetch',async (path:string, options:RequestInit={})=>{
    if(path===prefs) return respond({version:3,preferences:{preferred_report_format:'pptx',preferred_template:'visual-brief-v1'}})
    if(path===base+'/understanding'){
      previews.push(JSON.parse(String(options.body)))
      return respond(researchPreview)
    }
    return respond({},404)
  })
  mount(<ResearchDashboard ownerId="preference-editor"/>)
  fireEvent.change(screen.getByRole('textbox',{name:'研究问题'}),{target:{value:'比较全球产业结构变化'}})
  fireEvent.click(await screen.findByRole('button',{name:'报告样式：图文简报'}))
  const choices=within(screen.getByRole('group',{name:'报告样式'}))
  fireEvent.click(choices.getByRole('button',{name:'自定义 自己安排章节与配图'}))
  fireEvent.change(screen.getByRole('textbox',{name:'章节1标题'}),{target:{value:'地区差异'}})
  for(const name of ['Markdown','PPTX','HTML','TeX 源码']){
    const control=screen.getByRole('checkbox',{name}) as HTMLInputElement
    if(control.checked!==(name==='TeX 源码')) fireEvent.click(control)
  }
  fireEvent.click(screen.getByRole('button',{name:'应用选择'}))
  fireEvent.click(screen.getByRole('button',{name:'研究偏好'}))
  fireEvent.click(screen.getByRole('button',{name:'应用到当前研究'}))
  fireEvent.click(screen.getByRole('button',{name:'预览计划'}))
  await waitFor(()=>expect(previews).toHaveLength(1))
  const delivery=previews[0].delivery
  expect([delivery.template,delivery.formats,delivery.pages[0]?.title]).toEqual(['custom',['tex'],'地区差异'])
})

test('a completed task with an unconfirmed delivery cannot initiate a final download', async () => {
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} })
  vi.stubGlobal('fetch',async (url:string)=>{
    if (url===prefs) return respond({version:1,preferences:{}})
    if (url===base+'/old') return respond({session_id:'old',query:'旧研究',status:'completed',report:'草稿',citations:[]})
    return respond([],200)
  })
  mount(<ResearchDashboard ownerId="reader" externalSessionId="old"/>)
  const download=await screen.findByRole('button',{name:'导出'}) as HTMLButtonElement
  expect(download.disabled).toBe(true)
})

test('opening a fresh task from history does not copy the previous question or settings', async () => {
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} })
  const bodies:{query:string;delivery:{formats:string[]}}[]=[]
  vi.stubGlobal('fetch',async (url:string,options:RequestInit={})=>{
    if (url===prefs) return respond({version:2,preferences:{preferred_report_format:'tex_pdf'}})
    if (url===base+'/old') return respond({session_id:'old',query:'旧的研究计划',status:'completed',report:'研究正文',citations:[]})
    if (url===base+'/understanding') {
      bodies.push(JSON.parse(String(options.body)))
      return respond(researchPreview)
    }
    return respond([],200)
  })
  const client=new QueryClient({defaultOptions:{queries:{retry:false}}})
  const workspace=(id:string|null)=><QueryClientProvider client={client}>
    <ResearchDashboard ownerId="reader" externalSessionId={id}/>
  </QueryClientProvider>
  const view=render(workspace('old'))
  await screen.findByRole('button',{name:'导出'})
  view.rerender(workspace(null))
  const input=await screen.findByRole('textbox',{name:'研究问题'}) as HTMLTextAreaElement
  expect(input.value).toBe('')
  fireEvent.change(input,{target:{value:'新的研究问题'}})
  fireEvent.click(await screen.findByRole('button',{name:'预览计划'}))
  await waitFor(()=>expect(bodies).toHaveLength(1))
  expect(bodies[0].delivery.formats).toEqual(['markdown','tex_pdf'])
})

type NewRequest = {
  delivery_explicit_fields?:string[]
  output_length:string
  delivery:{formats:string[]}
  query_preview_id?:string
}

test('a spoken delivery overrides unedited defaults and a manual selection stays pinned through advice and launch', async () => {
  const previews:NewRequest[] = [], advice:NewRequest[] = [], starts:NewRequest[] = []
  vi.stubGlobal('fetch',async (url:string,options:RequestInit={})=>{
    if(url===prefs) return respond({version:1,preferences:{preferred_depth:'short',preferred_report_format:'html'}})
    if(url===base+'/budget/recommendation') {
      advice.push(JSON.parse(String(options.body)))
      return respond({},503)
    }
    if(url===base+'/understanding') {
      const body:NewRequest=JSON.parse(String(options.body))
      previews.push(body)
      const manual=body.delivery_explicit_fields?.includes('formats')
      return respond({...researchPreview, interpretation_id:'snapshot-'+previews.length,
        delivery:{...researchPreview.delivery,output_kind:'report',formats:manual?body.delivery.formats:['pptx']},
        delivery_resolution:{output_length:'long',sources:{output_kind:'query',formats:manual?'manual':'query',output_length:'query'},conflicts:[]}})
    }
    if(url===base) {
      starts.push(JSON.parse(String(options.body)))
      return respond({},409)
    }
    return respond({},404)
  })
  mount(<ResearchDashboard ownerId="reader"/>)
  fireEvent.click(await screen.findByRole('button',{name:'研究偏好'}))
  await screen.findByRole('button',{name:'应用到当前研究'})
  fireEvent.click(screen.getByRole('button',{name:'研究偏好'}))
  fireEvent.change(screen.getByRole('textbox',{name:'研究问题'}),{target:{value:'调研工业冷却方案。长篇报告，给我 PPTX'}})
  fireEvent.click(screen.getByRole('button',{name:'预览计划'}))
  await waitFor(()=>expect(previews).toHaveLength(1))
  expect(previews[0].delivery_explicit_fields).toEqual([])
  expect(previews[0].delivery.formats).toEqual(['markdown','html'])
  fireEvent.click(await screen.findByRole('button',{name:'调整本次交付'}))
  expect((screen.getByRole('checkbox',{name:'PPTX'}) as HTMLInputElement).checked).toBe(true)
  expect((screen.getByRole('combobox',{name:'本次篇幅'}) as HTMLSelectElement).value).toBe('long')
  fireEvent.click(screen.getByRole('checkbox',{name:'PPTX'}))
  fireEvent.click(screen.getByRole('checkbox',{name:'Markdown'}))
  fireEvent.click(screen.getByRole('checkbox',{name:'HTML'}))
  fireEvent.click(screen.getByRole('button',{name:'应用选择'}))
  fireEvent.click(screen.getByRole('button',{name:'预览计划'}))
  await waitFor(()=>expect(previews).toHaveLength(2))
  expect(previews[1].delivery_explicit_fields).toEqual(['formats'])
  expect(previews[1].delivery.formats).toEqual(['markdown','html'])
  await waitFor(()=>expect(advice.at(-1)?.delivery_explicit_fields).toEqual(['formats']))
  fireEvent.click(screen.getByRole('button',{name:'开始研究'}))
  await waitFor(()=>expect(starts).toEqual([{...previews[1],query_preview_id:'snapshot-2'}]))
  expect(previews).toHaveLength(2)
})

test('a stalled preference service cannot prevent an explicit launch', async () => {
  const starts:NewRequest[]=[]
  vi.stubGlobal('fetch',async (url:string,options:RequestInit={})=>{
    if(url===prefs) return new Promise<Response>((_,reject)=>options.signal?.addEventListener('abort',()=>reject(new Error('offline'))))
    if(url===base+'/understanding') return respond(researchPreview)
    if(url===base) {
      starts.push(JSON.parse(String(options.body)))
      return respond({},409)
    }
    return respond({},404)
  })
  mount(<ResearchDashboard ownerId="offline"/>)
  fireEvent.change(screen.getByRole('textbox',{name:'研究问题'}),{target:{value:'调查商业仓储机器人'}})
  fireEvent.click(screen.getByRole('button',{name:'开始研究'}))
  await waitFor(()=>expect(starts[0]?.query_preview_id).toBe('research-preview'))
})

test('a failed server export requires fresh authorization for a Markdown alternative and stops on revocation',async()=>{
  vi.stubGlobal('EventSource',class extends EventTarget { close() {} })
  vi.stubGlobal('URL',class extends URL { static createObjectURL(){return 'blob:export'} static revokeObjectURL(){} })
  const saves:string[]=[], exports:string[]=[]
  vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(function(this:HTMLAnchorElement) { saves.push(this.download) })
  vi.stubGlobal('fetch',async (url:string)=>{
    if(url===prefs) return respond({version:0,preferences:{}})
    if(url===base+'/offline') return respond({session_id:'offline',query:'调研云服务',status:'completed',report:'原稿',citations:[],
      delivery_view:{delivery_complete:true,template:'markdown-v1',report_markdown:'交付整理稿',pages:[],charts:[]}})
    if(url.startsWith(base+'/offline/report.')) {
      exports.push(url)
      if(url.endsWith('.md')) return respond({},403)
      return respond({},503)
    }
    return respond([],200)
  })
  mount(<ResearchDashboard ownerId="reader" externalSessionId="offline"/>)
  fireEvent.click(await screen.findByRole('button',{name:'导出'}))
  fireEvent.click(screen.getByRole('button',{name:'下载 PPTX 演示文稿'}))
  const warning=await screen.findByRole('alert')
  fireEvent.click(within(warning).getByRole('button',{name:'改为下载 Markdown'}))
  await waitFor(()=>expect(exports).toEqual([base+'/offline/report.pptx',base+'/offline/report.md']))
  const terminal=await screen.findByRole('alert')
  expect(within(terminal).queryByRole('button',{name:'重试导出'})).toBeNull()
  expect(saves).toEqual([])
})
