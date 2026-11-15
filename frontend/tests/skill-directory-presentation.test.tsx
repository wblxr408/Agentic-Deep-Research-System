// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, test, vi } from 'vitest'
import SkillManager from '../src/components/SkillManager'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

test('the directory identifies each method by its own research stage and reports one count', async () => {
  const defaults = { version: 1, description: '研究方法', tags: [], keywords: [], allowed_tools: [] }
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ items: [
    { ...defaults, id: 'evidence', name: '来源交叉核验', stages: ['reflection'], enabled: true },
    { ...defaults, id: 'comparison', name: '技术路线比较', stages: ['analyst'], enabled: false },
  ] })))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><SkillManager /></QueryClientProvider>)
  const frame = screen.getByTitle('研究方法 · Northloop') as HTMLIFrameElement
  const doc = frame.contentDocument!
  doc.open(); doc.write(frame.srcdoc); doc.close()
  fireEvent.load(frame)
  const directory = within(doc.body)
  await directory.findByRole('heading', { name: '来源交叉核验' })
  const [evidence, comparison] = directory.getAllByRole('article')
  expect(within(evidence).getByText('核对')).toBeTruthy()
  expect(within(comparison).getByText('分析')).toBeTruthy()
  expect(directory.getByRole('status').textContent).toBe('共 2 个研究方法')

  fireEvent.input(directory.getByRole('searchbox'), { target: { value: '技术' } })
  expect(directory.getByRole('status').textContent).toBe('显示 1 个，共 2 个研究方法')
  expect(directory.queryByRole('heading', { name: '来源交叉核验' })).toBeNull()
})
