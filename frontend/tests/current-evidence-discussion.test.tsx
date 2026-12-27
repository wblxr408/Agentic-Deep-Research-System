// @vitest-environment jsdom
import {afterEach, expect, test, vi} from 'vitest'
import {cleanup, render, screen, waitFor, within} from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import {QueryClient, QueryClientProvider} from '@tanstack/react-query'
import ResearchDashboard from '../src/components/ResearchDashboard'
import './research-fixtures'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  localStorage.clear()
})

async function openDiscussion(actions: string[], reject = false) {
  const path = '/api/v1/research/study'
  const submissions: Array<{path: string, body: unknown}> = []
  let resumed = false
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} })
  vi.stubGlobal('scrollTo', vi.fn())
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    if (url.startsWith(path) && init?.method === 'POST') {
      submissions.push({path: url.slice(path.length), body: JSON.parse(String(init.body))})
      if (reject) return Response.json({detail:'resume_execution_changed_reload'}, {status:409})
      resumed = true
      return Response.json({execution_id:'next'})
    }
    if (url === path) return Response.json({
      session_id:'study', execution_id:resumed ? 'next' : 'original', query:'比较两种交换机', citations:[],
      status:resumed ? 'running' : 'paused', runtime_status:resumed ? 'running' : 'report_paused',
      report_recovery_available: !resumed,
      pause_diagnosis: resumed ? null : {
        summary:'结论尚缺依据', phase:'报告生成', reason:'final_report_needs_revision', action:'discuss',
        findings:[], next_step:'', blockers:[], automatic_recovery:{attempts:0},
        discussion:{id:'issue1',question:'你希望如何处理混部结论？',actions,
          items:[{claim_id:'claim:9', text:'所有交换机均支持混部', reason:'仅在一种环境中测试',
            passages:[{citation_id:12,quote:'A single testbed was used.'}]}]},
      },
    })
    return Response.json([])
  })
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
    <ResearchDashboard ownerId="reader" externalSessionId="study"/>
  </QueryClientProvider>)
  const controls = within(await screen.findByRole('region', {name:'研究执行控制'}))
  expect(controls.queryByRole('heading', {name:'你希望如何处理混部结论？'})).not.toBeNull()
  expect(controls.queryByRole('button', {name:'继续生成报告'})).toBeNull()
  expect(screen.queryByText('研究已暂停，保留了已抓取的来源与断点')).toBeNull()
  return {controls, submissions, user: userEvent.setup()}
}

test('the evidence and question remain available across tabs and a scope reply resumes the study', async () => {
  const {controls, submissions, user} = await openDiscussion(['narrow','search','sources'])
  await user.click(screen.getByRole('tab',{name:'研究记录'}))
  expect(controls.getByText('所有交换机均支持混部')).toBeTruthy()
  expect(controls.getByText('仅在一种环境中测试')).toBeTruthy()
  expect(controls.getByText('A single testbed was used.')).toBeTruthy()
  expect(controls.getByText('[12]')).toBeTruthy()
  const submit = controls.getByRole('button',{name:'答复并继续'})
  expect((submit as HTMLButtonElement).disabled).toBe(true)
  await user.type(controls.getByRole('textbox'), '  仅描述已测试的交换机  ')
  await user.click(submit)
  await waitFor(() => expect(screen.queryByRole('heading',{name:'你希望如何处理混部结论？'})).toBeNull())
  expect(submissions).toEqual([{path:'/report/resume',body:{execution_id:'original', discussion_id:'issue1',
    reply:'仅描述已测试的交换机'}}])
  await user.click(screen.getByRole('tab',{name:'研究流程'}))
  expect(screen.getByRole('button',{name:'暂停'})).toBeTruthy()
})

test('supplementary search uses the owner query only and keeps it on a stale execution', async () => {
  const {controls, submissions, user} = await openDiscussion(['narrow','search'], true)
  expect(controls.queryByRole('radio',{name:'补充来源'})).toBeNull()
  await user.type(controls.getByRole('textbox'), '缩小范围的个人意见')
  await user.click(controls.getByRole('radio',{name:'继续检索'}))
  const input = controls.getByRole('textbox') as HTMLTextAreaElement
  expect(input.value).toBe('')
  await user.type(input, '共享缓冲测量')
  await user.click(controls.getByRole('button',{name:'答复并继续'}))
  expect((await controls.findByRole('alert')).textContent).toContain('刷新')
  expect(input.value).toBe('共享缓冲测量')
  expect(submissions).toEqual([{path:'/resume',body:{request_id:expect.any(String),
    execution_id:'original',discussion_id:'issue1',search_query:'共享缓冲测量'}}])
})

test('source replies accept only distinct credential-free HTTPS URLs', async () => {
  const {controls, submissions, user} = await openDiscussion(['sources'])
  const input = controls.getByRole('textbox')
  const submit = controls.getByRole('button',{name:'答复并继续'}) as HTMLButtonElement
  for (const value of ['http://example.org', 'https://user:pass@example.org', '  ']) {
    await user.type(input,value)
    expect(submit.disabled).toBe(true)
    await user.clear(input)
  }
  await user.type(input,'https://example.org/paper{enter}https://example.org/paper')
  await user.click(submit)
  await waitFor(() => expect(screen.getByRole('button',{name:'暂停'})).toBeTruthy())
  expect(submissions).toEqual([{path:'/resume',body:{request_id:expect.any(String),
    execution_id:'original',discussion_id:'issue1',add_source_urls:['https://example.org/paper']}}])
})
