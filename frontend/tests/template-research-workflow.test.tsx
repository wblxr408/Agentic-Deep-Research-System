// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, test, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ResearchDashboard from '../src/components/ResearchDashboard'

vi.mock('../src/hooks/useSSE', () => ({ useSSE: () => ({ events: [], status: 'idle', error: null, clearEvents: vi.fn() }) }))

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

test('a completed report returns to its workspace and opens a real task source', async () => {
  vi.stubGlobal('scrollTo', vi.fn())
  window.history.replaceState(null, '', '/?view=research&session=template-run')
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/v1/research/template-run') return Response.json({
      session_id: 'template-run', status: 'completed', query: '东南大学研究合作的公开记录',
      report: '# 合作研究结果\n\n## 研究范围\n\n来源可以回查。',
      citations: [{ citation_id: 'citation:1', source_title: '机构合作记录', source_url: 'https://example.org/project', extracted_evidence: '联合实验的信息来自机构公告。' }],
    })
    if (url.endsWith('/tool-calls')) return Response.json([])
    if (url.endsWith('/ingestion')) return Response.json({ persisted: true, view: { schema_version: '1', summary: {}, sources: {}, recovery_events: {}, conflicts: [] } })
    if (url.endsWith('/quality')) return Response.json({})
    if (url.endsWith('/budget/recommendation')) return Response.json({}, { status: 404 })
    return Response.json({ items: [] })
  }))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><ResearchDashboard /></QueryClientProvider>)
  const navigation = await screen.findByRole('navigation', { name: '报告导航' })
  expect(screen.getByRole('heading', { name: '合作研究结果' })).toBeTruthy()
  await userEvent.click(within(navigation).getByRole('button', { name: '返回研究工作区' }))
  const sources = screen.getByRole('region', { name: '研究来源' })
  HTMLDialogElement.prototype.showModal ??= function () { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close ??= function () { this.removeAttribute('open') }
  await userEvent.click(within(sources).getByRole('button', { name: '机构合作记录' }))
  const dialog = await screen.findByRole('dialog', { name: '来源原文' })
  expect(within(dialog).getByText('联合实验的信息来自机构公告。', { exact: true })).toBeTruthy()
})
