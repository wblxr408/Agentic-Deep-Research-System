// @vitest-environment jsdom
import React from 'react'
import {afterEach,expect,test} from 'vitest'
import {cleanup,render,screen,within} from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import CorpusSummary from '../src/components/CorpusSummary'

afterEach(cleanup)
const members=['a','b','c'].map(id=>({source_id:`source-${id}`,work_id:`paper-${id}`,name:`Paper ${id}`,
  record_kind:'fulltext',parse_version_id:`parse-${id}`}))
const dispositions={policy:'adrs-declared-work-dispositions-v1',scope_id:'scope-current',report_content_id:'report-current',complete:false,
  works:[
    {work_id:'paper-a',source_ids:['source-a'],screening_status:'accepted',status:'reported',
      destinations:[{output_id:'output-a',destination:'appendix',paragraph_ids:['appendix-comparison'],reason:'实验对照表保留于附录'}],scope_decisions:[]},
    {work_id:'paper-b',source_ids:['source-b'],screening_status:'excluded',status:'scope_excluded',destinations:[],
      scope_decisions:[{status:'excluded',output_id:'output-b',evidence_ids:['e-b'],source_ids:['source-b'],reason_code:'publication_date_out_of_scope',
        reason:'原文明确发表于所选时间范围之前',basis:[{evidence_id:'e-b',source_url:'https://example.org/paper-b',start:10,end:28,
          quote:'Published in 2010.',source_id:'source-b',parse_version_id:'parse-b',source_content_version:'content-b',source_access_revision:2}]}]},
    {work_id:'paper-c',source_ids:['source-c'],screening_status:'accepted',status:'unresolved',destinations:[],scope_decisions:[],
      reason:'current_report_destination_unavailable'},
  ]}
const corpus={
  declaration:{collection_mode:'rag_corpus',rag_membership:{scope_id:'scope-current',declared_work_count:3,members},
    effective_seed_urls:[],effective_search_terms:[],search_terms:[],source_policy:null,
    inclusion:{start_date:'2020-01-01',end_date:'2026-11-29',disciplines:[],topic:'论文',output_types:[]}},
  schema_version:'v2',coverage:'declared',request_frozen_at:'2026-11-29',evaluated_at:'2026-11-29',counting_unit:'source',
  counts:{source_candidates:0,accepted_publications:2,accepted_research_families:2,excluded_candidates:1,pending_candidates:0,accepted_without_full_text:0,duplicate_seed_urls:0},records:[],limits:[],
  declared_membership:{version:'adrs-declared-member-progress-v1',scope_id:'scope-current',
    sources:members.map(source=>({...source,acquisition_status:'retained_matching_version',full_text_available:true})),
    works:members.map((source,i)=>({work_id:source.work_id,screening_status:i===1?'excluded':'accepted',reading_progress:[]}))},
  declared_dispositions:dispositions,
}

test('each frozen work shows its report destination, source-backed exclusion, or unresolved disposition independently',async()=>{
  render(<CorpusSummary corpus={corpus}/>)
  const user=userEvent.setup()
  for(const member of members)await user.click(screen.getByText(member.work_id))
  const a=within(screen.getByRole('group',{name:'paper-a'}))
  expect(a.getByText('已记录报告去向')).toBeTruthy()
  expect(a.getByText('附录')).toBeTruthy()
  expect(a.getByText('appendix-comparison')).toBeTruthy()
  expect(a.getByText('实验对照表保留于附录')).toBeTruthy()
  expect(a.queryByText('Published in 2010.')).toBeNull()
  const b=within(screen.getByRole('group',{name:'paper-b'}))
  expect(b.getByText('按研究范围排除')).toBeTruthy()
  expect(b.getByText('Published in 2010.')).toBeTruthy()
  expect(b.getByRole('link',{name:'e-b'}).getAttribute('href')).toBe('https://example.org/paper-b')
  expect(b.queryByText('appendix-comparison')).toBeNull()
  const c=within(screen.getByRole('group',{name:'paper-c'}))
  expect(c.getByText('最终去向待确认')).toBeTruthy()
  expect(c.getByText('当前报告尚未记录有效去向')).toBeTruthy()
  expect(c.queryByText('已记录报告去向')).toBeNull()
  expect(screen.getByText('部分指定作品的最终去向仍未落实。')).toBeTruthy()
})

test('a disposition from a different frozen scope is hidden while the current reading records remain available',async()=>{
  const {rerender}=render(<CorpusSummary corpus={corpus}/>)
  await userEvent.click(screen.getByText('paper-a'))
  expect(screen.getByText('appendix-comparison')).toBeTruthy()
  rerender(<CorpusSummary corpus={{...corpus,declared_dispositions:{...dispositions,scope_id:'old-scope',complete:true}}}/>)
  expect(screen.queryByText('appendix-comparison')).toBeNull()
  expect(screen.queryByText('已记录报告去向')).toBeNull()
  expect(screen.getByText('最终去向记录与本次资料范围不一致，需重新核对。')).toBeTruthy()
  expect(within(screen.getByRole('group',{name:'paper-a'})).getByText('已取得完整原文')).toBeTruthy()
})
