// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import App from '../src/App'

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener() {}, removeEventListener() {} }))
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

test('the technology page opens in the same workspace with the full signed-in navigation', async () => {
  window.history.replaceState(null, '', '/?view=documents')
  vi.stubGlobal('scrollTo', vi.fn())
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/v1/auth/status') return Response.json({ initialized: true })
    if (url === '/api/v1/auth/me') return Response.json({ id: 'admin', username: '研究管理员', role: 'admin' })
    return Response.json({ items: [] })
  }))
  render(<App />)
  const user = userEvent.setup()
  const nav = await screen.findByRole('navigation', { name: '主导航' })
  const technology = within(nav).getByRole('link', { name: '技术原理' })
  await user.click(technology)

  expect(await screen.findByRole('heading', { name: '研究架构与执行细节' })).toBeTruthy()
  expect(screen.getByRole('navigation', { name: '主导航' })).toBe(nav)
  expect(technology.getAttribute('aria-current')).toBe('page')
  expect(within(nav).getByRole('button', { name: '控制台' })).toBeTruthy()
  expect(screen.getAllByRole('main')).toHaveLength(1)
  expect(screen.getByRole('button', { name: '账号：研究管理员' })).toBeTruthy()
})

test('a public technology link also shows workspace navigation without a session', async () => {
  window.history.replaceState(null, '', '/?view=technology')
  vi.stubGlobal('fetch', vi.fn(async (url: string) =>
    url === '/api/v1/auth/status' ? Response.json({ initialized: true }) : Response.json({}, { status: 401 })))
  render(<App />)

  expect(await screen.findByRole('heading', { name: '研究架构与执行细节' })).toBeTruthy()
  const nav = screen.getByRole('navigation', { name: '主导航' })
  expect(within(nav).getByRole('button', { name: '研究' })).toBeTruthy()
  expect(within(nav).queryByRole('button', { name: '控制台' })).toBeNull()
  expect(screen.getByRole('button', { name: '登录' })).toBeTruthy()
})
