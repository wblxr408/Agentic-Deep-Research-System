import {t,useLocale,uiDefinition} from '../i18n'

interface FrozenSource {source_id:string;work_id:string;name:string;record_kind:string;parse_version_id:string}
export interface FrozenMembership {scope_id?:string;declared_work_count:number;members:FrozenSource[]}
interface Gap {field?:string;kind?:string;reason?:string|null}
interface SourceProgress extends FrozenSource {
  acquisition_status?:string;full_text_available?:boolean;read_gap_history?:Gap[]
}
interface FieldReading {
  output_id:string;reading_status:string;reading_level?:string|null;selection_reason?:string|null
  required_fields?:string[]|null;located_fields?:string[]|null;missing_fields?:string[]|null
  gaps?:Gap[]|null;reading_evidence_gaps?:Gap[]|null;supplementation?:{status:string;reason?:string}|null
}
export interface MemberProgress {
  version:string;scope_id?:string;sources:SourceProgress[];works:Array<{work_id:string;screening_status:string;reading_progress:FieldReading[];
    scope_decisions?:Array<{reason?:string|null;reason_code?:string;status:string}>}>
}
export interface DeclaredDispositions {
  policy:string;scope_id:string;report_content_id:string;complete:boolean
  works:Array<{work_id:string;status:string;reason?:string;source_ids:string[];screening_status:string
    destinations:Array<{output_id:string;destination:string;paragraph_ids:string[];reason?:string}>
    scope_decisions:Array<{status:string;output_id:string;reason_code:string;reason?:string
      basis?:Array<{evidence_id:string;source_url:string;start:number;end:number;quote:string;source_id?:string
        parse_version_id?:string;source_content_version?:string;source_access_revision?:number|string}>}>}>
}
const labels:Record<string,string>=uiDefinition({
  bibliography:'书目记录',abstract:'摘要',fulltext:'全文',
  not_screened:'尚未筛选作品',accepted:'已纳入研究范围',accepted_with_pending:'已纳入范围，仍有待核记录',excluded:'已排除',identity_conflict:'作品身份有冲突',needs_scope_refresh:'原范围判定需要复核',
  not_recorded:'尚无字段阅读记录',not_scheduled:'尚未安排阅读',not_selected:'本次未选入阅读',needs_evidence:'阅读仍缺依据',required_fields_located:'必需字段均已定位',needs_source_refresh:'字段来源需要重新核对',requirements_not_recorded:'未记录必需字段',
  source_located_fields_from_fulltext:'字段定位于原文片段',source_located_fields_from_abstract_or_partial:'字段定位于摘要或部分原文',not_established:'尚无当前有效的字段定位',
  completed:'已完成定向补证',completed_with_gaps:'补证结束，仍有缺口',deferred:'已暂缓定向补证',
  no_admissible_fulltext:'缺少可用于补读的全文，本次未派发补读。',
  no_admissible_source_text:'缺少可用于补读的原文片段，本次未派发补读。',
  problem:'研究问题',prior_limitations:'已有方法局限',method_overview:'方法概览',mechanism:'机制／架构',innovation:'创新主张',experimental_design:'实验设计',baselines:'对照基线',conditions:'适用／复现条件',results:'来源报告的结果',limitations:'结果边界与局限',
  current_source_access_or_revision_changed:'来源权限或版本已变化',frozen_source_version_unavailable:'冻结的解析版本不可用',
  retained_text_unavailable:'没有取得可读文字',retained_text_exceeds_source_read_bound:'原文超过单次读取上限',
  frozen_source_identity_changed:'来源的作品标识已变化',source_access_changed_during_read:'读取期间来源权限已变化',source_access_changed_during_original_retention:'保存原件时来源权限已变化',
  reading_source_binding_unavailable_or_changed:'字段引用的来源已缺失或变化',
  full_text_unavailable_not_inferred_from_abstract:'缺少支持此字段的全文依据',full_text_required_for_this_field:'此字段需要全文依据',
  not_extracted_from_available_source:'现有材料尚未提取出此字段',no_current_located_field_from_this_phase:'本轮没有定位到该字段',
  fulltext_unavailable:'全文尚不可用',field_not_established:'字段尚无可定位的依据',field_not_returned:'本轮未返回该字段',
  publication_date_out_of_scope:'发表日期超出范围',output_type_out_of_scope:'成果类型超出范围',scope_not_established:'尚缺确定研究范围的依据',
  'literal quote is absent from retained source':'保存的来源中找不到所引原句',
  'proof is not retained primary work or publisher-linked document':'字段依据未关联到保留的原作品或出版文档',
  explicit_all_accepted_works_requested:'本次要求阅读所有纳入作品',
  reported:'已记录报告去向',scope_excluded:'按研究范围排除',unresolved:'最终去向待确认',
  main:'正文',appendix:'附录',background:'背景说明',
  current_report_destination_unavailable:'当前报告尚未记录有效去向',
  all_reading_requires_accepted_work_destination:'全部阅读要求为每项纳入作品保留报告去向',
  frozen_sources_not_retained:'指定版本的来源尚未保留',current_exclusion_basis_unavailable:'排除依据尚未取得或已失效',
})
const label=(key:string)=>labels[key]||key

