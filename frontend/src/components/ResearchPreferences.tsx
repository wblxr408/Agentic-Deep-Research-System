import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { t, uiMessage, useLocale } from '../i18n'
import { Icon } from './Interface'
import { templateChoices, type ResearchSetup } from './researchSetup'
import { useToast } from './Toast'

const endpoint = '/api/v1/research/preferences/me'
const formats = {
  markdown:'Markdown', html:'HTML', pdf:'PDF', pptx:'PPTX', tex:'TeX', tex_pdf:'TeX → PDF',
}
export type ExportFormat = keyof typeof formats
interface Preferences {
  preferred_depth?: ResearchSetup['outputLength'] | null
  preferred_template?: string | null
  preferred_report_format?: ExportFormat | null
  learn_from_exports?: boolean
}
interface Profile {
  version: number
  preferences: Preferences
  suggestion?: { format: ExportFormat; count: number } | null
}
type Operation = { action:'save'; preferences: Preferences }
  | { action:'clear' }
  | { action:'accept' | 'dismiss'; format: ExportFormat }

async function readProfile(response: Response): Promise<Profile> {
  if (response.status === 409) throw new Error(t('研究偏好已在别处更新，请核对最新设置。'))
  if (!response.ok) throw new Error(t('暂时无法更新研究偏好，请重试。'))
  const profile = await response.json()
  if (!Number.isInteger(profile?.version) || !profile.preferences) throw new Error(t('无法读取研究偏好。'))
  return profile
}

function send(action: 'PUT' | 'POST', data: object) {
  return fetch(action==='PUT' ? endpoint : endpoint + '/feedback', {
    method:action, headers:{'Content-Type':'application/json'},body:JSON.stringify(data),
  })
}

export function useResearchPreferences(ownerId?: string) {
  const client = useQueryClient()
  const {notify} = useToast()
  const key = ['research-preferences',ownerId]
  const query = useQuery({
    queryKey:key, enabled:!!ownerId, retry:false,
    queryFn:async ({signal})=>{
      const controller = new AbortController()
      const cancel = ()=>controller.abort()
      signal.addEventListener('abort', cancel)
      const timer = window.setTimeout(cancel,8000)
      try {
        return await readProfile(await fetch(endpoint, {signal:controller.signal}))
      } finally {
        signal.removeEventListener('abort',cancel)
        clearTimeout(timer)
      }
    },
  })
  const update = (profile: Profile) => {
    client.setQueryData<Profile>(key, current =>
      !current || current.version > profile.version ? current : profile)
  }
  const change = useMutation({
    mutationFn:async (choice:Operation) => {
      const expected_version = query.data?.version
      if (expected_version === undefined) throw new Error(t('无法读取研究偏好。'))
      const response = choice.action==='save' || choice.action==='clear'
        ? await send('PUT',{...(choice.action==='save' ? choice.preferences : {}),expected_version})
        : await send('POST',{...choice,expected_version})
      if (response.status===409) await query.refetch()
      return readProfile(response)
    },
    onSuccess:update,
  })
  async function record(session_id:string, format:ExportFormat) {
    if (!ownerId || !query.data?.preferences.learn_from_exports) return
    try {
      update(await readProfile(await send('POST',{action:'download',session_id,format})))
    } catch {
      notify(t('报告已导出，本次格式未计入研究偏好。'),'warning')
    }
  }
  return {query,change,record}
}

export function withPreferences<T extends Pick<ResearchSetup,'queryDraft'|'outputLength'>>(setup:T, preferences:Preferences): T {
  const {preferred_depth:length,preferred_template:template,preferred_report_format:format} = preferences
  const draft = {...setup.queryDraft}
  if (template && template!=='custom' && templateChoices.some(item=>item.id===template)) {
    draft.template = template
    draft.copiedFromTemplate = null
    if (template!=='markdown-v1') draft.outputKind = 'report'
  }
  if (format && Object.hasOwnProperty.call(formats,format)) {
    draft.formats = [...new Set(['markdown',format])]
  }
  return {...setup,outputLength:length || setup.outputLength,queryDraft:draft}
}

