// @vitest-environment jsdom
import React, { useState } from 'react'
import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { FocusFields } from '../src/components/ResearchChoiceFields'
import { UnderstandingSummary, type UnderstandingSnapshot } from '../src/components/QueryUnderstandingPanel'
import { setupFromRequest } from '../src/components/researchSetup'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

test('choosing deep adds technical reading to recommended content and allows removing it explicitly', async () => {
  vi.stubGlobal('fetch', async () => Response.json({ purposes: [{ id: 'research_development',
    default_modules: ['landscape', 'evolution', 'validation'] }] }))
  function Form() {
    const [value, set] = useState(() => setupFromRequest({ organization_research: {} }))
    return <FocusFields value={value} onChange={set} skills={[]}/>
  }
  render(<QueryClientProvider client={new QueryClient()}><Form/></QueryClientProvider>)
  const user = userEvent.setup()
  await user.click(screen.getByRole('button',{ name: /深入原文与技术细节/ }))
  await user.click(screen.getByText('调整报告内容'))
  const technical = screen.getByRole('checkbox', { name: '关键技术' }) as HTMLInputElement
  expect(technical.checked).toBe(true)
  await user.click(technical)
  expect(technical.checked).toBe(false)
  expect(screen.getByText('已选 3 项')).toBeTruthy()
})

test('preview shows source entrances, planned searches and verification without promising provider availability', () => {
  const value = {
    ready: true, query_type: 'exploration', slots: { entities: [], modules: ['deep_dive'],
      purpose: 'research_development', additional_constraints: '按原文作者单位确认成果归属' },
    temporal: {}, clarifications: [], delivery: { template: 'markdown-v1', formats: ['markdown'] },
    execution_readiness: { model: 'Agnes 2.5 Pro', provider_balance: 'unchecked' },
    research_preview: { source_urls: ['https://www.pku.edu.cn/'], searches: { work: 'Peking University LLM serving prefill' },
      question_modules: ['deep_dive'], source_kinds: ['public_web', 'original_publications'], verification: 'organization' },
  } as unknown as UnderstandingSnapshot
  render(<UnderstandingSummary value={value}/>)
  const preview = within(screen.getByRole('region', { name: '研究计划预览' }))
  expect(preview.getByText('研究设置已确认')).toBeTruthy()
  expect(preview.getByText('供应商余额与可用性待验证。')).toBeTruthy()
  expect(preview.getByText('Peking University LLM serving prefill')).toBeTruthy()
  expect(preview.getByRole('link', { name: 'www.pku.edu.cn' })).toBeTruthy()
  expect(preview.getByText('按原文作者单位确认成果归属')).toBeTruthy()
})
