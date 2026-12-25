// @vitest-environment jsdom
import {afterEach, expect, test, vi} from 'vitest'
import {cleanup, render, waitFor} from '@testing-library/react'
import {QueryClient, QueryClientProvider} from '@tanstack/react-query'
import ResearchDashboard from '../src/components/ResearchDashboard'
import './research-fixtures'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

test.each([
  {status: 'running', completed_at: null, elapsed: 100},
  {status: 'completed', completed_at: '2026-12-12T08:03:37.123+08:00', elapsed: 200},
  {status: 'failed', completed_at: null, elapsed: 217},
])('the $status dashboard shows the actual duration of a study started in UTC', async ({status, completed_at, elapsed}) => {
  const now = status === 'running' ? Date.UTC(2026, 11, 12, 0, 3, 37, 123) : Date.UTC(2026, 11, 12, 10)
  vi.spyOn(Date, 'now').mockReturnValue(now)
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} })
  vi.stubGlobal('scrollTo', vi.fn())
  vi.stubGlobal('fetch', async (url:string) => new Response(JSON.stringify(url === '/api/v1/research/task' ? {
    session_id: 'task', query: '东南大学的推理优化研究', status, citations: [],
    created_at: '2026-12-12T00:00:00.123456', completed_at, budget_state: {elapsed_wall_clock_seconds: elapsed},
  } : [])))
  const {container} = render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
    <ResearchDashboard ownerId="reader" externalSessionId="task"/>
  </QueryClientProvider>)
  await waitFor(() => {
    const timer = container.querySelector('.session-header-meta-row .tag.tabular-nums')
    const parts = timer?.textContent?.trim().split(' ') ?? []
    const seconds = parts.reduce((total, part) => 60 * total + Number.parseInt(part, 10), 0)
    expect(seconds).toBe(217)
  })
})
