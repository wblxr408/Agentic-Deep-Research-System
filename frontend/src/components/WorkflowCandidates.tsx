import {useState} from 'react'
import {t} from '../i18n'
import {safeJson} from './http'

export interface WorkflowCandidate {
  candidate_id:string;name:string;description:string;preconditions:string;steps:string[];origin_node_ids:string[]
  program:{steps:Array<{node_id:string;tool:string;query_template:string;depends_on:string[]}>}
}
export interface LearningStatus {
  status:string;episode_count:number;candidates:WorkflowCandidate[];rejected?:Array<{kind:string;reason:string}>
}

function Candidate({candidate,sessionId,stopped}:{candidate:WorkflowCandidate;sessionId?:string;stopped:boolean}) {
  const [saving,setSaving]=useState(false),[saved,setSaved]=useState(false),[error,setError]=useState('')
  async function save(){
    if(!sessionId||!stopped||saving||saved)return
    setSaving(true);setError('')
    try{
      const response=await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/workflow-candidates/${encodeURIComponent(candidate.candidate_id)}/save`,{method:'POST'})
      const data=await safeJson<{detail?:string;enabled?:boolean}>(response)
      if(!response.ok){
        const messages:Record<string,string>={workflow_source_access_changed:t('来源版本或访问权限已变化，请重新归纳此方法。'),
          workflow_saved_method_changed:t('此方法已被编辑，请在方法管理中查看当前版本。'),
          workflow_save_requires_stopped_task:t('研究结束或暂停后可以保存候选方法。')}
        throw new Error(messages[data?.detail||'']||t('候选方法保存失败，已保留当前研究。'))
      }
      setSaved(true)
    }catch(problem){setError(problem instanceof Error?problem.message:t('候选方法保存失败，已保留当前研究。'))}
    finally{setSaving(false)}
  }
  return <article className="space-y-2 rounded border border-xmgray-100 p-3">
    <h5 className="font-medium">{candidate.name}</h5><p>{candidate.description}</p>
    <p className="text-xs">{t('适用前提：{0}',candidate.preconditions)}</p>
    <ol className="list-decimal pl-5">{candidate.steps.map((step,index)=><li key={index}>{step}</li>)}</ol>
    <p className="text-xs">{t('来自本次步骤：{0}',candidate.origin_node_ids.join('、'))}</p>
    <details><summary>{t('查看可复用步骤')}</summary><ul className="space-y-1">
      {candidate.program.steps.map(step=><li key={step.node_id} className="break-words">{step.tool} · {step.query_template}</li>)}
    </ul></details>
    <button type="button" className="btn-secondary" disabled={!sessionId||!stopped||saving||saved} onClick={()=>void save()}>
      {saved?t('已保存'):saving?t('正在保存…'):t('保存为待审方法')}
    </button>
    {!stopped&&<p className="text-xs">{t('研究结束或暂停后可以保存候选方法。')}</p>}
    {saved&&<p role="status">{t('已保存为停用方法，请在方法管理中审阅后启用。')}</p>}
    {error&&<p role="alert">{error}</p>}
  </article>
}

export default function WorkflowCandidates({value,sessionId,status}:{value:LearningStatus;sessionId?:string;status?:string}) {
  return <section aria-label={t('研究方法学习')} className="space-y-2 rounded border border-xmgray-100 p-3">
    <h4 className="font-medium">{t('研究方法学习')} · Reflexion / AWM / CREATOR</h4>
    <p>{t('已保留 {0} 条本次反思、{1} 个待审流程',value.episode_count,value.candidates.length)}</p>
    <p className="text-xs text-xmgray-500">{t('反思用于后续尝试。候选流程已复现原操作，适用性仍需审阅；保存后默认停用。')}</p>
    {value.candidates.map(candidate=><Candidate key={candidate.candidate_id} candidate={candidate} sessionId={sessionId}
      stopped={['completed','paused','failed','canceled'].includes(status||'')}/>)}
    {!!value.rejected?.length&&<p role="status">{t('{0} 个学习结果未满足来源或程序约束，已保留原因供后续修订。',value.rejected.length)}</p>}
  </section>
}
