// @vitest-environment jsdom
import React from 'react'
import {afterEach,expect,test} from 'vitest'
import {cleanup,render,screen,within} from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import CorpusSummary,{type CorpusSnapshot} from '../src/components/CorpusSummary'

afterEach(cleanup)
const members=[
  {source_id:'a',work_id:'paper-a',name:'论文 A 的全文',record_kind:'fulltext',parse_version_id:'v1'},
  {source_id:'b',work_id:'paper-b',name:'论文 B 的摘要',record_kind:'abstract',parse_version_id:'v2'},
  {source_id:'c',work_id:'paper-b',name:'论文 B 的全文',record_kind:'fulltext',parse_version_id:'v3'},
]
const base:CorpusSnapshot={
  declaration:{collection_mode:'rag_corpus',rag_membership:{declared_work_count:2,members},
    effective_seed_urls:[],effective_search_terms:[],search_terms:[],source_policy:null,
    inclusion:{start_date:'2020-01-01',end_date:'2026-11-29',disciplines:[],topic:'论文',output_types:[]}},
  schema_version:'v2',coverage:'declared',request_frozen_at:'2026-11-29',evaluated_at:'2026-11-29',counting_unit:'source',
  counts:{source_candidates:0,accepted_publications:0,accepted_research_families:0,excluded_candidates:0,pending_candidates:0,accepted_without_full_text:0,duplicate_seed_urls:0},records:[],limits:[],
}
const progress={
  version:'adrs-declared-member-progress-v1',
  sources:members.map((source,i)=>({...source,acquisition_status:i===2?'not_retained':'retained_matching_version',full_text_available:i===0,
    read_gap_history:i===2?[{reason:'current_source_access_or_revision_changed'}]:[]})),
  works:[{work_id:'paper-a',screening_status:'not_screened',reading_progress:[]},
    {work_id:'paper-b',screening_status:'accepted',reading_progress:[{output_id:'output-b',reading_status:'needs_evidence',
      reading_level:'source_located_fields_from_abstract_or_partial',required_fields:['method_overview','conditions'],located_fields:['method_overview'],missing_fields:['conditions'],
      gaps:[{field:'conditions',reason:'full_text_unavailable_not_inferred_from_abstract'}],supplementation:{status:'pending'}}]}],
}

test('readers can distinguish retained full text, field evidence from an abstract, and an inaccessible source from the same work',async()=>{
  const user=userEvent.setup()
  render(<CorpusSummary corpus={{...base,declared_membership:progress}}/>)
  const view=within(screen.getByRole('region',{name:'逐篇阅读进度'}))
  await user.click(view.getByText('paper-a'))
  const a=within(view.getByRole('group',{name:'paper-a'}))
  expect(a.getByText('已取得完整原文')).toBeTruthy()
  expect(a.getByText('尚未筛选作品')).toBeTruthy()
  expect(a.getByText('尚无字段阅读记录')).toBeTruthy()
  await user.click(view.getByText('paper-b'))
  const b=within(view.getByRole('group',{name:'paper-b'}))
  expect(b.getByText('来源权限或版本已变化')).toBeTruthy()
  expect(b.getByText('字段定位于摘要或部分原文')).toBeTruthy()
  expect(b.getByText('方法概览')).toBeTruthy()
  expect(b.getByText('适用／复现条件')).toBeTruthy()
  expect(b.getByText('缺少支持此字段的全文依据')).toBeTruthy()
  expect(b.getByText('等待定向补证')).toBeTruthy()
})

test('a saved declaration without a task reading projection reports unknown progress for its members',async()=>{
  render(<CorpusSummary corpus={base}/>)
  const view=within(screen.getByRole('region',{name:'逐篇阅读进度'}))
  await userEvent.click(view.getByText('paper-a'))
  const a=within(view.getByRole('group',{name:'paper-a'}))
  expect(a.getByText('论文 A 的全文')).toBeTruthy()
  expect(a.getByText('当前快照未记录逐篇进度')).toBeTruthy()
  expect(a.queryByText('尚未筛选作品')).toBeNull()
})
