// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import DocumentManager from '../src/components/DocumentManager'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

test('Corvid opens the existing ADRS file intake workflow from its upload button', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ items: [] })))
  HTMLDialogElement.prototype.showModal ??= function () { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close ??= function () { this.removeAttribute('open') }

  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><DocumentManager /></QueryClientProvider>)
  const iframe = screen.getByTitle('资料库 · Corvid') as HTMLIFrameElement
  const doc = iframe.contentDocument!
  // jsdom leaves srcdoc blank. Populate the actual configured template in the frame.
  doc.open(); doc.write(iframe.srcdoc); doc.close()
  fireEvent.load(iframe)
  const upload = [...doc.querySelectorAll('button')].find(button => button.textContent?.trim() === '上传资料')!
  fireEvent.click(upload)
  expect(await screen.findByRole('dialog', { name: '添加资料' })).toBeTruthy()
  expect(screen.getByLabelText('上传资料文件')).toBeTruthy()
})

test('Corvid filters its own table and opens the selected original text', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.includes('/parsing')) return Response.json({ text: '这是第二份资料的保存原文。' })
    const source = { group_name: '待核验', file_name: null, file_ext: 'md', status: 'active', metadata: {}, updated_at: '2026-11-14T03:20:00Z' }
    return Response.json({ items: [{ ...source, id: 'one', name: '研究计划' }, { ...source, id: 'two', name: '具身智能路线图' }] })
  }))
  HTMLDialogElement.prototype.showModal ??= function () { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close ??= function () { this.removeAttribute('open') }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><DocumentManager /></QueryClientProvider>)
  const iframe = screen.getByTitle('资料库 · Corvid') as HTMLIFrameElement
  const doc = iframe.contentDocument!
  doc.open(); doc.write(iframe.srcdoc); doc.close()
  fireEvent.load(iframe)
  const table = within(doc.body)
  expect(await table.findByText('研究计划')).toBeTruthy()
  fireEvent.input(table.getByRole('searchbox', { name: '搜索资料' }), { target: { value: '具身' } })
  await waitFor(() => expect(table.queryByText('研究计划')).toBeNull())
  fireEvent.click(table.getByRole('button', { name: '具身智能路线图' }))
  expect(await screen.findByText('这是第二份资料的保存原文。')).toBeTruthy()
})