export default function ResearchPreferences({model,disabled,apply}:{
  model:ReturnType<typeof useResearchPreferences>
  disabled:boolean
  apply:(preferences:Preferences)=>void
}) {
  useLocale()
  const {query,change} = model
  const [open,setOpen] = useState(false)
  const [editing,setEditing] = useState<{version:number;preferences:Preferences}|null>(null)
  const profile = query.data
  const version = profile?.version ?? 0
  const saved = profile?.preferences || {}
  const dirty = editing && editing.version===version
  const draft = dirty ? editing.preferences : saved
  const changeDraft = (patch:Preferences)=>{
    change.reset()
    setEditing({version,preferences:{...draft,...patch}})
  }
  const suggestion = saved.learn_from_exports && profile?.suggestion
  const blocked = change.isPending || disabled || query.isFetching
  const canApply = !!(saved.preferred_depth || saved.preferred_report_format || saved.preferred_template)
  const template = templateChoices.find(item=>item.id===saved.preferred_template)
  const lengths = {short:t('简短'),medium:t('标准'),long:t('长文')}
  return <section className="research-preferences">
    <button type="button" className="preferences-trigger" aria-label={t('研究偏好')} aria-expanded={open}
      onClick={()=>setOpen(!open)}>
      <Icon name="settings" size={15}/>{t('研究偏好')}
      <small>{suggestion ? t('有新的格式建议') : [
        saved.preferred_depth && lengths[saved.preferred_depth],
        template?.name,
        saved.preferred_report_format && formats[saved.preferred_report_format],
      ].filter(Boolean).join(' · ') || t('设置新研究的默认值')}</small>
      <Icon name="chevron" size={15}/>
    </button>
    {open && <>
      {query.isPending && <p role="status">{t('读取研究偏好…')}</p>}
      {query.error && <p role="alert">{t('无法读取研究偏好。')}
        <button className="choice-text-button" type="button" onClick={()=>void query.refetch()}>{t('重新读取')}</button>
      </p>}
      {profile && <fieldset disabled={blocked}>
        {suggestion && <div className="format-suggestion">
          <span>{t('你在 {0} 项研究中导出了 {1}，要用作默认格式吗？',suggestion.count,formats[suggestion.format])}</span>
          {(['accept','dismiss'] as const).map(action=>
            <button className="btn-secondary" type="button" key={action} disabled={!!dirty}
              onClick={()=>change.mutate({action,format:suggestion.format})}>
              {action==='accept'?t('采用建议格式'):t('忽略')}
            </button>)}
        </div>}
        <div className="preferences-fields">
          <label>{t('报告篇幅')}
            <select value={draft.preferred_depth || ''} onChange={e=>changeDraft({preferred_depth:e.target.value as Preferences['preferred_depth'] || null})}>
              <option value="">{t('按任务选择')}</option>
              {Object.entries(lengths).map(([id,label])=><option value={id} key={id}>{label}</option>)}
            </select>
          </label>
          <label>{t('报告样式')}
            <select value={draft.preferred_template || ''} onChange={e=>changeDraft({preferred_template:e.target.value || null})}>
              <option value="">{t('按任务选择')}</option>
              {templateChoices.filter(item=>item.id!=='custom').map(item=><option value={item.id} key={item.id}>{item.name}</option>)}
            </select>
          </label>
          <label>{t('首选格式')}
            <select value={draft.preferred_report_format || ''} onChange={e=>changeDraft({preferred_report_format:e.target.value as ExportFormat || null})}>
              <option value="">{t('按任务选择')}</option>
              {Object.entries(formats).map(([id,label])=><option value={id} key={id}>{label}</option>)}
            </select>
          </label>
        </div>
        <label className="preference-learning">
          <input type="checkbox" checked={!!draft.learn_from_exports} onChange={e=>changeDraft({learn_from_exports:e.target.checked})}/>
          {t('根据我导出的格式提出建议')}
        </label>
        <p>{t('最近 12 项研究各计一次。某种格式至少使用 3 次且占过半时提出建议。关闭并保存会清除学习记录。')}</p>
        <div className="preference-actions">
          <button type="button" className="btn-primary" disabled={!dirty} onClick={()=>change.mutate({action:'save',preferences:draft})}>{t('保存研究偏好')}</button>
          <button type="button" className="btn-secondary" disabled={!canApply || !!dirty} onClick={()=>apply(saved)}>{t('应用到当前研究')}</button>
          <button type="button" className="choice-text-button" disabled={!version} onClick={()=>change.mutate({action:'clear'})}>{t('清除研究偏好')}</button>
        </div>
      </fieldset>}
      {change.error && <p role="alert">{uiMessage(change.error.message)}</p>}
      {change.isSuccess && <p role="status">{t('已更新新研究的默认值。当前草稿可单独应用。')}</p>}
    </>}
  </section>
}
