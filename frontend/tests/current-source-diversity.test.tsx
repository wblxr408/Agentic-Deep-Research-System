// @vitest-environment jsdom
import {useState} from 'react'
import {afterEach, expect, test, vi} from 'vitest'
import {cleanup, fireEvent, render, screen} from '@testing-library/react'
import {QueryClient, QueryClientProvider} from '@tanstack/react-query'
import LiveCrawlRadar, {
  extractLatestCrawlTelemetry, normalizeCrawlStats,
} from '../src/components/LiveCrawlRadar'
import ReportPreview from '../src/components/ReportPreview'
import ResearchBudgetPicker from '../src/components/ResearchBudgetPicker'
import {setupFromRequest} from '../src/components/researchSetup'
import {setLocale} from '../src/i18n'

afterEach(() => {
  cleanup()
  setLocale('zh')
  vi.unstubAllGlobals()
  localStorage.clear()
})

const crawl = {
  discovered_total: 943, fetched_total: 120, unique_domains: 57,
  top_domains: [
    {domain: 'index.org', count: 30, fetched: 0},
    {domain: 'folder.org', count: 28, fetched: 3},
    {domain: 'arxiv.org', count: 25, fetched: 10},
  ],
}
const delivery = {
  cited_sources: 3, cited_domains: 2,
  cited_domain_counts: {'campus.edu': 2, 'arxiv.org': 1},
}
const stats = normalizeCrawlStats({telemetry: extractLatestCrawlTelemetry([], crawl, delivery)})

test('the crawl ranks actually fetched sites, excluding unread hits, and shows cited reach separately', () => {
  const {container} = render(<LiveCrawlRadar active={false} stats={stats}/>)
  const sites = Array.from(container.querySelectorAll('.crawl-domain-chip'), node =>
    [node.querySelector('span')?.textContent, Number(node.querySelector('strong')?.textContent)])
  expect(sites).toEqual([['arxiv.org', 10], ['folder.org', 3]])
  expect(screen.getByText('引用覆盖 2 个注册域')).toBeTruthy()
  expect(screen.getByText('57')).toBeTruthy()
})

test('report names come from the active citations, not a sum of search hits and references', () => {
  vi.stubGlobal('IntersectionObserver', class {observe() {} disconnect() {}})
  const citations = ['lab.campus.edu', 'docs.campus.edu', 'arxiv.org'].map((name,i) => ({
    citation_id: 'citation:' + (i + 1), source_title: 'Paper ' + i, source_url: 'https://' + name + '/paper',
  }))
  const {container} = render(<ReportPreview report={'# 研究\n\n第一项 [1]，第二项 [2]，第三项 [3]。'}
    citations={citations} crawlStats={stats}/>)
  expect(container.querySelector('.pub-meta-domains')?.textContent).toBe('campus.edu · arxiv.org')
  expect(screen.getByText('引用覆盖 2 个注册域')).toBeTruthy()
})

test('budget details show the planned discovery and read targets even without per-stage timings', async () => {
  const cap = {max_total_tokens: 1320000, max_tool_calls: 256, max_wall_clock_seconds: 6120}
  const advice = {
    unlimited: true, complexity: 'complex', headroom_percent: 75, defaults: cap, estimated: cap, recommended: cap,
    basis: {entity_count: 1, module_count: 0, workload: {scope_tier: 'deep_web',
      target_discovered_urls: 960, target_fetched_pages: 120, source_read_capacity: 120}},
  }
  function Draft() {
    const [setup, setSetup] = useState(() => setupFromRequest({query: '调研数据中心网络，阅读 120 个网页'}))
    return <ResearchBudgetPicker value={setup} onChange={setSetup}/>
  }
  vi.stubGlobal('fetch', async () => new Response(JSON.stringify(advice)))
  const {container} = render(<QueryClientProvider client={new QueryClient()}><Draft/></QueryClientProvider>)
  fireEvent.click(screen.getByRole('button', {name: '调整额度'}))
  fireEvent.click(await screen.findByText('估算依据'))
  expect(screen.getByText('候选上限 960 页，正文目标 120 页')).toBeTruthy()
  expect(container.textContent).not.toContain('NaN')
  expect(screen.getByRole('button', {name: '无上限'}).getAttribute('aria-pressed')).toBe('true')
})
