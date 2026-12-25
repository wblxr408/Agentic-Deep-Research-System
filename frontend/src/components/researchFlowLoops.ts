import {t} from '../i18n'
import {asObject} from './researchExecution'
import type {SSEvent} from '../hooks/useSSE'
import type {PlanSummaryProps} from './ResearchPlanSummary'
import type {MethodUsage} from './SkillStageUsage'

export interface FlowContext {
  query?:string
  scope?:string
  topic?:string
  accountName?:string
  executionId?:string|null
  internalSources?:boolean
  methodUsage?:MethodUsage
  selectedMethods?:string[]
  checkpointSeq?:number
  budget?:{unlimited?:boolean;used_total_tokens?:number;max_total_tokens?:number|null;used_tool_calls?:number;max_tool_calls?:number|null;hard_stop_reason?:string|null;model_requests?:Array<{model?:string;agent?:string;status?:string}>}
  control?:PlanSummaryProps['control']
  audit?:Record<string,unknown>|null
  editorial?:Record<string,unknown>|null
  operationalEvents?:PlanSummaryProps['operationalEvents']
}
export interface LoopRecord {id:string;time:string;label:string;detail:string}
export interface ResearchLoop {
  id:string;title:string;from:string;to:string;condition:string;records:LoopRecord[];count?:number;active:boolean
}
const number=(value:unknown)=>typeof value==='number'&&Number.isSafeInteger(value)&&value>=0?value:undefined
const detail=(value:Record<string,unknown>)=>['message','reason','summary','status','state','phase','attempt','attempts','revision_count']
  .filter(key=>value[key]!==undefined&&value[key]!==null).map(key=>`${key}: ${String(value[key])}`).join('\n')

