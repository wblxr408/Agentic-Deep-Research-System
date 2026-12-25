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

const session = '10000000-0000-0000-0000-000000000001'
const execution = '10000000-0000-0000-0000-000000000002'
const result = {
  session_id: session, execution_id: execution, query: 'Compare published LLM serving systems', status: 'paused',
  runtime_status: 'analysis_paused', analysis_billing_recovery_available: true,
  pause_diagnosis: { reason: 'model_provider_billing_blocked', summary: '模型服务要求处理账号账单或余额', phase: '成果整理',
    action: 'settings', next_step: '请检查模型服务账号的账单或余额，或在模型设置中选择可用的模型。',
    findings: [], blockers: [], automatic_recovery: { attempts: 0, limit: 8, status: 'not_applicable', eligible: false } },
  budget_state: { used_total_tokens: 42061, max_total_tokens: 420000, used_tool_calls: 69, token_usage_estimated: true,
    model_requests: [{ status: 'settled', reported_tokens: 2400, total_tokens: 2400 },
                     { status: 'unknown', reported_tokens: null, total_tokens: 39661 }] },
  report: null, citations: [], agent_trace: [], restart_parameters: { query: 'Compare published LLM serving systems' },
}

function mount() {
  window.history.replaceState(null, '', `/?session=${session}`)
  const requests = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === `/api/v1/research/${session}`) return Response.json(result)
    if (url === `/api/v1/research/${session}/analysis/resume` && init?.method === 'POST')
      return Response.json({ detail: 'analysis_checkpoint_changed' }, { status: 409 })
    return Response.json({}, { status: 404 })
  })
  vi.stubGlobal('fetch', requests)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={queryClient}><ResearchDashboard /></QueryClientProvider>)
  return requests
}

test('a quota pause leads to settings and offers a deliberate resume after resolving the balance', async () => {
  const requests = mount()
  const user = userEvent.setup()
  const controls = within(await screen.findByRole('region', { name: '研究执行控制' }))
  expect(controls.getByRole('link', { name: '设置模型' }).getAttribute('href')).toContain(`session=${session}`)
  expect(controls.queryByRole('button', { name: '继续分析', exact: true })).toBeNull()
  expect(controls.queryByRole('button', { name: '调整后重新开始' })).toBeNull()

  await user.click(controls.getByRole('button', { name: '余额已恢复，继续原任务' }))
  const dialog = within(screen.getByRole('dialog', { name: '确认模型余额已恢复' }))
  expect(requests.mock.calls.some(([url]) => url.endsWith('/analysis/resume'))).toBe(false)
  await user.click(dialog.getByRole('button', { name: '确认并继续分析' }))
  await screen.findByText('任务状态已变化，请刷新后查看。')
  const request = requests.mock.calls.find(([url]) => url.endsWith('/analysis/resume'))
  expect(JSON.parse(String(request?.[1]?.body))).toEqual({ billing_resolved_for_execution_id: execution })
})

test('the allowance view distinguishes reported tokens from the estimated charge against task limits', async () => {
  mount()
  expect(await screen.findByText('供应商回执 2,400 Token')).toBeTruthy()
  expect(screen.getByText('未知用量的保守计入 39,661 Token')).toBeTruthy()
  expect(screen.getByRole('progressbar', { name: '任务已计入 Token' }).getAttribute('value')).toBe('42061')
})
