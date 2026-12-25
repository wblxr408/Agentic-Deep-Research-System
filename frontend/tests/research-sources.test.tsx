// @vitest-environment jsdom
import React from 'react'
import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ResearchDashboard from '../src/components/ResearchDashboard'
import { researchPreview } from './research-fixtures'

vi.mock('../src/hooks/useSSE', () => ({ useSSE: () => ({ events: [], status: 'idle', error: null, clearEvents: vi.fn() }) }))
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function mount() {
  const submitted: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/v1/research/understanding') return Response.json(researchPreview)
    if (url === '/api/v1/research' && init?.method === 'POST') {
      submitted.push(JSON.parse(String(init.body)))
      return Response.json({ session_id: 'source-test', status: 'running' })
    }
    if (url === '/api/v1/channels') return Response.json({ items: [] })
    return Response.json({ detail: 'unused in this scenario' }, { status: 404 })
  }))
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ResearchDashboard /></QueryClientProvider>)
  return submitted
}

test('public research submits with internal documents disabled by default', async () => {
  const user = userEvent.setup()
  const submitted = mount()
  await user.type(screen.getByRole('textbox', { name: '研究问题' }), '公开市场研究')
  await user.click(screen.getByRole('button', { name: '开始研究' }))
  await waitFor(() => expect(submitted).toHaveLength(1))
  expect(submitted[0].use_internal_docs).toBe(false)
  expect(submitted[0].rag_group).toBeNull()
  expect(submitted[0].allow_web_after_rag_hit).toBeUndefined()
})

test.each([true, false])('enabling documents and then retaining selection %s sends the matching scope', async (keepEnabled) => {
  const user = userEvent.setup()
  const submitted = mount()
  await user.click(screen.getByRole('button', { name: '公开网络' }))
  const sources = within(screen.getByRole('group', { name: '资料选择' }))
  expect(screen.queryByRole('textbox', { name: '资料分组' })).toBeNull()
  await user.click(sources.getByRole('button', { name: /网络 \+ 我的资料/ }))
  const group = screen.getByRole('textbox', { name: '资料分组' })
  await user.type(group, 'project-a')
  if (!keepEnabled) {
    await user.click(sources.getByRole('button', { name: /^公开网络/ }))
    expect(screen.queryByRole('textbox', { name: '资料分组' })).toBeNull()
  }
  await user.click(screen.getByRole('button', { name: '应用选择' }))
  await user.type(screen.getByRole('textbox', { name: '研究问题' }), '公开市场研究')
  await user.click(screen.getByRole('button', { name: '开始研究' }))
  await waitFor(() => expect(submitted).toHaveLength(1))
  expect(submitted[0].use_internal_docs).toBe(keepEnabled)
  expect(submitted[0].rag_group).toBe(keepEnabled ? 'project-a' : null)
})
