// @vitest-environment jsdom
import React from 'react'
import {afterEach,expect,test,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react'
import ResearchPlanSummary from '../src/components/ResearchPlanSummary'

afterEach(()=>{cleanup();vi.unstubAllGlobals()})

test('the owner reviews a candidate and saves it through its bound task reference',async()=>{
  const requests:unknown[][]=[]
  vi.stubGlobal('fetch',vi.fn(async(...args:unknown[])=>{requests.push(args);return new Response(JSON.stringify({skill_id:'saved',enabled:false,replayed:false}),{status:200})}))
  render(<ResearchPlanSummary status="completed" sessionId="task" methodStatus={{learning:{status:'review_required',episode_count:1,
    candidates:[{candidate_id:'candidate',name:'Find experimental evidence',description:'Use original evaluations.',
      preconditions:'Public research is permitted.',steps:['Search for evaluation methods.'],origin_node_ids:['search-1'],
      program:{steps:[{node_id:'find',tool:'search',query_template:'{{question}} evaluation',depends_on:[]}]}}]}}}/>)
  expect(screen.getByText('Find experimental evidence')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'保存为待审方法'}))
  await waitFor(()=>expect(screen.getByText('已保存为停用方法，请在方法管理中审阅后启用。')).toBeTruthy())
  expect(requests).toEqual([['/api/v1/research/task/workflow-candidates/candidate/save',{method:'POST'}]])
  expect((screen.getByRole('button',{name:'已保存'}) as HTMLButtonElement).disabled).toBe(true)
})