/** Only explicit persisted facts count as a traversed loop; condition paths stay separate. */
export function researchLoops(events:SSEvent[],context:FlowContext,status:string):ResearchLoop[] {
  const evidence:LoopRecord[]=[],replans:LoopRecord[]=[],revision:LoopRecord[]=[],recovery:LoopRecord[]=[]
  const seen=new Set<string>(),replannedVersions=new Set<string>()
  events.forEach((event,index)=>{
    const data={...asObject(event.data.metadata),...event.data},restored=asObject(data.recovery)
    const id=String(data.event_id||data.trace_id||`${event.type}:${event.timestamp||''}:${index}`)
    if(seen.has(id))return;seen.add(id)
    if(data.agent==='replan'&&['agent_start','agent_complete','agent_end'].includes(event.type)){
      replans.push({id,time:event.timestamp||'',label:t('调整计划'),detail:String(data.content||data.reason||data.message||'')})
      const version=asObject(data.plan_manifest).plan_version
      if(['agent_complete','agent_end'].includes(event.type)&&typeof version==='string')replannedVersions.add(version)
    }
    if(event.type==='iteration_decision'&&(data.reason==='specific_evidence_gap'||
      String(data.content||'')==='replan: specific_evidence_gap'))
      evidence.push({id,time:event.timestamp||'',label:t('定向补证'),detail:String(data.content||data.reason)})
    // A stage's parsing retry or report revision is not a checkpoint resume.
    if((restored.policy==='checkpoint'||['resume_checkpoint','resume_from_checkpoint'].includes(String(restored.action))||restored.status==='resumed')&&
      ['running','resolved','completed','resumed'].includes(String(restored.status||restored.state)))
      recovery.push({id,time:event.timestamp||'',label:t('分类恢复'),detail:detail(restored)})
    if(data.agent==='report'&&['running','resolved','completed'].includes(String(restored.status))&&
      (restored.policy==='report_revision'||String(restored.message||restored.action||'').includes('修订')))
      revision.push({id:`revision:${id}`,time:event.timestamp||'',label:t('报告修订与复核'),detail:detail(restored)})
    if(data.report_revision||data.reader_revision){const value=asObject(data.report_revision||data.reader_revision)
      if(['revised','applied','completed','reaudited'].includes(String(value.status)))revision.push({id,time:event.timestamp||'',label:t('报告修订与复核'),detail:detail(value)})}
  })
  const control=context.control,count=number(control?.revision_count)??(replannedVersions.size||undefined)
  if((number(control?.revision_count)||0)>0)replans.push({id:'iteration-control',time:'',label:t('迭代控制'),detail:detail(asObject(control))})
  const audit=asObject(context.audit),attempt=asObject(audit.revision_attempt),reader=asObject(audit.reader_quality)
  for(const [id,value] of [['claim-revision',attempt],['reader-revision',asObject(reader.revision_attempt)]] as const){
    if(['revised','applied','completed','reaudited'].includes(String(value.status)))
      revision.push({id,time:String(value.completed_at||value.at||''),label:t('报告修订与复核'),detail:detail(value)})
  }
  for(const [index,event] of (context.operationalEvents||[]).entries()){
    if(['resumed','recovered','recovery_resolved'].includes(event.effect))
      recovery.push({id:`operational:${index}`,time:event.at,label:t('检查点恢复'),detail:event.message})
  }
  // A start without a matching completion is current only while the root is active.
  const current=[...events].reverse().find(event=>['agent_start','agent_complete','agent_end','agent_error'].includes(event.type))
  const running=status==='running'
  const latestRecovery=[...events].reverse().find(event=>Object.keys(asObject(event.data.recovery)).length)
  const latestRecoveryRoleEvent=latestRecovery&&[...events].reverse().find(event=>event.data.agent===latestRecovery.data.agent&&
    ['agent_start','agent_complete','agent_end','agent_error','state_update'].includes(event.type))
  const recoveryActive=running&&latestRecovery===latestRecoveryRoleEvent&&asObject(latestRecovery?.data.recovery).status==='running'
  const reportRecovery=latestRecovery?.data.agent==='report'?asObject(latestRecovery.data.recovery):{}
  const revisionActive=recoveryActive&&(reportRecovery.policy==='report_revision'||String(reportRecovery.message||reportRecovery.action||'').includes('修订'))
  return [
    {id:'evidence',title:t('定向补证'),from:'reflection',to:'tools',condition:t('核对发现具体证据缺口，补读后重新分析。'),records:evidence,active:running&&control?.action==='replan'},
    {id:'replan',title:t('重规划回路'),from:'reflection',to:'planner',condition:t('依据迭代控制调整计划，沿新依赖继续取证。'),records:replans,count:count&&count>0?count:undefined,active:running&&current?.type==='agent_start'&&current.data.agent==='replan'},
    {id:'revision',title:t('报告修订与复核'),from:'report',to:'report',condition:t('正文或读者审核提出定位问题，修订后重新核对。'),records:revision,active:revisionActive},
    {id:'recovery',title:t('检查点接续'),from:'$recovery',to:'$checkpoint',condition:t('可恢复中断保存结果，按原检查点接续原执行阶段。'),records:recovery,active:recoveryActive&&recovery.some(record=>record.id===String(latestRecovery?.data.event_id||latestRecovery?.data.trace_id))}
  ]
}

