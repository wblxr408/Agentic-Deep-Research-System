// @vitest-environment jsdom
import React from 'react'
import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ResearchDashboard from '../src/components/ResearchDashboard'
import './research-fixtures'

vi.mock('../src/hooks/useSSE', () => ({ useSSE: () => ({ events: [], status: 'idle', error: null, clearEvents: vi.fn() }) }))
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

const session = '20000000-0000-0000-0000-000000000001'
const base = { session_id: session, status: 'running', query: 'Compare published LLM serving systems', agent_trace: [],
  report: null, citations: [], budget_state: { max_wall_clock_seconds: 1200, max_tool_calls: 96 } }

function mount(result: Record<string, unknown>, tools: unknown[] = [], sources: Record<string, unknown> = {},
               unavailable: () => boolean = () => false) {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  window.history.replaceState(null, '', `/?session=${session}`)
  const requests = vi.fn(async (url: string, _init?: RequestInit) => {
    if (url === `/api/v1/research/${session}`) return unavailable() ? Response.json({}, {status:503}) : Response.json(result)
    if (url.endsWith('/tool-calls')) return Response.json(tools)
    if (url.includes('/ingestion')) return Response.json({ view: { sources, summary: {}, events: {}, conflicts: [], recovery_events: {} } })
    if (url.endsWith('/resume')) return Response.json({ execution_id: 'new-execution', status: 'running' })
    return Response.json({}, { status: 404 })
  })
  vi.stubGlobal('fetch', requests)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={queryClient}><ResearchDashboard /></QueryClientProvider>)
  return requests
}

test('a queued run explains dispatch and labels the model, time cap and billing independently', async () => {
  mount({ ...base, dispatch_status: 'queued', planned_model: 'Agnes 2.5 Pro' })
  const progress = within(await screen.findByRole('region', { name: '研究进展' }))
  expect(await progress.findByRole('heading', { name: '等待执行工作进程接单' })).toBeTruthy()
  expect(progress.getByText('计划使用 Agnes 2.5 Pro')).toBeTruthy()
  expect(progress.getByText('任务时限 20 分钟')).toBeTruthy()
  expect(progress.getByText('完成时间待估，供应商余额待验证。')).toBeTruthy()
  expect(progress.queryByText('研究进行中')).toBeNull()
})

test('when live progress cannot be refreshed, the last saved snapshot is labelled and remains visible', async () => {
  let offline = false
  mount({ ...base, dispatch_status:'running', planned_model:'Agnes 2.5 Pro' }, [], {}, () => offline)
  await screen.findByText('计划使用 Agnes 2.5 Pro')
  offline = true
  const message = await screen.findByText('暂时无法刷新进度。下方显示上次成功读取的状态。', {}, {timeout:5500})
  expect(within(message).getByRole('button', {name:'刷新记录'})).toBeTruthy()
  expect(screen.getByText('计划使用 Agnes 2.5 Pro')).toBeTruthy()
}, 9000)

test('the user sees degraded search, continued reading, and how calls differ from plan steps', async () => {
  mount({ ...base, dispatch_status: 'running', last_dispatched_model: 'Agnes 2.5 Pro',
    budget_state: { ...base.budget_state, used_tool_calls: 5 }, execution_plan: { nodes: [
      { node_id: 'search', node_type: 'search', query: 'LLM serving papers', status: 'failed' },
      { node_id: 'seed', node_type: 'browser', query: 'https://example.org', status: 'running' },
    ] } }, [{ call_id: 'search-call', agent_type: 'search', tool_name: 'duckduckgo_search', node_id: 'search', status: 'error',
    safety_json: { channel_attempts: [
      { backend: 'duckduckgo', status: 'error', error_category: 'access_denied' },
      { backend: 'bing-rss', status: 'error', error_category: 'irrelevant_results' },
      { backend: 'exa', status: 'error', error_category: 'administrator_required' },
    ] } }])

  const progress = within(await screen.findByRole('region', { name: '研究进展' }))
  expect(await progress.findByRole('heading', { name: '正在读取来源' })).toBeTruthy()
  expect(await progress.findByText('本轮公开检索暂未取得可用结果，正在读取已知来源。')).toBeTruthy()
  expect(progress.getByText('已结算 1 步 · 排队或执行中 1 步 · 失败 1 步')).toBeTruthy()
  expect(progress.getByText('工具请求 5 / 96 次，含换渠道和重试。')).toBeTruthy()
  expect(progress.getByText('最近调用 Agnes 2.5 Pro')).toBeTruthy()
  await userEvent.click(progress.getByText('查看检索渠道反馈'))
  expect(progress.getByText('DuckDuckGo · 来源拒绝访问')).toBeTruthy()
  expect(progress.getByText('Bing RSS · 结果与问题不相关')).toBeTruthy()
  expect(progress.getByText('Exa · 此部署的该渠道仅管理员可用')).toBeTruthy()
  expect(screen.getByText('查看研究工作流').closest('details')?.open).toBe(false)
})