function WorkDisposition({work}:{work:DeclaredDispositions['works'][number]}){
  const publicUrl=(value:string)=>{try{const url=new URL(value);return ['https:','http:'].includes(url.protocol)?url.href:undefined}catch{return undefined}}
  return <section className="my-2 space-y-1 border-t border-xmgray-100 pt-2" aria-label={t('最终报告去向')}>
    <p><strong>{label(work.status)}</strong></p>
    {work.reason&&<p>{label(work.reason)}</p>}
    {work.destinations.map((destination,index)=><div key={`${destination.output_id}:${index}`}>
      <p><strong>{destination.output_id}</strong> · <span>{destination.destination==='excluded'?t('本报告未展开'):label(destination.destination)}</span></p>
      {!!destination.paragraph_ids.length&&<p>{t('报告段落')} · {destination.paragraph_ids.map(id=><code key={id} className="mr-2 break-all">{id}</code>)}</p>}
      {destination.reason&&<p>{destination.reason}</p>}
    </div>)}
    {work.scope_decisions.filter(decision=>decision.status==='excluded').map((decision,index)=><div key={`${decision.output_id}:${index}`}>
      <p>{decision.reason||label(decision.reason_code)}</p>
      {decision.basis?.map((basis,position)=><div key={`${basis.evidence_id}:${position}`} className="my-1 text-xs">
        <blockquote className="border-l-2 border-xmgray-200 pl-2">{basis.quote}</blockquote>
        <p><a href={publicUrl(basis.source_url)} target="_blank" rel="noopener noreferrer">{basis.evidence_id}</a> · {basis.start}–{basis.end}</p>
        {basis.parse_version_id&&<p>{t('来源版本')} · {basis.parse_version_id}</p>}
      </div>)}
    </div>)}
  </section>
}

function ReadingFields({row}:{row:FieldReading}){
  const gaps=[...(row.gaps||[]),...(row.reading_evidence_gaps||[])]
  return <div className="my-2 space-y-1">
    <p><strong>{row.output_id}</strong> · {row.reading_status==='pending'?t('等待阅读'):label(row.reading_status)}</p>
    {row.selection_reason&&<p>{label(row.selection_reason)}</p>}
    {row.reading_level&&<p>{label(row.reading_level)}</p>}
    {!!row.required_fields?.length&&<p>{t('本次必需字段')} · {row.required_fields.map(label).join(' / ')}</p>}
    {!!row.located_fields?.length&&<p>{t('已有来源定位')} · <span>{row.located_fields.map(label).join(' / ')}</span></p>}
    {!!row.missing_fields?.length&&<div><strong>{t('缺少的必需字段')}</strong><ul>{row.missing_fields.map(field=>{
      const reasons=new Set(gaps.filter(gap=>gap.field===field).map(gap=>gap.reason||gap.kind).filter((reason):reason is string=>!!reason))
      return <li key={field}><span>{label(field)}</span> · {reasons.size?[...reasons].map(reason=><span key={reason} className="mr-2">{label(reason)}</span>):t('未记录具体原因')}</li>
    })}</ul></div>}
    {row.supplementation&&<p>{row.supplementation.status==='pending'?t('等待定向补证'):label(row.supplementation.status)}
      {row.supplementation.status==='deferred'&&row.supplementation.reason&&<> · {label(row.supplementation.reason)}</>}</p>}
  </div>
}

