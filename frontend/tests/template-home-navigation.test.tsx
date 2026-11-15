// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, test, vi } from 'vitest'
import App from '../src/App'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

test('the localized template links to the real ADRS research workflow', async () => {
  vi.stubGlobal('scrollTo', vi.fn())
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/v1/auth/status') return Response.json({ initialized: true })
    if (url === '/api/v1/auth/me') return Response.json({}, { status: 401 })
    throw new Error(`Unexpected request: ${url}`)
  }))
  const user = userEvent.setup()
  render(<App />)

  const hero = screen.getByRole('region', { name: '知之为知之，不知则搜之。' })
  const workflow = within(hero).getByRole('link', { name: '查看研究过程' })
  expect(workflow.getAttribute('href')).toBe('/research-process/')

  await user.click(within(hero).getByRole('link', { name: '开始研究' }))
  expect(new URLSearchParams(window.location.search).get('view')).toBe('research')
  expect(await screen.findByLabelText('用户名')).toBeTruthy()
})
