// @vitest-environment jsdom
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, test, vi } from 'vitest'
import ResearchDashboard from '../src/components/ResearchDashboard'
import { researchPreview } from './research-fixtures'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  localStorage.clear()
})

async function compose(preview: () => Promise<Response>) {
  const user = userEvent.setup()
  const starts: unknown[] = []
  vi.stubGlobal('fetch', async (path: string, init: RequestInit = {}) => {
    if (path === '/api/v1/research/understanding') return preview()
    if (path === '/api/v1/research' && init.method === 'POST') starts.push(init.body)
    if (path === '/api/v1/research/preferences/me') return Response.json({ version: 0, preferences: {} })
    return Response.json({}, {status: 404})
  })
  const client = new QueryClient({defaultOptions: {queries: {retry: false}}})
  render(<QueryClientProvider client={client}><ResearchDashboard ownerId="preview-owner" /></QueryClientProvider>)
  const field = screen.getByRole('textbox', {name: '研究问题'})
  await user.type(field, '东南大学的推理优化模型的研究')
  const button = screen.getByRole('button', {name: '预览计划'})
  await user.click(button)
  return {user, field, button, starts}
}

test('preview puts the plan in focus, replaces it on failure, then recovers on the same question', async () => {
  const respond = vi.fn()
    .mockResolvedValueOnce(Response.json(researchPreview))
    .mockResolvedValueOnce(Response.json({detail:'query_preview_temporarily_unavailable'}, {status:503}))
    .mockResolvedValueOnce(Response.json(researchPreview))
  const {user, button, starts} = await compose(respond)
  const plan = () => screen.queryByRole('region', {name: '研究计划预览'})
  await waitFor(() => expect(document.activeElement === plan()).toBe(true))
  await user.click(button)
  const failure = await screen.findByRole('alert')
  expect(document.activeElement === failure).toBe(true)
  expect(plan()).toBeNull()
  await user.click(button)
  await waitFor(() => expect(document.activeElement === plan()).toBe(true))
  expect(screen.queryByRole('alert')).toBeNull()
  expect(starts).toHaveLength(0)
})

test('a truncated preview is recoverable without losing the typed question', async () => {
  const {field, starts} = await compose(async () => new Response('{"ready":'))
  const error = await screen.findByRole('alert')
  expect(document.activeElement === error).toBe(true)
  expect((field as HTMLTextAreaElement).value).toBe('东南大学的推理优化模型的研究')
  expect(starts).toHaveLength(0)
})

test('the focused plan identifies the submitted question even without extracted entities', async () => {
  const {field} = await compose(async () => Response.json({
    ...researchPreview, slots: {...researchPreview.slots, question:'东南大学的推理优化模型的研究'},
  }))
  const plan = await screen.findByRole('region', {name:'研究计划预览'})
  expect(within(plan).getByText((field as HTMLTextAreaElement).value)).toBeTruthy()
})

test('a stalled preview releases the button for retry and cancels its transport', async () => {
  const user = userEvent.setup()
  let cancelled = false
  vi.stubGlobal('fetch', async (path: string, init: RequestInit = {}) => {
    if (path !== '/api/v1/research/understanding') return Response.json({}, {status:404})
    return new Promise<Response>((_, reject) => {
      init.signal?.addEventListener('abort', () => {
        cancelled = true
        reject(new DOMException('Aborted', 'AbortError'))
      })
    })
  })
  const client = new QueryClient({defaultOptions: {queries: {retry: false}}})
  render(<QueryClientProvider client={client}><ResearchDashboard /></QueryClientProvider>)
  await user.type(screen.getByRole('textbox', {name:'研究问题'}), '东南大学的推理优化模型的研究')
  const preview = screen.getByRole('button', {name:'预览计划'}) as HTMLButtonElement
  vi.useFakeTimers()
  try {
    fireEvent.click(preview)
    await act(async () => { await vi.advanceTimersByTimeAsync(21000) })
    expect(cancelled).toBe(true)
    expect(preview.disabled).toBe(false)
    expect(document.activeElement === screen.getByRole('alert')).toBe(true)
  } finally {
    vi.useRealTimers()
  }
})

test('returning to edit during preview keeps typing focus and rejects the outdated result', async () => {
  let finish!: (response: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  const {user, field, starts} = await compose(() => pending)
  await user.type(field, '，限近三年')
  finish(Response.json(researchPreview))
  await screen.findByRole('alert')
  expect(document.activeElement === field).toBe(true)
  expect(screen.queryByRole('region', {name: '研究计划预览'})).toBeNull()
  expect(starts).toHaveLength(0)
})
