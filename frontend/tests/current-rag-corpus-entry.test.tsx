// @vitest-environment jsdom
import React, {useState} from 'react'
import {afterEach, beforeEach, expect, test, vi} from 'vitest'
import {cleanup, render, screen, waitFor, within} from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import {QueryClient, QueryClientProvider} from '@tanstack/react-query'
import {SourceFields} from '../src/components/ResearchExtraFields'
import {setupFromRequest, setupRequest} from '../src/components/researchSetup'
import DocumentManager from '../src/components/DocumentManager'
import CorpusSummary from '../src/components/CorpusSummary'

const first='11111111-1111-4111-8111-111111111111'
const second='22222222-2222-4222-8222-222222222222'
const untyped='33333333-3333-4333-8333-333333333333'
const parameters={query:'分析论文中的方法',organization_research:{scope:{organization_types:['university'],disciplines:['computer_science'],start_date:'2020-01-01',end_date:'2026-11-29',entities:[]},corpus:{collection_mode:'rag_corpus',rag_source_ids:[first,second]}}}
afterEach(()=>{cleanup();vi.restoreAllMocks();vi.unstubAllGlobals()})
beforeEach(()=>{
  HTMLDialogElement.prototype.showModal=function(){this.open=true}
  HTMLDialogElement.prototype.close=function(){this.open=false}
})
function mount(child:React.ReactNode){return render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false},mutations:{retry:false}}})}>{child}</QueryClientProvider>)}

test('editing a selected library corpus retains its exact members and makes the selection visible',()=>{
  const setup=setupFromRequest(parameters)
  expect(setup.organizationDraft.corpus?.enabled).toBe(true)
  const request=setupRequest(setup) as any
  expect(request.organization_research.corpus.rag_source_ids).toEqual([first,second])
  expect(request.organization_research.corpus.collection_mode).toBe('rag_corpus')
})

test('switching a saved library corpus to URL sources removes obsolete library members',()=>{
  const setup=setupFromRequest(parameters)
  setup.organizationDraft.corpus={...setup.organizationDraft.corpus!,enabled:true,mode:'seeds_only',seeds:'https://example.org/paper.pdf'}
  const request=setupRequest(setup) as any
  expect(request.organization_research.corpus.rag_source_ids).toBeUndefined()
  expect(request.organization_research.corpus.seed_urls).toEqual(['https://example.org/paper.pdf'])
})

test('editing a scoped library declaration preserves the original access restriction and submits only request fields',()=>{
  const scope={groups:['official'],official_domains:['example.edu']}
  const saved={...parameters,organization_research:{...parameters.organization_research,corpus:{
    ...parameters.organization_research.corpus,source_scope:scope,rag_membership:{members:[]},effective_search_terms:[],rule_version:'previous-snapshot',
  }}}
  const setup=setupFromRequest(saved)
  // These web settings can be edited temporarily before returning to the original library mode.
  setup.organizationDraft.corpus!.domains='new.example'
  setup.organizationDraft.corpus!.group='publishers'
  const request=setupRequest(setup) as any
  expect(request.use_internal_docs).toBe(true)
  expect(request.organization_research.corpus.source_scope).toEqual(scope)
  expect(request.organization_research.corpus.rule_version).toBeUndefined()
  expect(request.organization_research.corpus.rag_membership).toBeUndefined()
})

test('library submission respects the saved plan capacity and rejects passage filtering',()=>{
  const setup=setupFromRequest({...parameters,planning_policy:{max_plan_nodes:2}})
  setup.organizationDraft.corpus!.ragSourceIds=[first,second,untyped]
  expect(()=>setupRequest(setup)).toThrow()
  setup.organizationDraft.corpus!.ragSourceIds=[first,second]
  setup.queryDraft.internalFilter=JSON.stringify({any_of:[{all_of:[{field:'format',op:'eq',value:'.pdf'}]}]})
  expect(()=>setupRequest(setup)).toThrow()
  setup.queryDraft.internalFilter='{"any_of":[]}'
  expect((setupRequest(setup).organization_research as any).corpus.rag_source_ids).toEqual([first,second])
})

