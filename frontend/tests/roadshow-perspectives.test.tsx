// @vitest-environment jsdom
import React from 'react'
import {afterEach, expect, test, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, within} from '@testing-library/react'
import {QueryClient, QueryClientProvider} from '@tanstack/react-query'
import ResearchPlanSummary from '../src/components/ResearchPlanSummary'

afterEach(()=>{cleanup();vi.unstubAllGlobals()})

test('a researcher can distinguish a collected perspective from a question without evidence steps', () => {
  const plan = {
    revision: 1, strategy: 'dynamic', reason: 'bounded_model_plan', plan_version: 'p1',
    steps: [{node_id: 'paper', node_type: 'browser', purpose: 'Read original',
      query: 'https://example.org/paper', depends_on: [], condition: 'always', parallel: true,
      perspective_ids: ['methods']}],
    perspectives: [
      {perspective_id: 'methods', label: 'Reproducibility', question: 'Which conditions are reproducible?',
        rationale: 'The user has one GPU.', node_ids: ['paper']},
      {perspective_id: 'cost', label: 'Cost', question: 'What is the operating cost?',
        rationale: 'Needed for resource planning.', node_ids: []},
    ],
  }
  render(<ResearchPlanSummary plan={plan} dag={{nodes: [{node_id: 'paper', status: 'done'}]}}/>)
  const group = screen.getByRole('region', {name: '研究视角'})
  expect(within(group).getByText('Which conditions are reproducible?')).toBeTruthy()
  expect(within(group).getByText('已完成取证步骤 1 / 1；结论仍需核对')).toBeTruthy()
  expect(within(group).getByText('尚无可执行取证步骤')).toBeTruthy()
  expect(within(group).getByText('What is the operating cost?')).toBeTruthy()
})

test('hierarchical material progress never presents a summary as verified evidence',()=>{
  render(<ResearchPlanSummary methodStatus={{raptor:{status:'paused',layers:2,leaf_count:18,node_count:24,
    pending_summary:true,summary_role:'navigation_only',stop_reason:'raptor_summary_recovery_required'}}}/>)
  const status=screen.getByRole('region',{name:'跨资料整理进度'})
  expect(within(status).getByText('已保留 18 个原文片段、2 层主题摘要')).toBeTruthy()
  expect(within(status).getByText('摘要仅用于定位材料，结论仍由原文核对。')).toBeTruthy()
  expect(within(status).getByRole('alert').textContent).toContain('上次摘要调用的结果尚未确认')
})

test('tree traversal shows the search limit and actual material gain',()=>{
  render(<ResearchPlanSummary methodStatus={{lats:{status:'stopped',iterations:2,iteration_limit:2,
    stop_reason:'iteration_limit',reward_semantics:'material_gain_not_truth',
    observations:[{node_id:'paper',new_materials:1,new_full_texts:1,reward:.5,meaning:'material_gain_not_truth'}]}}}/>)
  const status=screen.getByRole('region',{name:'分支探索进度'})
  expect(within(status).getByText('已探索 2 / 2 个步骤')).toBeTruthy()
  expect(within(status).getByText('已到探索上限，保留未完成问题。')).toBeTruthy()
  expect(within(status).getByText('paper：新增 1 份材料，其中全文 1 份')).toBeTruthy()
})

test('a researcher opens grouped original material and sends an unresolved question to a new research draft',async()=>{
  const question={perspective_id:'methods',label:'Reproduction',question:'Can this run on one GPU?',rationale:'Local resource limit',
    node_ids:['read'],evidence_ids:['paper'],coverage:'material_collected_not_verified',curation:{
      summary:'The experiment uses one GPU; memory is unspecified.',evidence_ids:['paper'],
      followup_questions:['What memory does the appendix report?'],semantics:'material_organization_not_verified_claims'}}
  const calls:string[]=[]
  vi.stubGlobal('fetch',vi.fn(async(input:string)=>{
    calls.push(input)
    return new Response(JSON.stringify(input.includes('/knowledge-map')?{
      questions:[question],materials:[{evidence_id:'paper',title:'Original experiment',url:'https://example.org/paper',start:0,end:50}]
    }:{text:'Measured on one GPU.',start:0,end:20}),{status:200,headers:{'Content-Type':'application/json'}})
  }))
  const followup=vi.fn()
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
    <ResearchPlanSummary sessionId="task" status="completed" onFollowUp={followup} plan={{
      revision:1,strategy:'dynamic',reason:'question-driven',plan_version:'v1',steps:[],perspectives:[question]}}/>
  </QueryClientProvider>)
  fireEvent.click(screen.getByRole('button',{name:'查看问题与资料'}))
  const map=await screen.findByRole('region',{name:'问题与资料整理'})
  expect(await within(map).findByText(question.curation.summary)).toBeTruthy()
  fireEvent.click(within(map).getByRole('button',{name:'阅读原文：Original experiment'}))
  expect(await within(map).findByText('Measured on one GPU.')).toBeTruthy()
  fireEvent.click(within(map).getByRole('button',{name:'继续研究：What memory does the appendix report?'}))
  expect(followup).toHaveBeenCalledWith('What memory does the appendix report?')
  expect(calls).toEqual(['/api/v1/research/task/knowledge-map','/api/v1/research/task/evidence/paper?start=0&end=50'])
})