export interface FlowSystemNode {id:string;title:string;value:string;icon:string;items:Array<{label:string;value:string}>;x:number;y:number;width:number}
export function flowSystemNodes(context:FlowContext,events:SSEvent[],plan:PlanSummaryProps['plan'],connection:string|undefined,status:string,recordY:number):FlowSystemNode[] {
  const unknown=t('未记录'),budget=context.budget||{},format=(v:number|null|undefined)=>v==null?unknown:v.toLocaleString()
  const limit=(v:number|null|undefined)=>budget.unlimited?t('无上限'):format(v)
  const selected=context.selectedMethods?.length
  const sent=new Set((context.methodUsage?.stages||[]).flatMap(stage=>stage.entries.filter(entry=>entry.usage==='sent').map(entry=>entry.skill_id)))
  const recordedModels=[...new Set((budget.model_requests||[]).filter(request=>request.status==='settled'&&typeof request.model==='string').map(request=>request.model!))]
  const eventModel=[...events].reverse().map(event=>({...asObject(event.data.metadata),...event.data})).find(data=>typeof data.model==='string')?.model
  const model=recordedModels.length?recordedModels.join(' · '):typeof eventModel==='string'?eventModel:undefined
  const sequences=events.filter(event=>event.type==='state_update').map(event=>number(event.data.checkpoint_seq)).filter((value):value is number=>value!==undefined)
  const checkpoint=context.checkpointSeq===undefined&&!sequences.length?undefined:Math.max(context.checkpointSeq||0,...sequences)
  return [
    {id:'$scope',title:t('研究范围'),value:context.scope||context.topic||t('本次研究'),icon:'target',x:280,y:88,width:300,items:[
      ...(context.scope?[{label:t('研究对象'),value:context.scope}]:[]),
      ...(context.topic&&context.topic!==context.scope?[{label:t('研究主题'),value:context.topic}]:[]),
      {label:t('当前执行'),value:context.executionId||unknown},
    ]},
    {id:'$skills',title:t('阶段 Skill'),value:sent.size?t('已发送 {0} 项方法',sent.size):selected===undefined?unknown:t('已选择 {0} 项方法',selected),icon:'layers',x:660,y:88,width:300,items:[{label:t('已选方法'),value:selected===undefined?unknown:String(selected)},{label:t('已发送方法'),value:context.methodUsage?.availability==='legacy_unknown'?unknown:String(sent.size)}]},
    {id:'$model',title:t('模型路由'),value:typeof model==='string'?model:t('本次任务绑定'),icon:'settings',x:1040,y:88,width:300,items:[{label:t('模型名称'),value:typeof model==='string'?model:unknown},{label:t('绑定范围'),value:t('沿当前研究的冻结配置')}]},
    {id:'$budget',title:t('原预算与用量'),value:`${format(budget.used_total_tokens)} / ${limit(budget.max_total_tokens)} Token`,icon:'target',x:1420,y:88,width:340,items:[{label:'Token',value:`${format(budget.used_total_tokens)} / ${limit(budget.max_total_tokens)}`},{label:t('工具请求'),value:`${format(budget.used_tool_calls)} / ${limit(budget.max_tool_calls)}`},...(budget.hard_stop_reason?[{label:t('停止原因'),value:budget.hard_stop_reason}]:[])]},
    {id:'$checkpoint',title:t('阶段检查点'),value:checkpoint===undefined?unknown:t('已保存检查点 {0}',checkpoint),icon:'database',x:280,y:recordY,width:300,items:[{label:t('检查点序号'),value:checkpoint===undefined?unknown:String(checkpoint)},{label:t('当前计划'),value:plan?.plan_version||unknown}]},
    {id:'$events',title:'SSE '+t('事件'),value:['running','pending'].includes(status)?connection==='connected'?t('实时连接'):t('连接中'):t('保留执行记录'),icon:'source',x:660,y:recordY,width:300,items:[{label:t('当前执行事件'),value:String(events.length)},{label:t('推送连接'),value:connection||unknown}]},
    {id:'$recovery',title:t('分类恢复'),value:t('按原检查点接续'),icon:'target',x:1040,y:recordY,width:300,items:[{label:t('运行通知'),value:String(context.operationalEvents?.length||0)},{label:t('恢复边界'),value:t('保留原研究、来源与已用额度')}]},
    {id:'$delivery',title:t('交付与记录'),value:status==='completed'?t('研究已完成'):t('跟随实际执行状态'),icon:'database',x:1420,y:recordY,width:340,items:[{label:t('任务状态'),value:status},{label:t('计划修订'),value:plan?.revision===undefined?unknown:String(plan.revision)}]}
  ]
}
