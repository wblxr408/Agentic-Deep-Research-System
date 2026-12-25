// @vitest-environment jsdom
import {useState,type ReactNode} from 'react'
import {afterEach,expect,test,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react'
import {QueryClient,QueryClientProvider} from '@tanstack/react-query'
import ResearchBudgetPicker,{TaskBudgetEditor} from '../src/components/ResearchBudgetPicker'
import ResearchRunControls,{type RunControlState} from '../src/components/ResearchRunControls'
import {setupFromRequest,setupRequest} from '../src/components/researchSetup'
import './research-fixtures'

afterEach(()=>{cleanup();vi.unstubAllGlobals()})
function mount(content:ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>{content}</QueryClientProvider>)
}
const reply=(value:unknown)=>new Response(JSON.stringify(value))
const limits=(tokens:number,calls:number,minutes:number)=>({
  max_total_tokens:tokens,max_tool_calls:calls,max_wall_clock_seconds:minutes*60,
})
const advice={
  complexity:'complex',headroom_percent:75,basis:{entity_count:1,module_count:4,depth:'deep'},
  estimated:limits(200000,40,70),recommended:limits(350000,70,123),
  defaults:limits(350000,70,123),default_basis:'workload',long_form:limits(380000,81,123),
}
const button=(name:string)=>screen.getByRole<HTMLButtonElement>('button',{name})
const field=(name:string)=>screen.getByRole<HTMLInputElement>('spinbutton',{name})

test('a long study can use the server long-form allowance, override it manually, and restore dynamic defaults',async()=>{
  const choices:unknown[]=[]
  function NewStudy() {
    const [value,setValue]=useState(()=>setupFromRequest({query:'东南大学的推理优化模型的研究'}))
    return <ResearchBudgetPicker value={value} onChange={next=>{
      choices.push(setupRequest(next).budget_limits)
      setValue(next)
    }}/>
  }
  vi.stubGlobal('fetch',async()=>reply(advice))
  mount(<NewStudy/>)
  fireEvent.click(button('调整额度'))
  await screen.findByRole('button',{name:'采用建议'})
  expect(field('任务时限（分钟）').valueAsNumber).toBe(123)
  fireEvent.click(button('全面长文'))
  expect(choices.at(-1)).toEqual(advice.long_form)
  fireEvent.change(field('任务时限（分钟）'),{target:{value:'10'}})
  expect(choices.at(-1)).toEqual(limits(380000,81,10))
  fireEvent.click(button('恢复默认额度'))
  expect(choices.at(-1)).toBeNull()
  expect(field('总 Token').valueAsNumber).toBe(350000)
})

const view={
  session_id:'retained',execution_id:'execution-a',status:'paused',revision:2,
  limits:limits(1900000,80,360),adjustments:[{},{}],
  usage:{tokens:1830000,tool_calls:73,elapsed_seconds:8*3600},
  revision_limits:limits(20000000,256,10080),
  advice:{...advice,recommended:limits(2300000,100,640)},
}

test('a pause older than the new-task limit can retain its usage and obtain more time on the same execution',async()=>{
  const saved=vi.fn(async()=>{})
  const writes:unknown[]=[]
  vi.stubGlobal('fetch',async(path:string,init?:RequestInit)=>{
    if(init?.method==='POST')writes.push([path,JSON.parse(String(init.body))])
    return reply(view)
  })
  mount(<TaskBudgetEditor sessionId={view.session_id} status="paused" onSaved={saved}/>)
  fireEvent.click(button('调整额度'))
  fireEvent.click(await screen.findByRole('button',{name:'采用建议'}))
  const save=button('保存额度')
  expect(save.disabled).toBe(false)
  fireEvent.change(field('任务时限（分钟）'),{target:{value:'480'}})
  expect(save.disabled).toBe(true)
  fireEvent.change(field('任务时限（分钟）'),{target:{value:'640'}})
  fireEvent.click(save)
  await waitFor(()=>expect(saved).toHaveBeenCalledOnce())
  expect(writes).toEqual([['/api/v1/research/retained/budget',{
    limits:view.advice.recommended,execution_id:view.execution_id,expected_revision:2,request_id:expect.any(String),
  }]])
})

test('an eligible failed acquisition can renew then continue the retained search only after refresh',async()=>{
  const resumed=vi.fn(async()=>{})
  const writes:unknown[]=[]
  const failed={...view,status:'failed',budget_recovery_available:true}
  const blocked:RunControlState={...failed,pause_diagnosis:{
    action:'budget',summary:'',phase:'',next_step:'',blockers:[],findings:[],
    automatic_recovery:{attempts:0,limit:0,status:'',eligible:false},
  }}
  function SavedStudy() {
    const [value,setValue]=useState(blocked)
    return <ResearchRunControls value={value} onRefresh={async()=>setValue({...blocked,
      status:'paused',budget_recovery_available:false,interruption_recovery_available:true,
      interruption_recovery_reason:'search_retry',pause_diagnosis:null})}
      onResumed={resumed} onSynthesis={vi.fn()} onRestart={vi.fn()} synthesisBusy={false}/>
  }
  vi.stubGlobal('fetch',async(path:string,init?:RequestInit)=>{
    if(init?.method==='POST')writes.push([path,JSON.parse(String(init.body))])
    return reply(path.endsWith('/resume')?{execution_id:'execution-b'}:failed)
  })
  mount(<SavedStudy/>)
  fireEvent.click(button('调整额度'))
  fireEvent.click(await screen.findByRole('button',{name:'采用建议'}))
  fireEvent.click(button('保存额度'))
  const resume=await screen.findByRole('button',{name:'从检索继续'})
  expect(writes).toHaveLength(1)
  fireEvent.click(resume)
  await waitFor(()=>expect(resumed).toHaveBeenCalledWith('execution-b'))
  expect(writes[1]).toEqual(['/api/v1/research/retained/interruption/resume',{
    execution_id:view.execution_id,request_id:expect.any(String),
  }])
})
