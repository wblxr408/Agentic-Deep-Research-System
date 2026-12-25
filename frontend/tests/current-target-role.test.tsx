// @vitest-environment jsdom
import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { UnderstandingSummary } from '../src/components/QueryUnderstandingPanel'
import ResearchFlow from '../src/components/ResearchFlow'
import { requestResearchPreview } from '../src/components/researchPreview'
import { researchPreview } from './research-fixtures'

const subject={entity_id:'query-1',type:'university',name:'东南大学',origin:'query'}
const topic='推理优化模型'
const question=subject.name+'的'+topic+'的研究'

afterEach(()=>{
  cleanup()
  vi.unstubAllGlobals()
})

function previewWithTopic(value:unknown) {
  vi.stubGlobal('fetch',async()=>new Response(JSON.stringify({
    ...researchPreview,slots:{...researchPreview.slots,question,topic:value,entities:[subject]},
  })))
  return requestResearchPreview({query:question})
}

test('a university and its research topic occupy distinct fields in the returned plan',async()=>{
  const plan=await previewWithTopic(topic)
  render(<UnderstandingSummary value={plan}/>)
  const fields=screen.getAllByRole('definition').map(item=>item.textContent)
  expect(fields).toEqual(expect.arrayContaining([subject.name,topic]))
})

test('a malformed topic is rejected before it can replace the currently displayed plan',async()=>{
  await expect(previewWithTopic({text:topic})).rejects.toBeInstanceOf(Error)
})

test('inspecting personal sources keeps the target separate from the selected source scope',()=>{
  vi.stubGlobal('ResizeObserver',class {observe(){} disconnect(){}})
  const context={query:question,scope:subject.name,topic,internalSources:true,accountName:'reviewer'}
  render(<ResearchFlow plan={undefined} status="completed" events={[]} context={context}
    dag={{nodes:[{node_id:'one',status:'completed',node_type:'search',query:question}]}}/>)
  fireEvent.click(screen.getByRole('button',{name:'本人资料：已启用内部资料'}))
  const details=()=>within(screen.getByRole('dialog')).getAllByRole('paragraph').map(row=>row.textContent)
  expect(details()).not.toContain(subject.name)
  expect(details()).toContain(context.accountName)
  fireEvent.keyDown(document,{key:'Escape'})
  fireEvent.click(screen.getByRole('button',{name:'研究范围：'+subject.name}))
  expect(details()).toEqual(expect.arrayContaining([subject.name,topic]))
  expect(details()).not.toContain(context.accountName)
})