test('the paused task can take a paper URL and a source exclusion in one resume request', async () => {
  const requests = mount({ ...base, status: 'paused', runtime_status: 'user_paused', source_adjustments_available: true,
    execution_id: '20000000-0000-0000-0000-000000000002' }, [], {
    irrelevant: { source_id: '1', source_type: 'web', source_url: 'https://example.org/policy.pdf', title: 'Campus policy', evidence_ids: ['policy'],
      versions: { one: { coverage: 'full_text', first_evidence_id: 'policy' } } },
  })
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: '补充或排除资料' }))
  const dialog = within(screen.getByRole('dialog', { name: '调整本次研究的资料' }))
  await user.type(dialog.getByRole('textbox', { name: '补充公开论文或资料链接' }), 'https://arxiv.org/pdf/2410.12345')
  await user.click(await dialog.findByRole('checkbox', { name: 'Campus policy' }))
  await user.click(dialog.getByRole('button', { name: '应用并继续研究' }))
  const call = requests.mock.calls.find(([url]) => url.endsWith('/resume'))
  expect(call?.[0]).toBe(`/api/v1/research/${session}/resume`)
  expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({ add_source_urls: ['https://arxiv.org/pdf/2410.12345'],
    exclude_evidence_ids: ['policy'], execution_id: '20000000-0000-0000-0000-000000000002' })
})

test('a stopped run exposes saved reading material, preliminary analysis and its gaps in the report', async () => {
  const requests = mount({ ...base, status: 'paused',
    pause_diagnosis: { reason: 'model_provider_billing_blocked', summary: '模型服务要求处理账号账单或余额',
      next_step: '处理该模型余额后继续。', findings: [], blockers: [],
      automatic_recovery: { attempts: 0, limit: 8, status: 'not_applicable', eligible: false } },
    analysis_progress: { completed_steps: 1, phases: [
      { phase: 'question:deep_dive:1', status: 'completed', summary: '已对比固定负载下的首字延迟。' },
    ] } }, [], {
    paper: { source_id: 'paper', source_url: 'https://example.org/paper', title: 'Scheduling paper', versions: { one: { coverage: 'full_text' } } },
    index: { source_id: 'index', source_url: 'https://example.org/search', title: 'Paper lead', versions: { one: { coverage: 'discovery_only' } } },
  })
  await screen.findByRole('region', { name: '研究进展' })
  await userEvent.click(screen.getByRole('button', { name: '图文报告', exact: true }))
  const material = within(screen.getByRole('region', { name: '已保存的资料与分析' }))
  expect(material.getByText('1 份原文 · 1 条仅供发现的线索')).toBeTruthy()
  expect(material.getByRole('link', { name: 'Scheduling paper' }).getAttribute('href')).toBe('https://example.org/paper')
  expect(material.getByText('已对比固定负载下的首字延迟。')).toBeTruthy()
  expect(material.getByText('模型服务要求处理账号账单或余额')).toBeTruthy()
  expect(material.getByText('处理该模型余额后继续。')).toBeTruthy()
  expect(material.getByRole('button', { name: '下载保留资料' })).toBeTruthy()
  expect(requests.mock.calls.some(([url]) => url.includes('include_content=true'))).toBe(false)
})
