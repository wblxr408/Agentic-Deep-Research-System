import {useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {t,useLocale,uiMessage} from '../i18n'
import {safeJson} from './http'

interface Material {evidence_id:string;title:string;url:string;start:number;end:number}
interface Question {perspective_id:string;label:string;question:string;evidence_ids:string[];
  curation?:{summary:string;evidence_ids:string[];followup_questions:string[]}}
interface KnowledgeMap {questions:Question[];materials:Material[]
  followup_policy?:{limit:number;offered:number;reason:string}}

export default function ResearchKnowledgeMap({sessionId,planVersion,status,onFollowUp}:{
  sessionId:string;planVersion:string;status?:string;onFollowUp?:(question:string)=>void
}) {
  useLocale()
  const [open,setOpen]=useState(false),[selected,setSelected]=useState<Material|null>(null)
  const map=useQuery({queryKey:['research-knowledge-map',sessionId,planVersion,status],enabled:open,
    queryFn:async({signal})=>{
      const response=await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/knowledge-map`,{signal})
      const value=await safeJson<KnowledgeMap>(response)
      if(!response.ok||!value)throw new Error(t('暂时无法读取本任务的问题与资料。'))
      return value
    }})
  const material=selected&&map.data?.materials.find(item=>item.evidence_id===selected.evidence_id)
  const quote=useQuery({queryKey:['research-question-original',sessionId,planVersion,status,material?.evidence_id],
    enabled:open&&!!material,queryFn:async({signal})=>{
      const response=await fetch(`/api/v1/research/${encodeURIComponent(sessionId)}/evidence/${encodeURIComponent(material!.evidence_id)}?start=${material!.start}&end=${material!.end}`,{signal})
      const value=await safeJson<{text:string}>(response)
      if(!response.ok||!value)throw new Error(t('原文已变化或当前不可访问，请刷新资料。'))
      return value
    }})
  const stopped=['completed','paused','failed','canceled'].includes(status||'')
  const policy=map.data?.followup_policy
  const reasons:Record<string,string>={
    limit_reached:t('本轮已达到追问上限。'),
    duplicates_removed:t('已合并重复问题。'),
    no_open_questions:t('本轮没有需要继续追问的问题。'),
  }
  return <div className="space-y-3">
    <button type="button" className="btn-secondary" aria-expanded={open} onClick={()=>setOpen(!open)}>{t(open?'收起问题与资料':'查看问题与资料')}</button>
    {open&&<section aria-label={t('问题与资料整理')} className="space-y-3 rounded border p-3">
      <p className="text-xs text-xmgray-500">{t('材料可在问题之间共享；整理摘要尚不代表结论已核实。追问会进入新的研究配置。')}</p>
      <button type="button" className="btn-ghost text-xs" disabled={map.isFetching} onClick={()=>{setSelected(null);void map.refetch()}}>{t('刷新资料')}</button>
      {map.isPending&&<p role="status">{t('正在读取问题与资料…')}</p>}
      {map.error&&<p role="alert">{uiMessage(map.error.message)}</p>}
      {!map.error&&policy&&<p className="followup-count" role="status">
        {t('本轮追问 {0} / {1}',policy.offered,policy.limit)} {reasons[policy.reason]}
      </p>}
      {!map.error&&map.data?.questions.map(question=><article key={question.perspective_id} className="space-y-2 rounded bg-xmgray-50 p-3">
        <h5 className="font-medium">{question.label} · {question.question}</h5>
        {question.curation&&<p>{question.curation.summary}</p>}
        {!question.evidence_ids.length&&<p>{t('此问题尚无可访问的取证材料。')}</p>}
        <ul className="space-y-1">{question.evidence_ids.map(id=>{
          const source=map.data.materials.find(row=>row.evidence_id===id)
          return source&&<li key={id}><button type="button" className="btn-ghost text-xs" aria-label={t('阅读原文：{0}',source.title)} onClick={()=>setSelected(source)}>{source.title}</button></li>
        })}</ul>
        {onFollowUp&&question.curation?.followup_questions?.map(text=><button key={text} type="button"
          className="btn-secondary text-xs" disabled={!stopped} onClick={()=>onFollowUp(text)} aria-label={t('继续研究：{0}',text)}>{t('继续研究：{0}',text)}</button>)}
      </article>)}
      {material&&!map.error&&<aside aria-label={t('问题关联原文')} className="rounded border p-3">
        <p className="font-medium">{material.title}</p>
        {quote.isPending&&<p role="status">{t('正在读取原文…')}</p>}
        {quote.error&&<p role="alert">{uiMessage(quote.error.message)}</p>}
        {!quote.error&&quote.data&&<blockquote className="whitespace-pre-wrap">{quote.data.text}</blockquote>}
      </aside>}
    </section>}
  </div>
}