test('the report displays frozen source names and distinguishes two source versions from one work',async()=>{
  const user=userEvent.setup()
  const members=[{source_id:first,name:'论文摘要记录',work_id:'doi:one',record_kind:'abstract',parse_version_id:'p1'},
    {source_id:second,name:'论文全文版本',work_id:'doi:one',record_kind:'fulltext',parse_version_id:'p2'}]
  render(<CorpusSummary corpus={{schema_version:'v1',coverage:'declared',request_frozen_at:'2026-11-29',evaluated_at:'2026-11-29',counting_unit:'source',
    declaration:{collection_mode:'rag_corpus',effective_seed_urls:[],effective_search_terms:[],search_terms:[],source_policy:null,
      rag_membership:{members,declared_work_count:1},inclusion:{start_date:'2020-01-01',end_date:'2026-11-29',disciplines:[],topic:'计算',output_types:[]}},
    counts:{source_candidates:0,accepted_publications:0,accepted_research_families:0,excluded_candidates:0,pending_candidates:0,accepted_without_full_text:0,duplicate_seed_urls:0},
    records:[],limits:[]}}/>)
  await user.click(screen.getByText('本次声明与覆盖'))
  expect(screen.getByText('2 份指定资料，1 项作品')).toBeTruthy()
  expect(screen.getByText(/论文摘要记录/)).toBeTruthy()
  expect(screen.getByText(/论文全文版本/)).toBeTruthy()
})

test('library selection crosses catalog pages and excludes untyped material from submitted members',async()=>{
  const user=userEvent.setup(),submitted:any[]=[]
  vi.stubGlobal('fetch',vi.fn(async(url:string)=>{
    if(url.startsWith('/api/v1/documents/sources/catalog'))return Response.json(url.includes('cursor=page-two')?{
      items:[{id:second,name:'第二篇论文',work_id:'doi:two',material_kind:'abstract',parse_version_id:'p2',is_current:true}],next_cursor:null,enumeration_complete:true,
    }:{items:[{id:first,name:'第一篇论文',work_id:'doi:one',material_kind:'fulltext',parse_version_id:'p1',is_current:true},{id:untyped,name:'未标记资料',material_kind:null,parse_version_id:'p3',is_current:true},
      {id:'44444444-4444-4444-8444-444444444444',name:'仅指定分组可用',work_id:'doi:group',material_kind:'abstract',parse_version_id:'p4',reuse_scope:'group',group_name:'组内'},
      {id:'55555555-5555-4555-8555-555555555555',name:'仅供直接阅读',work_id:'doi:private',material_kind:'fulltext',parse_version_id:'p5',index_mode:'direct'}],next_cursor:'page-two',enumeration_complete:false})
    if(url==='/api/v1/channels')return Response.json({items:[]})
    return Response.json({items:[]})
  }))
  function Harness(){const [value,setValue]=useState(()=>{const value=setupFromRequest(parameters);value.organizationDraft.corpus={...value.organizationDraft.corpus!,enabled:true,mode:'search_and_seeds',ragSourceIds:[]};return value});return <><SourceFields value={value} onChange={setValue} skills={[]}/><button onClick={()=>submitted.push(setupRequest(value))}>提交本次样本</button></>}
  mount(<Harness/>)
  await user.click(screen.getByText('指定网站与文档'))
  await user.click(screen.getByRole('button',{name:'从资料库选择'}))
  await user.click(await screen.findByRole('checkbox',{name:/第一篇论文/}))
  expect((screen.getByRole('checkbox',{name:/未标记资料/}) as HTMLInputElement).disabled).toBe(true)
  expect((screen.getByRole('checkbox',{name:/仅指定分组可用/}) as HTMLInputElement).disabled).toBe(true)
  expect((screen.getByRole('checkbox',{name:/仅供直接阅读/}) as HTMLInputElement).disabled).toBe(true)
  await user.click(screen.getByRole('button',{name:'加载更多资料'}))
  await user.click(await screen.findByRole('checkbox',{name:/第二篇论文/}))
  await user.click(screen.getByRole('button',{name:'提交本次样本'}))
  expect(submitted[0].organization_research.corpus).toMatchObject({collection_mode:'rag_corpus',rag_source_ids:[first,second],seed_urls:[],search_terms:[]})
})

