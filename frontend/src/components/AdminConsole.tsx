import {useMemo,useState} from 'react'
import type {ReactNode} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {t,useLocale,localeCode} from '../i18n'
import {AdminAccounts} from './AccountPanel'
import type {Account} from './AuthGate'
import {Icon,Modal,StatusPill,TraceLoader} from './Interface'
import {phaseName} from './researchExecution'
import {amount,compact,percent,duration,usd,Card,Metric,Ring,Meter,Bars,Trend,GroupTable} from './AdminCharts'
import type {Analytics,TaskPage,TaskDetail} from './adminAnalyticsTypes'
import KombaiDocument,{bindAction,setCopy,translateCopy} from './KombaiDocument'
import '../admin-console.css'

type View='overview'|'tasks'|'usage'|'models'|'quality'|'users'|'documents'|'methods'|'accounts'
const sections:Array<{id:View;label:string;icon:string}>=[
 {id:'overview',label:'运营总览',icon:'layers'},{id:'tasks',label:'任务运行',icon:'network'},
 {id:'usage',label:'Token 与费用',icon:'chart'},{id:'models',label:'模型与工具',icon:'settings'},
 {id:'quality',label:'质量与循环',icon:'target'},{id:'users',label:'用户与活跃',icon:'book'},
 {id:'documents',label:'资料与知识库',icon:'database'},{id:'methods',label:'Skill 与模板',icon:'source'},
 {id:'accounts',label:'账号管理',icon:'settings'}]
const labels:Record<string,string>={passed:'通过',needs_revision:'待修订',incomplete:'不完整',unrecorded:'未记录',
 pending:'等待',running:'进行中',completed:'完成',paused:'已暂停',failed:'失败',canceled:'已取消',
 revision:'报告修订',replan:'重规划',evidence:'定向补证',checkpoint:'检查点接续',stage_retry:'阶段重试',
 supported_report:'审核通过的报告',saved_draft:'已保存草稿',incomplete_response:'不完整响应',
 settled:'已结算',inflight:'在途',unknown:'未知',blocked_before_dispatch:'派发前阻止',
 sent:'已发送',waiting:'待发送',not_sent:'未发送',legacy_unknown:'历史记录未保存',
 delivery_unknown:'发送结果待确认',no_model_content:'无需文字模型',tool_policy_applied:'工具规则已应用',
 vision:'视觉解析',cleaning:'文字清理',semantic_comparison:'语义比较',entity_extraction:'实体提取',image_embedding:'图像编码',
 manual:'手动资料',upload:'上传文件',web:'网络来源',pdf:'PDF',retained:'已保留',active:'已启用',tombstone:'已删除',
 analyst:'分析',analysis:'分析',planner:'规划',report:'报告',audit:'审核',render:'绘图',reflection:'来源核对',
 search:'搜索',browser:'网页读取',rag:'资料检索',pending_approval:'等待确认',
 analysis_paused:'分析暂停',report_paused:'报告暂停',audit_paused:'审核暂停',budget_exhausted:'额度耗尽',terminal_failed:'执行失败',
 upstream_error:'上游服务错误',network:'网络连接',rate_limited:'请求限流',model_time_reservation_exhausted:'模型时间份额不足',
 timeout:'调用超时',domain_blocked:'来源域名受限',tool_call_limit:'工具次数已达上限',auth_required:'需要来源认证',
 workflow_error:'流程执行错误',execution_deadline_expired:'研究期限已到',final_audit_budget_exhausted:'最终审核额度不足',
 research_response_contract_error:'研究响应结构异常',access_denied:'来源访问被拒绝',budget_exceeded:'阶段额度不足',temporary_db:'数据库暂时不可用',
 token_budget_exhausted:'Token 额度耗尽',user_paused:'用户暂停',execution_interrupted:'执行中断',
 agent_start:'阶段开始',agent_complete:'阶段结束',agent_end:'阶段结束',state_update:'状态更新',iteration_decision:'迭代决策',
 resolved:'已解决',round_limit:'本轮次数用尽',no_progress:'未见有效推进',correction_contract_invalid:'修订响应结构异常',ValueError:'输入或结果校验异常'}
