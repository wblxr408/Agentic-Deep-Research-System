// @vitest-environment jsdom
import {useState, type ReactNode} from 'react'
import {afterEach, expect, test, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react'
import {QueryClient, QueryClientProvider} from '@tanstack/react-query'
import ResearchDashboard from '../src/components/ResearchDashboard'
import ResearchBudgetPicker, {TaskBudgetEditor} from '../src/components/ResearchBudgetPicker'
import {setupFromRequest, setupRequest} from '../src/components/researchSetup'
import {setLocale} from '../src/i18n'
import './research-fixtures'

const cap = {max_total_tokens: 350000, max_tool_calls: 80, max_wall_clock_seconds: 3600}
const advice = {
  unlimited: true, complexity: 'complex', headroom_percent: 60, basis: {entity_count: 2, module_count: 4},
  defaults: cap, estimated: cap, recommended: cap,
}
const reply = (data: unknown) => new Response(JSON.stringify(data))
const button = (name: string) => screen.getByRole<HTMLButtonElement>('button', {name})
function mount(element: ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
    {element}
  </QueryClientProvider>)
}

afterEach(() => {
  cleanup()
  setLocale('zh')
  vi.unstubAllGlobals()
  localStorage.clear()
})

test('estimates stay optional and clearing all manual limits returns to an uncapped request', async () => {
  const requests: unknown[] = []
  function Draft() {
    const [setup, setSetup] = useState(() => setupFromRequest({query: '比较城市交通研究进展'}))
    return <>
      <ResearchBudgetPicker value={setup} onChange={setSetup}/>
      <button onClick={() => requests.push(setupRequest(setup).budget_limits)}>Submit</button>
    </>
  }
  vi.stubGlobal('fetch', async () => reply(advice))
  mount(<Draft/>)
  fireEvent.click(button('调整额度'))
  const adopt = await screen.findByRole('button',{name:'采用建议'})
  expect(screen.queryAllByRole('spinbutton')).toHaveLength(0)
  fireEvent.click(button('Submit'))
  fireEvent.click(adopt)
  fireEvent.click(button('Submit'))
  for (const field of screen.getAllByRole('spinbutton')) fireEvent.change(field, {target:{value:''}})
  fireEvent.click(button('Submit'))
  expect(requests).toEqual([null, cap, null])
  expect(button('无上限').getAttribute('aria-pressed')).toBe('true')
})

test('an exhausted archived task can remove its caps while retaining its execution and revision', async () => {
  const saved = vi.fn(async()=>{})
  const posted:unknown[] = []
  const view = {session_id:'task', execution_id:'run', status:'paused', revision:5, unlimited:false,
    limits:cap, adjustments:[], usage:{tokens:25000000,tool_calls:382,elapsed_seconds:800000}, advice}
  vi.stubGlobal('fetch', async (url:string, options:RequestInit={}) => {
    if (options.method==='POST') posted.push([url, JSON.parse(String(options.body))])
    return reply(view)
  })
  mount(<TaskBudgetEditor sessionId="task" status="paused" onSaved={saved}/>)
  fireEvent.click(button('调整额度'))
  await screen.findByRole('button',{name:'保存额度'})
  expect(button('保存额度').disabled).toBe(true)
  fireEvent.click(button('无上限'))
  fireEvent.click(button('保存额度'))
  await waitFor(()=>expect(saved).toHaveBeenCalledOnce())
  expect(posted).toEqual([['/api/v1/research/task/budget', {
    limits:null,expected_revision:5,execution_id:'run',request_id:expect.any(String),
  }]])
})

test('an uncapped saved study does not turn a compatibility ceiling into a finite progress target', async () => {
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} })
  vi.stubGlobal('scrollTo', vi.fn())
  vi.stubGlobal('fetch', async (url:string) => reply(url==='/api/v1/research/task' ? {
    session_id:'task', query:'城市交通研究进展', status:'completed',report:'已完成研究',citations:[],
    budget_state:{unlimited:true,used_total_tokens:32100,max_total_tokens:2147483647,
      used_tool_calls:7,max_tool_calls:2147483647,max_wall_clock_seconds:2147483647},
  } : []))
  mount(<ResearchDashboard ownerId="reader" externalSessionId="task"/>)
  await screen.findByRole('button',{name:'导出'})
  fireEvent.click(screen.getByRole('tab',{name:'研究流程'}))
  expect(screen.queryByRole('progressbar',{name:'任务已计入 Token'})).toBeNull()
})

test('switching an unlimited run back to manual limits requires an explicit choice', async () => {
  setLocale('en')
  const submitted:unknown[]=[]
  const view={session_id:'task',execution_id:'run',status:'paused',revision:1,unlimited:true,
    advice, limits:cap, adjustments:[], usage:{tokens:2300,tool_calls:5,elapsed_seconds:230}}
  vi.stubGlobal('fetch',async (_url:string,options:RequestInit={})=>{
    if(options.method==='POST')submitted.push(JSON.parse(String(options.body)).limits)
    return reply(view)
  })
  mount(<TaskBudgetEditor sessionId="task" status="paused" onSaved={async()=>{}}/>)
  fireEvent.click(button('Adjust budget'))
  await screen.findByRole('button',{name:'Save budget'})
  expect(screen.queryAllByRole('spinbutton')).toHaveLength(0)
  fireEvent.click(button('Manual'))
  fireEvent.change(screen.getByRole('spinbutton',{name:'Total tokens'}),{target:{value:'157000'}})
  fireEvent.click(button('Save budget'))
  await waitFor(()=>expect(submitted).toEqual([{...cap,max_total_tokens:157000}]))
})