test('changing group while choosing web sources drops the previous group members when the library reopens',async()=>{
  const user=userEvent.setup(),submitted:Record<string,unknown>[]=[]
  vi.stubGlobal('fetch',vi.fn(async(url:string)=>{
    if(!url.startsWith('/api/v1/documents/sources/catalog'))return Response.json({items:[]})
    const group=new URL(url,'http://localhost').searchParams.get('group_name')
    return Response.json({items:[{id:group==='B'?second:first,name:group+' 组论文',work_id:'work-'+group,
      material_kind:'fulltext',parse_version_id:'p1',reuse_scope:'group',group_name:group}],next_cursor:null,enumeration_complete:true})
  }))
  function Harness(){
    const [value,setValue]=useState(()=>setupFromRequest({...parameters,rag_group:'A',organization_research:{
      ...parameters.organization_research,corpus:{collection_mode:'rag_corpus',rag_source_ids:[first]}}}))
    return <><SourceFields value={value} onChange={setValue} skills={[]}/>
      <button onClick={()=>submitted.push(setupRequest(value))}>提交本次样本</button></>
  }
  mount(<Harness/>)
  await user.click(screen.getByText('指定网站与文档'))
  expect((await screen.findByRole('checkbox',{name:/A 组论文/}) as HTMLInputElement).checked).toBe(true)
  await user.click(screen.getByRole('button',{name:'这些文档 + 继续查找'}))
  const group=screen.getByLabelText('资料分组')
  await user.clear(group)
  await user.type(group,'B')
  await user.click(screen.getByRole('button',{name:'从资料库选择'}))
  await user.click(await screen.findByRole('checkbox',{name:/B 组论文/}))
  await user.click(screen.getByRole('button',{name:'提交本次样本'}))
  expect(submitted[0]).toMatchObject({rag_group:'B',organization_research:{corpus:{rag_source_ids:[second]}}})
})

test('library group suggestions come from the paginated catalog without enumerating the entire document library',async()=>{
  const requests:string[]=[]
  vi.stubGlobal('fetch',vi.fn(async(url:string)=>{
    requests.push(url)
    return Response.json(url.startsWith('/api/v1/documents/sources/catalog')?{
      items:[{id:first,name:'分组论文',group_name:'团队项目',work_id:'work',material_kind:'fulltext',parse_version_id:'p1'}],
      next_cursor:null,enumeration_complete:true,
    }:{items:[]})
  }))
  const setup=setupFromRequest(parameters)
  mount(<SourceFields value={setup} onChange={()=>{}} skills={[]}/>)
  await userEvent.click(screen.getByText('指定网站与文档'))
  await screen.findByRole('checkbox',{name:/分组论文/})
  const group=screen.getByLabelText('资料分组') as HTMLInputElement
  expect(requests.some(url=>new URL(url,'http://localhost').pathname==='/api/v1/documents/sources')).toBe(false)
  expect(Array.from(group.list!.options,option=>option.value)).toContain('团队项目')
})

test('uploading a declared full text sends its work identity and material kind to the existing upload API',async()=>{
  const user=userEvent.setup(),bodies:FormData[]=[]
  vi.stubGlobal('fetch',vi.fn(async(url:string,init?:RequestInit)=>{
    if(url==='/api/v1/documents/upload'){bodies.push(init?.body as FormData);return Response.json({source_id:first})}
    return Response.json({items:[]})
  }))
  mount(<DocumentManager/>)
  await user.click(screen.getByRole('button',{name:'添加资料'}))
  const dialog=within(screen.getByRole('dialog'))
  await user.upload(dialog.getByLabelText('上传资料文件'),new File(['Research paper content'],'paper.txt',{type:'text/plain'}))
  await user.click(dialog.getByRole('checkbox',{name:'作为研究样本'}))
  await user.type(dialog.getByRole('textbox',{name:'作品标识'}),'doi:10.1234/example')
  await user.selectOptions(dialog.getByRole('combobox',{name:'材料类型'}),'fulltext')
  await user.selectOptions(dialog.getByRole('combobox',{name:'资料使用范围'}),'task')
  await user.click(dialog.getByRole('button',{name:'上传资料'}))
  await waitFor(()=>expect(dialog.getByRole('alert')).toBeTruthy())
  expect(bodies).toHaveLength(0)
  await user.selectOptions(dialog.getByRole('combobox',{name:'资料使用范围'}),'owner')
  await user.click(dialog.getByRole('button',{name:'上传资料'}))
  await waitFor(()=>expect(bodies).toHaveLength(1))
  expect(JSON.parse(String(bodies[0].get('research_record_json')))).toMatchObject({work_id:'doi:10.1234/example',kind:'fulltext'})
})
