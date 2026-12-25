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

const action = {name: '仅用已核验内容生成报告'}

async function openStudy(available: boolean) {
  const study = '/api/v1/research/publication'
  let accepted = false
  const submissions: RequestInit[] = []
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} })
  vi.stubGlobal('scrollTo', vi.fn())
  vi.stubGlobal('fetch', async (url:string, init?:RequestInit) => {
    if (url === study + '/report/finalize-supported' && init?.method === 'POST') {
      submissions.push(init)
      accepted = true
      return Response.json({execution_id: 'finalizing'})
    }
    if (url === study) return Response.json({
      session_id: 'publication', query: '东南大学的推理优化研究', citations: [],
      execution_id: accepted ? 'finalizing' : 'reviewed',
      status: accepted ? 'running' : 'paused',
      runtime_status: accepted ? 'running' : 'final_report_needs_revision',
      publication_finalization_available: !accepted && available,
      report_audit: {total_claims: 50, supported_claims: 38, needs_review: true},
    })
    return Response.json([])
  })
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
    <ResearchDashboard ownerId="reader" externalSessionId="publication"/>
  </QueryClientProvider>)
  await screen.findByRole('region', {name:'研究执行控制'})
  return {submissions, controls: () => within(screen.getByRole('region', {name:'研究执行控制'}))}
}

test('a reader can finish the original study using verified paragraphs and see the resumed execution', async () => {
  const {controls, submissions} = await openStudy(true)
  await userEvent.setup().click(controls().getByRole('button', action))
  await waitFor(() => expect(submissions).toHaveLength(1))
  expect(submissions[0].body).toBeUndefined()
  await waitFor(() => expect(controls().getByRole('button', {name: '暂停'})).toBeTruthy())
  expect(controls().queryByRole('button', action)).toBeNull()
})

test('a partial audit alone cannot authorize finalization', async () => {
  const {controls} = await openStudy(false)
  expect(controls().queryByRole('button', action)).toBeNull()
})