export default function DeclaredReadingProgress({progress,frozen,taskStatus,dispositions}:{progress?:MemberProgress|null;frozen?:FrozenMembership;taskStatus?:string;dispositions?:DeclaredDispositions|null}){
  useLocale()
  const current=progress?.version==='adrs-declared-member-progress-v1'?progress:undefined
  if(!current&&!frozen?.members.length)return null
  const sources=new Map(current?.sources.map(source=>[source.source_id,source]))
  const works=new Map(current?.works.map(work=>[work.work_id,work]))
  const scope=frozen?.scope_id||current?.scope_id
  const validDispositions=dispositions?.policy==='adrs-declared-work-dispositions-v1'&&scope&&dispositions.scope_id===scope
    &&(!current?.scope_id||current.scope_id===scope)?dispositions:undefined
  const finalWorks=new Map(validDispositions?.works.map(work=>[work.work_id,work]))
  const byWork=new Map<string,FrozenSource[]>()
  for(const source of frozen?.members||current?.sources||[]){
    const group=byWork.get(source.work_id)
    if(group)group.push(source)
    else byWork.set(source.work_id,[source])
  }
  return <section className="my-3 space-y-2 text-sm" aria-label={t('逐篇阅读进度')}>
    <h4 className="font-semibold">{t('逐篇阅读进度')}</h4>
    <p className="text-xs text-xmgray-600">{t('按作品查看每份资料的取得情况和字段依据。全文精读与事实核验需要独立记录。')}</p>
    {taskStatus==='stale_analysis_binding'&&<p>{t('分析依据已变化，本次仅显示仍可核对的来源状态。')}</p>}
    {dispositions&&!validDispositions&&<p>{t('最终去向记录与本次资料范围不一致，需重新核对。')}</p>}
    {validDispositions&&!validDispositions.complete&&<p>{t('部分指定作品的最终去向仍未落实。')}</p>}
    {Array.from(byWork,([id,members])=>{
      const work=works.get(id)
      return <details key={id} aria-label={id} className="rounded-lg border border-xmgray-200 px-3 py-2">
        <summary className="cursor-pointer break-words"><strong>{id}</strong>{work&&<> · <span>{work.screening_status==='pending'?t('范围待核'):label(work.screening_status)}</span></>}</summary>
        <ul className="my-2 space-y-1 text-xs">{members.map(member=>{
          const source=sources.get(member.source_id)
          return <li key={member.source_id} className="break-words"><strong>{member.name}</strong> · {label(member.record_kind)} · {member.parse_version_id}
            {source&&<p>{source.full_text_available?t('已取得完整原文'):source.acquisition_status==='retained_matching_version'?t('已取得当前版本的材料'):source.acquisition_status==='not_retained'?t('尚未保留此版本的原文'):t('未记录取得状态')}</p>}
            {source?.read_gap_history?.map((gap,index)=><p key={index}>{t('读取记录')} · <span>{gap.reason?label(gap.reason):t('未记录具体原因')}</span></p>)}
          </li>
        })}</ul>
        {work?.scope_decisions?.filter(decision=>decision.status!=='accepted').map((decision,index)=><p key={index}>{decision.reason||label(decision.reason_code||'scope_not_established')}</p>)}
        {work?work.reading_progress.length?work.reading_progress.map(row=><ReadingFields key={row.output_id} row={row}/>):<p>{t('尚无字段阅读记录')}</p>:<p>{t('当前快照未记录逐篇进度')}</p>}
        {finalWorks.has(id)&&<WorkDisposition work={finalWorks.get(id)!}/>}
      </details>
    })}
  </section>
}