const label=(value:string)=>t(labels[value]||value)
const stageLabel=(value:string)=>value.includes(':')||value==='post_reading_synthesis'?phaseName(value):label(value)
const today=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date())
const earlier=(day:string,days:number)=>{const date=new Date(`${day}T12:00:00Z`);date.setUTCDate(date.getUTCDate()-days);return date.toISOString().slice(0,10)}
const rate=(n:number,d:number)=>d?n/d*100:null
const dateText=(value:string)=>new Date(value.endsWith('Z')||/[+-]\d\d:\d\d$/.test(value)?value:`${value}Z`).toLocaleString(localeCode(),{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'})

function updateHalyardBars(card:Element|undefined, values:Analytics['trend'], series:(row:Analytics['trend'][number])=>readonly number[]) {
 if(!card)return
 const bars=[...card.querySelectorAll('.bars .bar')], ticks=[...card.querySelectorAll('.xaxis span')]
 const displayed=values.slice(-bars.length)
 const last=displayed.length-1
 const scale=Math.max(1,...displayed.map(point=>series(point).reduce((sum,value)=>sum+value,0)))
 card.querySelectorAll('.gl-label').forEach((node,index,all)=>setCopy(node,String(Math.round(scale*(1-index/Math.max(1,all.length-1))))))
 const offset=bars.length-displayed.length
 for(const [index,bar] of bars.entries()){
  const point=displayed[index-offset]
  const heights=point?series(point):[]
  const segments=[...bar.querySelectorAll<HTMLElement>('.seg')].reverse()
  for(const [segmentIndex,segment] of segments.entries()) segment.style.height=`${(heights[segmentIndex]||0)/scale*100}%`
  if(point)bar.setAttribute('title',`${point.date} · ${heights.join(' / ')}`)
  else bar.removeAttribute('title')
  const dataIndex=index-offset
  const showDate=point&&(dataIndex===0||dataIndex===last||dataIndex%Math.max(2,Math.ceil(displayed.length/5))===0)
  setCopy(ticks[index],showDate?point.date.slice(5):'')
 }
}

async function read<T>(path:string,signal?:AbortSignal):Promise<T>{
 const response=await fetch(`/api/v1/admin/analytics${path}`,{signal})
 if(!response.ok){
  await response.json().catch(()=>({}))
  throw new Error(response.status===403?t('需要管理员权限'):response.status===422?t('请检查日期范围和筛选条件'):response.status===404?t('统计记录不存在'):t('统计读取失败，请重试'))
 }
 return response.json() as Promise<T>
}

function Detail({id,onClose,ownerId}:{id:string|null;onClose:()=>void;ownerId:string}){
 const value=useQuery<TaskDetail>({queryKey:['admin-task-detail',id],queryFn:({signal})=>read(`/tasks/${id}`,signal),enabled:!!id})
 const detail=value.data,task=detail?.task
 return <Modal open={!!id} onClose={onClose} title={t('任务运行明细')} wide>
  {value.isPending&&<p role="status"><TraceLoader/>{t('正在读取运行记录')}</p>}
  {value.error&&<p role="alert">{value.error.message}<button type="button" onClick={()=>void value.refetch()}>{t('重试')}</button></p>}
  {task&&<div className="admin-detail"><div className="admin-detail-head"><code>{task.id}</code><StatusPill status={task.status}/></div>
   <div className="admin-detail-metrics"><Metric label={t('累计 Token')} value={amount(task.used_tokens)}/><Metric label={t('工具请求')} value={amount(task.used_tools)}/><Metric label={t('阶段检查点')} value={amount(task.checkpoint_seq)}/><Metric label={t('累计运行时间')} value={duration(task.elapsed_seconds)}/></div>
   <dl><div><dt>{t('用户')}</dt><dd>{task.username}</dd></div><div><dt>{t('当前阶段')}</dt><dd>{stageLabel(task.current_stage)}</dd></div><div><dt>{t('当前执行')}</dt><dd><code>{task.execution_id||t('未记录')}</code></dd></div><div><dt>{t('停止原因')}</dt><dd>{task.stop_reason?label(task.stop_reason):'—'}</dd></div></dl>
   <h3>{t('审核与回路')}</h3><div className="admin-detail-gates"><span>{t('事实核对')} · {label(task.audit_status)}</span><span>{t('读者审核')} · {label(task.reader_status)}</span><span>{t('页面审核')} · {label(task.surface_status)}</span></div>
   <p className="admin-caption">{t('显示保留的触发和结果记录；历史运行状态属于当时记录。')}</p>
   <div className="admin-event-list">{detail!.loops.map(event=><div key={event.id}><span className="admin-event-dot"/><div><strong>{label(event.kind)}</strong><small>{stageLabel(event.stage)} · {event.at?dateText(event.at):t('时间未记录')}</small></div><span>{event.attempt?t('第 {0} 次',event.attempt):label(event.event_type)}</span><span>{event.status?label(event.status):''}</span></div>)}{!detail!.loops.length&&<p className="admin-empty">{t('这个任务暂无保留回路记录')}</p>}</div>
   <h3>{t('保存的报告版本')}</h3><div className="admin-version-list">{detail!.report_versions.map(version=><span key={version.sequence}><b>v{version.sequence}</b>{label(version.status)}<small>{dateText(version.created_at)}</small></span>)}{!detail!.report_versions.length&&<p>{t('未记录')}</p>}</div>
   <p className="admin-caption">{t('新增与修复问题：未记录可比的问题身份历史。')}</p>
   {task.owner_id===ownerId&&<a className="admin-owned-task-link" href={`?view=research&session=${encodeURIComponent(task.id)}`} target="_blank" rel="noopener noreferrer">{t('打开研究工作流')} <Icon name="external" size={14}/></a>}
  </div>}
 </Modal>
}

function TaskTable({params,onOpen,status,onStatus}:{params:string;onOpen:(id:string)=>void;status:string;onStatus:(value:string)=>void}){
 const [page,setPage]=useState(0)
 const result=useQuery<TaskPage>({queryKey:['admin-tasks',params,status,page],queryFn:({signal})=>read(`/tasks?${params}&limit=12&offset=${page*12}${status?`&status=${status}`:''}`,signal)})
 return <Card title={t('研究任务')} kicker={t('按研究根计数，同根接续不新增任务')} icon="network" className="admin-full">
  <div className="admin-table-tools"><label>{t('状态')}<select aria-label={t('任务状态筛选')} value={status} onChange={event=>{onStatus(event.target.value);setPage(0)}}><option value="">{t('全部状态')}</option>{['pending','running','completed','paused','failed','canceled'].map(key=><option key={key} value={key}>{label(key)}</option>)}</select></label><span>{t('{0} 项任务',result.data?.total??'—')}</span></div>
  {result.isPending?<p className="admin-empty" role="status"><TraceLoader/>{t('正在读取运行记录')}</p>:result.error?<p role="alert">{result.error.message}<button type="button" onClick={()=>void result.refetch()}>{t('重试')}</button></p>:<><div className="admin-table-scroll"><table className="admin-table"><thead><tr><th>{t('任务')}</th><th>{t('用户')}</th><th>{t('状态')}</th><th>{t('当前阶段')}</th><th>Token</th><th>{t('运行时间')}</th><th>{t('修订触发')}</th><th>{t('创建时间')}</th></tr></thead><tbody>{result.data?.items.map(task=><tr key={task.id}><td><button type="button" className="admin-table-link" onClick={()=>onOpen(task.id)} aria-label={t('查看任务 {0}',task.id)}><code>{task.id.slice(0,8)}</code><Icon name="external" size={13}/></button></td><td>{task.username||'—'}</td><td><StatusPill status={task.status}/></td><td>{stageLabel(task.current_stage)}</td><td>{compact(task.used_tokens)}<small>/ {compact(task.max_tokens)}</small></td><td>{duration(task.elapsed_seconds)}</td><td>{amount(task.revision_events)}</td><td>{dateText(task.created_at)}</td></tr>)}</tbody></table></div>{!result.data?.items.length&&<p className="admin-empty">{t('这个范围内暂无记录')}</p>}</>}
  <div className="admin-pagination"><button type="button" disabled={page===0||result.isFetching} onClick={()=>setPage(value=>value-1)}>{t('上一页')}</button><span>{page+1}</span><button type="button" disabled={!result.data||(page+1)*12>=result.data.total||result.isFetching} onClick={()=>setPage(value=>value+1)}>{t('下一页')}</button></div>
 </Card>
}

function Quality({data}:{data:Analytics}){
 const q=data.quality
 return <><div className="admin-stat-row admin-full"><Metric label={t('必核判断')} value={amount(q.required_claims)}/><Metric label={t('已有依据')} value={amount(q.supported_claims)} note={percent(q.support_rate)}/><Metric label={t('范围豁免')} value={amount(q.exempt_claims)}/><Metric label={t('反复修订任务')} value={amount(q.repeated_revision_tasks)}/></div>
  {([['audit','事实核对'],['reader','读者审核'],['surface','页面审核']] as const).map(([key,title])=><Card key={key} title={t(title)} icon="target" tone={key==='reader'?'green':'blue'}><Bars values={q[key]} labelFor={label}/></Card>)}
  <Card title={t('循环触发记录')} icon="network" className="admin-span-2"><Bars values={{revision:q.revision_events,replan:q.replan_events,evidence:q.evidence_events,checkpoint:q.recovery_events,stage_retry:q.structure_retry_events}} labelFor={label}/></Card>
  <Card title={t('审核记录覆盖')} icon="source" tone="green"><Metric label={t('已有审核的任务')} value={`${q.audited_tasks} / ${data.overview.tasks}`}/><p className="admin-caption">{t('首轮通过率、新增与修复问题数，等待可比的历史记录。')}</p></Card>
  <Card title={t('审核规则版本')} icon="book" className="admin-full"><Bars values={q.contracts}/><p className="admin-caption">{t('不同规则版本分开查看；审核通过率不等同于人工确认的正确率。')}</p></Card>
 </>
}

export default function AdminConsole({account}:{account:Account}){
 useLocale()
 const client=useQueryClient()
 const initial=useMemo(()=>{const params=new URLSearchParams(window.location.search);const tab=params.get('adminTab');return sections.some(section=>section.id===tab)?tab as View:'overview'},[])
 const [view,setView]=useState<View>(initial),[period,setPeriod]=useState('7'),[start,setStart]=useState(()=>earlier(today(),6)),[end,setEnd]=useState(today)
 const [owner,setOwner]=useState(''),[model,setModel]=useState(''),[stage,setStage]=useState(''),[status,setStatus]=useState(''),[detail,setDetail]=useState<string|null>(null)
 const [trendField,setTrendField]=useState<'tasks'|'tokens'|'known_cost_usd'>('tasks')
 const params=useMemo(()=>new URLSearchParams({start,end,...(owner?{owner_id:owner}:{})}).toString(),[start,end,owner])
 const callParams=useMemo(()=>params+(model?`&model=${encodeURIComponent(model)}`:'')+(stage?`&stage=${encodeURIComponent(stage)}`:''),[params,model,stage])
 const query=useQuery<Analytics>({queryKey:['admin-analytics',account.id,callParams],queryFn:({signal})=>read(`?${callParams}`,signal),staleTime:30_000})
 const data=query.data,overview=data?.overview,q=data?.quality
 const refresh=async()=>{await Promise.all([query.refetch(),client.invalidateQueries({queryKey:['admin-tasks']}),client.invalidateQueries({queryKey:['admin-task-detail']})])}
 const navigate=(next:View)=>{setView(next);const url=new URL(window.location.href);url.searchParams.set('adminTab',next);window.history.replaceState(null,'',url)}
 const choosePeriod=(value:string)=>{setPeriod(value);if(value!=='custom'){setEnd(today());setStart(earlier(today(),Number(value)-1))}}
 const chooseDay=(day:string)=>{setPeriod('custom');setStart(day);setEnd(day);navigate('tasks')}
 const taskStatus=(value:string)=>{setStatus(value);navigate('tasks')}
 const download=()=>{if(!data)return;const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));const anchor=document.createElement('a');anchor.href=url;anchor.download=`adrs-admin-${start}-${end}.json`;anchor.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
 const totalBudget=overview?.token_allowance||0,readerKnown=q?Object.entries(q.reader).filter(([key])=>key!=='unrecorded').reduce((n,[,v])=>n+v,0):0
 const tab=sections.find(section=>section.id===view)!
 const [filtersOpen,setFiltersOpen]=useState(false)
 const fullTools=new URLSearchParams(window.location.search).get('tools')==='admin'
 if(!fullTools&&view==='overview')return <>
  <KombaiDocument name="halyard" title={`${t('研究控制台')} · Halyard`} bind={(doc,first)=>{
   const find=(selector:string)=>doc.querySelector(selector)
   if(first){
    const sidebar=find('aside.side')
    const links=[...doc.querySelectorAll('aside .nav-link')]
    const member=links.find(node=>node.textContent?.trim()==='Members')
    const methods=links.find(node=>node.textContent?.trim()==='Automations')||links.find(node=>node.textContent?.trim()==='Skills')
    sidebar?.replaceChildren(...[member,methods].filter((node):node is Element=>Boolean(node)))
    bindAction(member,()=>navigate('accounts'),t('账号管理'))
    bindAction(methods,()=>navigate('methods'),t('研究方法与模板'))
    translateCopy(doc,{Analytics:t('研究控制台'),'Group by':t('按天统计'),'Active users':t('研究任务趋势'),'All messages':t('调用趋势'),'unique users':t('项研究'),messages:t('次调用'),Threads:t('模型调用'),Agents:t('工具调用')})
    const titles=doc.querySelectorAll('.card-title .info')
    titles[0]?.setAttribute('title',t('按研究创建日期归组'));titles[1]?.setAttribute('title',t('按调用记录日期归组'))
    const tabs:View[]=['overview','users','tasks','models','documents','quality','usage']
    doc.querySelectorAll('.tabs button').forEach((node,index)=>{const target=tabs[index];const label=sections.find(item=>item.id===target)?.label;if(label)bindAction(node,()=>navigate(target),t(label))})
    find('.controls > button')?.remove()
    const range=find('.ctl-right button:last-child')
    if(range){const time=doc.createElement('span');time.className='ctl-label';time.dataset.range='true';range.replaceWith(time)}
   }
   setCopy(find('.page-head .sub'),query.isPending?t('正在读取统计'):query.error?query.error.message:t('ADRS 任务与模型调用 · 北京时间'))
   bindAction(find('.page-head button'),download,t('导出当前统计'))
   const exportButton=doc.querySelector<HTMLButtonElement>('.page-head button');if(exportButton)exportButton.disabled=!data
   bindAction(find('.ctl-right button'),()=>setFiltersOpen(true),t('统计筛选'))
   setCopy(find('[data-range]'),`${start} — ${end}`)
   const metrics=[overview?.research_active_users,overview?.tasks,data?.usage.model_calls,data?.documents.total]
   doc.querySelectorAll('.kpi').forEach((item,index)=>{setCopy(item.querySelector('.kpi-label'),[t('活跃研究者'),t('研究任务'),t('模型调用'),t('新增资料')][index]);setCopy(item.querySelector('.kpi-value'),metrics[index]===undefined?'—':amount(metrics[index]!))})
   const cards=[...doc.querySelectorAll('section.card')]
   setCopy(cards[0]?.querySelector('.card-sub b'),overview?amount(overview.tasks):'—')
   setCopy(cards[1]?.querySelector('.card-sub b'),data?amount(data.usage.model_calls+data.usage.tool_calls):'—')
   updateHalyardBars(cards[0],data?.trend||[],point=>[point.tasks])
   updateHalyardBars(cards[1],data?.trend||[],point=>[point.model_calls,point.tool_calls])
  }}/>
  <Modal open={filtersOpen} onClose={()=>setFiltersOpen(false)} title={t('统计筛选')} wide>
   <div className="collection-dialog collection-form">
    <div className="admin-periods">{[['7','近 7 天'],['30','近 30 天'],['90','近 90 天']].map(([key,label])=><button className="btn-secondary" key={key} type="button" aria-pressed={period===key} onClick={()=>choosePeriod(key)}>{t(label)}</button>)}</div>
    <div className="collection-columns"><label className="collection-field">{t('起始日期')}<input type="date" value={start} max={end} onChange={event=>{if(event.target.value){setStart(event.target.value);setPeriod('custom')}}}/></label>
     <label className="collection-field">{t('结束日期')}<input type="date" value={end} min={start} onChange={event=>{if(event.target.value){setEnd(event.target.value);setPeriod('custom')}}}/></label></div>
    <label className="collection-field">{t('用户')}<select value={owner} onChange={event=>setOwner(event.target.value)}><option value="">{t('全部用户')}</option>{data?.filters.owners.map(item=><option key={item.id} value={item.id}>{item.username}</option>)}</select></label>
    <label className="collection-field">{t('模型')}<select value={model} onChange={event=>setModel(event.target.value)}><option value="">{t('全部模型')}</option>{data?.filters.models.map(name=><option key={name}>{name}</option>)}</select></label>
    <label className="collection-field">{t('阶段')}<select value={stage} onChange={event=>setStage(event.target.value)}><option value="">{t('全部阶段')}</option>{data?.filters.stages.map(name=><option key={name} value={name}>{stageLabel(name)}</option>)}</select></label>
    <button className="btn-primary" type="button" onClick={()=>setFiltersOpen(false)}>{t('查看筛选结果')}</button>
   </div>
  </Modal>
 </>
 let contents:ReactNode=null
 if(data&&overview&&q){
  if(view==='overview')contents=<div className="admin-overview-layout"><div className="admin-room-grid">
   <Card title={t('研究任务')} kicker={t('从问题到交付')} icon="network" className="admin-primary-card" action={<button type="button" className="admin-tactile-icon" onClick={()=>navigate('tasks')} aria-label={t('查看研究任务')}><Icon name="network" size={23}/></button>}>
    <div className="admin-primary-number"><strong>{amount(overview.tasks)}</strong><span>{t('项研究')}</span></div><p className="admin-caption">{start} — {end}</p>
    <div className="admin-primary-bottom"><Metric label={t('正在运行')} value={amount(overview.running)} unit={t('项')}/><div><Meter label={t('已完成')} value={overview.completed} total={overview.tasks}/><Meter label={t('已暂停')} value={overview.paused} total={overview.tasks} tone="green"/></div></div>
   </Card>
   <Card title={t('活跃研究者')} tone="green" icon="book" className="admin-small-card" action={<button type="button" className="admin-tactile-icon" onClick={()=>navigate('users')} aria-label={t('查看活跃用户')}><Icon name="book" size={20}/></button>}><Metric label={t('实际创建研究或调用')} value={amount(overview.research_active_users)} unit={t('人')}/></Card>
   <Card title={t('模型调用')} tone="blue" icon="settings" className="admin-small-card" action={<button type="button" className="admin-tactile-icon" onClick={()=>navigate('models')} aria-label={t('查看模型调用')}><Icon name="settings" size={20}/></button>}><Metric label={t('窗口内保留收据')} value={compact(data.usage.model_calls)} unit={t('次')}/></Card>
   <Card title={t('质量与循环')} kicker={t('每一次修订，都有迹可循')} tone="green" icon="target" className="admin-quality-card" action={<button type="button" className="admin-tactile-icon" onClick={()=>navigate('quality')} aria-label={t('查看质量与循环')}><Icon name="target" size={21}/></button>}>
    <div className="admin-quality-numbers"><Metric label={t('必核判断已有依据')} value={percent(q.support_rate)}/><Metric label={t('反复修订任务')} value={amount(q.repeated_revision_tasks)}/></div><Meter label={t('读者审核通过')} value={q.reader.passed||0} total={readerKnown} tone="green"/>
   </Card>
   <Card title={t('资料库')} icon="database" className="admin-small-card" action={<button type="button" className="admin-tactile-icon" onClick={()=>navigate('documents')} aria-label={t('查看资料统计')}><Icon name="database" size={20}/></button>}><Metric label={t('窗口内新增资料')} value={compact(data.documents.total)} unit={t('份')}/></Card>
   <Card title={t('研究方法')} icon="layers" className="admin-small-card" action={<button type="button" className="admin-tactile-icon" onClick={()=>navigate('methods')} aria-label={t('查看研究方法')}><Icon name="layers" size={20}/></button>}><Metric label={t('当前启用 Skill')} value={amount(data.methods.enabled_skills)} unit={t('项')}/></Card>
   <Card title={t('快速查看')} className="admin-shortcuts" kicker={t('把注意力放在需要处理的地方')}><div>{[{title:'暂停任务',icon:'pause',action:()=>taskStatus('paused')},{title:'费用明细',icon:'chart',action:()=>navigate('usage')},{title:'审核回路',icon:'target',action:()=>navigate('quality')}].map(item=><button type="button" key={item.title} onClick={item.action}><Icon name={item.icon} size={23}/><span>{t(item.title)}</span></button>)}</div></Card>
   <Card title={t('研究趋势')} kicker={t('任务按创建日期归组')} className="admin-trend-card" icon="chart"><Trend data={data.trend} label={t('新建研究')} onDay={chooseDay}/></Card>
  </div><aside className="admin-instrument-column"><Card title={t('运行仪表')} icon="chart" className="admin-instruments"><div className="admin-ring-grid">
   <Ring label={t('任务完成率')} value={overview.completion_rate} note={`${overview.completed} / ${overview.tasks}`}/>
   <Ring label={t('累计 Token 使用')} value={rate(overview.used_tokens,totalBudget)} display={compact(overview.used_tokens)} tone="blue" note={`/ ${compact(totalBudget)} Token`}/>
   <Ring label={t('读者审核通过')} value={rate(q.reader.passed||0,readerKnown)} tone="green" note={`${q.reader.passed||0} / ${readerKnown}`}/>
   <Ring label={t('已知计价覆盖')} value={data.coverage.cost_known_rate} tone="green" note={`${data.usage.costed_calls} / ${data.usage.observed_closed_calls}`}/>
  </div></Card><Card title={t('当前观察')} tone="green" icon="check" className="admin-watch"><div className="admin-checklist">
   <button type="button" onClick={()=>taskStatus('running')}><span className="admin-mini-icon"><Icon name="play"/></span><span><strong>{t('任务运行')}</strong><small>{t('{0} 项运行中',overview.running)}</small></span><b>{overview.running}</b></button>
   <button type="button" onClick={()=>taskStatus('paused')}><span className="admin-mini-icon"><Icon name="pause"/></span><span><strong>{t('待继续任务')}</strong><small>{t('{0} 项已暂停',overview.paused)}</small></span><b>{overview.paused}</b></button>
   <button type="button" onClick={()=>navigate('usage')}><span className="admin-mini-icon"><Icon name="chart"/></span><span><strong>{t('已知费用小计')}</strong><small>{t('按保留调用收据')}</small></span><b>{usd(data.usage.known_cost_usd)}</b></button>
  </div></Card><p className="admin-column-note">{t('观察当前记录，理解每一次推进。')}</p></aside></div>
  if(view==='tasks')contents=<div className="admin-detail-grid"><div className="admin-stat-row admin-full"><Metric label={t('运行中')} value={overview.running}/><Metric label={t('已暂停')} value={overview.paused}/><Metric label={t('长时间未推进')} value={overview.stalled_tasks} note={t('运行中且超过 15 分钟无心跳')}/><Metric label={t('累计运行时间')} value={duration(overview.elapsed_seconds)}/></div><Card title={t('任务状态分布')}><Bars values={data.statuses} labelFor={label} onSelect={taskStatus}/></Card><Card title={t('当前阶段分布')} tone="green"><Bars values={data.stages} labelFor={stageLabel}/></Card><Card title={t('停止原因')} tone="blue"><Bars values={data.stop_reasons} labelFor={label}/></Card><TaskTable key={`${params}:${status}`} params={params} onOpen={setDetail} status={status} onStatus={setStatus}/></div>
  if(view==='usage')contents=<div className="admin-detail-grid"><div className="admin-stat-row admin-full"><Metric label={t('研究根累计 Token')} value={compact(overview.used_tokens)}/><Metric label={t('窗口内调用 Token')} value={compact(data.usage.settled_tokens)}/><Metric label={t('在途预占 Token')} value={compact(data.usage.reserved_tokens)}/><Metric label={t('已知费用小计')} value={usd(data.usage.known_cost_usd)}/></div>
   <Card title={t('消耗趋势')} className="admin-span-2" action={<div className="admin-small-segment">{(['tokens','known_cost_usd'] as const).map(field=><button type="button" key={field} aria-pressed={trendField===field} onClick={()=>setTrendField(field)}>{field==='tokens'?'Token':t('费用')}</button>)}</div>}><Trend data={data.trend} field={trendField==='known_cost_usd'?'known_cost_usd':'tokens'} label={trendField==='known_cost_usd'?t('已知费用'):t('调用 Token')} onDay={chooseDay}/></Card>
   <Card title={t('计量覆盖')} tone="green"><Meter label={t('已知费用的调用')} value={data.usage.costed_calls} total={data.usage.observed_closed_calls} tone="green"/><Metric label={t('费用未知调用')} value={data.usage.unknown_cost_calls}/><Metric label={t('估算 Token 调用')} value={data.usage.estimated_calls}/></Card>
   <Card title={t('按模型拆分')} className="admin-full"><GroupTable rows={data.models} label={t('模型')} onSelect={setModel}/></Card><Card title={t('按阶段拆分')} className="admin-full"><GroupTable rows={data.model_stages} label={t('阶段')} onSelect={setStage}/></Card>
   <Card title={t('供应商缓存记录')} className="admin-full" tone="blue"><div className="admin-stat-row"><Metric label={t('缓存读取 Token')} value={compact(data.usage.cache_read_tokens)}/><Metric label={t('缓存写入 Token')} value={compact(data.usage.cache_write_tokens)}/><Metric label={t('完整输入拆分收据')} value={data.usage.cache_observed_calls}/></div><p className="admin-caption">{t('缓存用量来自供应商回执；应用结果复用不折算为节省费用。')}</p></Card>
  </div>
  if(view==='models')contents=<div className="admin-detail-grid"><Card title={t('模型调用分布')}><Bars values={Object.fromEntries(data.models.map(row=>[row.name,row.calls]))} onSelect={setModel}/></Card><Card title={t('请求状态')} tone="green"><Bars values={data.model_statuses} labelFor={label}/></Card><Card title={t('工具错误类别')} tone="blue"><Bars values={data.tool_errors} labelFor={label}/></Card><Card title={t('模型运行明细')} className="admin-full"><GroupTable rows={data.models} label={t('模型')} onSelect={setModel}/></Card><Card title={t('供应商')} className="admin-full"><GroupTable rows={data.providers} label={t('供应商')}/></Card><Card title={t('工具调用')} className="admin-full"><GroupTable rows={data.tools} label={t('工具')} showTokens={false}/></Card></div>
  if(view==='quality')contents=<div className="admin-detail-grid"><Quality data={data}/><TaskTable key={`${params}:${status}`} params={params} onOpen={setDetail} status={status} onStatus={setStatus}/></div>
  if(view==='users')contents=<div className="admin-detail-grid"><div className="admin-stat-row admin-full"><Metric label={t('账号总数')} value={overview.users}/><Metric label={t('研究活跃用户')} value={overview.research_active_users}/><Metric label={t('窗口内新注册')} value={overview.new_users}/><Metric label={t('人均研究任务')} value={overview.research_active_users?amount(overview.tasks/overview.research_active_users):'—'}/></div><Card title={t('用户使用情况')} kicker={t('活跃指实际开展研究或有调用记录')} className="admin-full"><div className="admin-table-scroll"><table className="admin-table"><thead><tr><th>{t('用户')}</th><th>{t('账号状态')}</th><th>{t('任务数')}</th><th>{t('已完成')}</th><th>Token</th><th>{t('模型调用')}</th><th>{t('注册时间')}</th></tr></thead><tbody>{data.users.map(user=><tr key={user.id}><td><button type="button" className="admin-table-link" onClick={()=>setOwner(user.id)}>{user.username}</button></td><td>{t(user.is_active?'已启用':'已禁用')}</td><td>{amount(user.tasks)}</td><td>{amount(user.completed)}</td><td>{compact(user.used_tokens)}</td><td>{amount(user.model_calls)}</td><td>{dateText(user.created_at)}</td></tr>)}</tbody></table></div></Card></div>
  if(view==='documents')contents=<div className="admin-detail-grid"><div className="admin-stat-row admin-full"><Metric label={t('窗口内新增资料')} value={data.documents.total}/><Metric label={t('资料分块')} value={compact(data.documents.chunks)}/><Metric label={t('有引用记录的资料')} value={data.documents.referenced}/><Metric label={t('模型处理操作')} value={data.documents.processing.reduce((sum,row)=>sum+row.count,0)}/></div><Card title={t('资料类型')}><Bars values={data.documents.types} labelFor={label}/></Card><Card title={t('资料状态')} tone="green"><Bars values={data.documents.statuses} labelFor={label}/></Card><Card title={t('同步任务')} tone="blue"><Bars values={Object.fromEntries(data.documents.sync.map(row=>[row.status,row.count]))} labelFor={label}/></Card><Card title={t('解析与处理')} className="admin-full"><div className="admin-table-scroll"><table className="admin-table"><thead><tr><th>{t('处理类型')}</th><th>{t('状态')}</th><th>{t('操作数')}</th><th>{t('结果已采纳')}</th><th>{t('用量有记录')}</th></tr></thead><tbody>{data.documents.processing.map(row=><tr key={`${row.kind}:${row.status}`}><td>{label(row.kind)}</td><td>{label(row.status)}</td><td>{row.count}</td><td>{row.accepted}</td><td>{row.usage_recorded}</td></tr>)}</tbody></table>{!data.documents.processing.length&&<p className="admin-empty">{t('这个范围内暂无记录')}</p>}</div><p className="admin-caption">{t('资料处理独立展示，不与研究根累计费用重复相加。')}</p></Card></div>
  if(view==='methods')contents=<div className="admin-detail-grid"><div className="admin-stat-row admin-full"><Metric label={t('当前 Skill 数')} value={data.methods.skills}/><Metric label={t('启用 Skill')} value={data.methods.enabled_skills}/><Metric label={t('模板数')} value={data.methods.templates}/><Metric label={t('模板修订')} value={data.methods.template_versions}/></div><Card title={t('方法的实际使用')} className="admin-span-2"><Meter label={t('选择了方法的任务')} value={data.methods.selected_tasks} total={overview.tasks}/><Meter label={t('已有方法发送记录的任务')} value={data.methods.sent_tasks} total={overview.tasks} tone="green"/><Meter label={t('绑定模板的任务')} value={data.methods.template_tasks} total={overview.tasks} tone="blue"/></Card><Card title={t('方法库与任务')} icon="book"><p className="admin-caption">{t('方法库和模板库为当前存量；选择、发送与模板使用按当前研究创建批次统计。')}</p></Card><Card title={t('阶段方法记录')} className="admin-full"><div className="admin-table-scroll"><table className="admin-table"><thead><tr><th>{t('阶段')}</th><th>{t('使用状态')}</th><th>{t('方法记录数')}</th></tr></thead><tbody>{data.methods.stages.map(row=><tr key={`${row.stage}:${row.usage}`}><td>{stageLabel(row.stage)}</td><td>{label(row.usage)}</td><td>{row.count}</td></tr>)}</tbody></table>{!data.methods.stages.length&&<p className="admin-empty">{t('这个范围内暂无记录')}</p>}</div></Card></div>
 }
 return <section className="admin-console" aria-label={t('管理员控制台')}>
  <header className="admin-heading"><div className="admin-title-icon"><Icon name="layers" size={28}/></div><div><p>{t('你好，{0}',account.username)}</p><h1>{t('研究控制台')}</h1><small>ADRS · {t('管理员工作区')}</small></div><div className="admin-periods" role="group" aria-label={t('统计时间范围')}>{fullTools&&<a href="?view=admin">{t('返回运营总览')}</a>}{[['7','近 7 天'],['30','近 30 天'],['90','近 90 天']].map(([key,text])=><button key={key} type="button" aria-pressed={period===key} onClick={()=>choosePeriod(key)}>{t(text)}</button>)}</div></header>
  <nav className="admin-nav" aria-label={t('管理员统计导航')}>{sections.map(section=><button type="button" key={section.id} aria-current={view===section.id?'page':undefined} onClick={()=>navigate(section.id)}><Icon name={section.icon} size={17}/>{t(section.label)}</button>)}</nav>
  {view!=='accounts'&&<><div className="admin-filter-bar"><div className="admin-date-fields"><label>{t('起始日期')}<input type="date" aria-label={t('统计起始日期')} value={start} max={end} onChange={event=>{setStart(event.target.value);setPeriod('custom')}}/></label><span>—</span><label>{t('结束日期')}<input type="date" aria-label={t('统计结束日期')} value={end} min={start} onChange={event=>{setEnd(event.target.value);setPeriod('custom')}}/></label></div>
   <label>{t('用户')}<select aria-label={t('统计用户')} value={owner} onChange={event=>setOwner(event.target.value)}><option value="">{t('全部用户')}</option>{data?.filters.owners.map(user=><option key={user.id} value={user.id}>{user.username}</option>)}</select></label>
   <label>{t('模型')}<select aria-label={t('统计模型')} value={model} onChange={event=>setModel(event.target.value)}><option value="">{t('全部模型')}</option>{data?.filters.models.map(name=><option key={name} value={name}>{name}</option>)}</select></label>
   <label>{t('阶段')}<select aria-label={t('统计阶段')} value={stage} onChange={event=>setStage(event.target.value)}><option value="">{t('全部阶段')}</option>{data?.filters.stages.map(name=><option key={name} value={name}>{stageLabel(name)}</option>)}</select></label>
   <button type="button" className="admin-round-button" disabled={query.isFetching} onClick={()=>void refresh()} aria-label={t('刷新统计')}><Icon name="step" size={18}/></button><button type="button" className="admin-round-button" disabled={!data} onClick={download} aria-label={t('导出当前统计')}><Icon name="download" size={18}/></button>
  </div><div className="admin-section-heading"><h2>{t(tab.label)}</h2><span>{data?t('更新于 {0}',dateText(data.generated_at)):t('正在读取统计')} · {t('北京时间')}</span></div>
  {query.isPending?<div className="admin-loading" role="status"><TraceLoader/><h2>{t('正在整理运行记录')}</h2><p>{t('研究、调用与审核统计正在加载')}</p></div>:query.error?<div className="admin-error" role="alert"><Icon name="source" size={30}/><h2>{query.error.message}</h2><button type="button" onClick={()=>void query.refetch()}>{t('重新读取')}</button></div>:contents}
  <details className="admin-method-note"><summary>{t('统计口径与记录覆盖')}</summary><div><p>{t('任务按创建日期归组；调用按持久收据最后更新时间归组。模型和阶段只筛选模型调用，其他项目按日期与用户统计。')}</p><p>{t('研究根累计、窗口内调用与在途预占分别计量；已知费用为记录小计，未知计价单列。')}</p><p>{t('缺少完整历史的首轮通过率、问题新增与修复及在线人数显示未记录。')}</p><p>{t('管理员统计只包含运行元数据，私有报告与资料沿原有访问规则。')}</p></div></details>
  </>}
  {view==='accounts'&&<div className="admin-account-container"><AdminAccounts account={account}/></div>}
  <footer className="admin-footer"><span>ADRS <i/> {t('研究运行观察')}</span><a href="?view=technology">{t('查看技术原理')} <Icon name="external" size={13}/></a></footer>
  <Detail id={detail} onClose={()=>setDetail(null)} ownerId={account.id}/>
 </section>
}



