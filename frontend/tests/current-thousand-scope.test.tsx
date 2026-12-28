// @vitest-environment jsdom
import { useState } from 'react'
import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ResearchMissionSandbox from '../src/components/ResearchMissionSandbox'
import ResearchScopeRibbon from '../src/components/ResearchScopeRibbon'
import { setupFromRequest, setupRequest } from '../src/components/researchSetup'
import type { UnderstandingSnapshot } from '../src/components/QueryUnderstandingPanel'
import { researchPreview } from './research-fixtures'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

function newStudy(initial: Record<string, unknown>) {
  let request: Record<string, unknown> = {}
  function Study() {
    const [value, setValue] = useState(() => setupFromRequest(initial))
    return <ResearchScopeRibbon value={value} onChange={next => {
      setValue(next)
      request = setupRequest(next)
    }} />
  }
  render(<Study />)
  return () => request
}

test('choosing a 240-page study sends the target with no forced token ceiling', () => {
  const submission = newStudy({ query: '研究交换机的拥塞控制技术' })
  fireEvent.click(screen.getByRole('button', { name: /全网深潜/ }))
  expect(submission().budget_limits).toBeNull()
  fireEvent.change(screen.getByRole('spinbutton', { name: '目标阅读页数' }), { target: { value: '240' } })
  expect(submission().query_options).toMatchObject({ scope_tier: 'deep_web', target_source_cap: 240 })
  expect(screen.getAllByText(/2400/).length).toBeGreaterThan(0)
  expect(submission().budget_limits).toBeNull()
})

test('restoring and clearing a target cannot leak an old cap into a new study', () => {
  const budget = { max_total_tokens: 400000, max_tool_calls: 180, max_wall_clock_seconds: 1800 }
  const submission = newStudy({
    query: '研究交换机的拥塞控制技术',
    query_options: { scope_tier: 'deep_web', target_source_cap: 170 },
    budget_limits: budget,
  })
  const pages = screen.getByRole<HTMLInputElement>('spinbutton', { name: '目标阅读页数' })
  expect(pages.valueAsNumber).toBe(170)
  fireEvent.change(pages, { target: { value: '' } })
  expect(submission().query_options).not.toHaveProperty('target_source_cap')
  fireEvent.change(pages, { target: { value: '300' } })
  expect(submission().query_options).toMatchObject({ target_source_cap: 300 })
  fireEvent.click(screen.getByRole('button', { name: /小范围/ }))
  expect(submission().query_options).not.toHaveProperty('target_source_cap')
  expect(submission().budget_limits).toEqual(budget)
})

test('the server preview overrides the estimate and shows the per-site limit', () => {
  const value = setupFromRequest({
    query: '研究交换机，最多搜索1500个网页，最多阅读180个网页',
    query_options: { scope_tier: 'deep_web', target_source_cap: 240 },
  })
  const understanding = {
    ...researchPreview, scope_contract: {
      tier: 'deep_web', target_discovered_urls: 1500, target_fetched_pages: 180,
      crawl_waves: 6, max_per_domain: 12,
    },
  } as UnderstandingSnapshot
  render(<ResearchScopeRibbon value={value} onChange={() => {}} understanding={understanding} previewCurrent />)
  expect(screen.queryByText(/2400/)).toBeNull()
  expect(screen.getByText('目标发现 1500 页')).toBeTruthy()
  expect(screen.getByText('目标抓取 180 页')).toBeTruthy()
  expect(screen.getByText('每站最多 12 页')).toBeTruthy()
})

test('deep web preview reports actual targets and separates a manual token ceiling from costs', () => {
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  const client = new QueryClient()
  client.setQueryData(['studio-rail-llm-status'], { provider: 'openai', model: 'gpt-4o' })
  const value = setupFromRequest({
    query: '研究交换机拥塞控制', query_options: { scope_tier: 'deep_web', target_source_cap: 240 },
  })
  const understanding = {
    ...researchPreview, scope_contract: {
      tier: 'deep_web', target_discovered_urls: 2400, target_fetched_pages: 240,
      crawl_waves: 6, max_per_domain: 16, fetch_concurrency: 28,
    },
  } as UnderstandingSnapshot
  const panel = (setup = value) => (
    <QueryClientProvider client={client}>
      <ResearchMissionSandbox value={setup} understanding={understanding} previewCurrent
        busy={false} starting={false} cannotSubmit={false} planRef={{ current: null }}
        onChange={() => {}} onPreview={() => {}} />
    </QueryClientProvider>
  )
  const view = render(panel())
  const brief = screen.getByText(/2400.*240/).textContent
  expect(brief).toContain('最多 6 轮')
  expect(brief).toContain('240 页正文')
  expect(brief).not.toContain('40–100')
  fireEvent.click(screen.getByRole('tab', { name: '星盘' }))
  expect(screen.getByText('正文目标').parentElement?.textContent).toContain('240')
  expect(screen.getByText('总 Token 上限').parentElement?.textContent).toContain('无上限')
  expect(screen.queryByText(/600k/)).toBeNull()
  const manual = { max_total_tokens: 432100, max_tool_calls: 180, max_wall_clock_seconds: 5400 }
  view.rerender(panel({ ...value, budgetLimits: manual }))
  expect(screen.getByText('总 Token 上限').parentElement?.textContent).toContain('432,100')
})

test('the finished dashboard retains all plans when replaying the last individual wave', async () => {
  const { default: Radar, extractLatestCrawlTelemetry, normalizeCrawlStats } =
    await import('../src/components/LiveCrawlRadar')
  const summary = {
    wave: 6, max_waves: 6, fetched_total: 240, discovered_total: 1828,
    queries_dispatched: 113, elapsed_ms: 180703, unique_domains: 89,
    task_totals: { sweeps: 2, queries_dispatched: 271, elapsed_ms: 624141, waves_completed: 12 },
  }
  const wave = { type: 'web_crawl_wave', data: {
    fetched_total: 18, discovered_total: 526, unique_domains: 12, sweep_number: 2,
  } } as Parameters<typeof extractLatestCrawlTelemetry>[0][number]
  const previous = { type: 'state_update', data: { crawl_telemetry: {
    fetched_total: 222, discovered_total: 1482, unique_domains: 83,
    task_totals: { sweeps: 1, queries_dispatched: 158, elapsed_ms: 443438, waves_completed: 6 },
  } } } as Parameters<typeof extractLatestCrawlTelemetry>[0][number]
  const telemetry = extractLatestCrawlTelemetry([previous, wave], summary)
  const stats = normalizeCrawlStats({ telemetry })
  render(<Radar stats={stats} active={false} />)
  expect(screen.getByText(/271 路查询/)).toBeTruthy()
  expect(screen.getByText('624.1s')).toBeTruthy()
  expect(stats).toMatchObject({ fetched: 240, discovered: 1828, uniqueDomains: 89 })
})
