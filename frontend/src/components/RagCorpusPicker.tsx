import {useInfiniteQuery,useQueryClient} from '@tanstack/react-query'
import {t,uiMessage,useLocale} from '../i18n'
import {collectionRequest} from './CollectionUI'

interface CatalogSource {
  id:string;name:string;work_id:string|null;material_kind:string|null;parse_version_id:string|null
  is_current?:boolean|null;status?:string;reuse_scope?:string;bound_task_id?:string|null
  group_name?:string;index_mode?:string|null;lifecycle_state?:string|null;valid_from?:string|null;valid_until?:string|null
}
interface CatalogPage {items:CatalogSource[];next_cursor:string|null;enumeration_complete:boolean}

export function ragCorpusCapacity(maxPlanNodes:unknown=64){
  // The API reserves the final node and assigns at most two sources per read.
  const nodes=typeof maxPlanNodes==='number'?maxPlanNodes:64
  return Math.min(256,2*(nodes-1))
}

export default function RagCorpusPicker({value,onChange,group='',taskId,limit=ragCorpusCapacity(),groupListId}:{
  value:string[];onChange:(ids:string[])=>void;group?:string;taskId?:string;limit?:number;groupListId?:string
}) {
  useLocale()
  const client=useQueryClient(),queryKey=['research-corpus-catalog',group]
  const catalog=useInfiniteQuery({queryKey,initialPageParam:null as string|null,
    queryFn:({pageParam,signal}):Promise<CatalogPage>=>{
      const params=new URLSearchParams({status:'active',page_size:'100'})
      if(group.trim())params.set('group_name',group.trim())
      if(pageParam)params.set('cursor',pageParam)
      return collectionRequest('/api/v1/documents/sources/catalog?'+params,{signal})
    },getNextPageParam:last=>last.next_cursor||undefined,retry:false,refetchOnWindowFocus:false})
  const items=[...new Map((catalog.data?.pages.flatMap(page=>page.items)||[]).map(item=>[item.id,item])).values()]
  const names=new Map(items.map(item=>[item.id,item.name]))
  function reason(item:CatalogSource){
    if(!item.work_id||!item.material_kind)return t('请重新导入资料并标记作品与材料类型')
    if(item.material_kind==='derived_card')return t('派生卡片不能代替原始资料')
    if(!['bibliography','abstract','fulltext'].includes(item.material_kind))return t('材料类型暂不支持')
    if(!item.parse_version_id||item.is_current===false||item.lifecycle_state&&item.lifecycle_state!=='retained')return t('当前解析版本不可用')
    if(item.index_mode==='direct')return t('此资料仅供直接阅读')
    if(item.reuse_scope==='task'&&(!taskId||item.bound_task_id!==taskId))return t('这份资料仅限原绑定任务使用')
    if((item.reuse_scope==='group'||item.is_current===null)&&item.group_name!==group.trim())return t('请先选择该资料分组')
    const now=Date.now()
    if(item.valid_from&&Date.parse(item.valid_from)>now||item.valid_until&&Date.parse(item.valid_until)<=now)return t('此资料当前不在有效期内')
    return null
  }
  const eligible=items.filter(item=>!reason(item)),complete=catalog.data?.pages[catalog.data.pages.length-1]?.enumeration_complete===true
  const allLoaded=[...new Set([...value,...eligible.map(item=>item.id)])]
  return <div className="choice-section-body" aria-label={t('资料库研究样本')}>
    {groupListId&&<datalist id={groupListId}>{[...new Set(items.map(item=>item.group_name).filter(Boolean))].map(name=><option key={name} value={name}/>)}</datalist>}
    <p className="research-choices-note">{t('逐份选择本次研究的资料。提交时会固定所选版本；摘要、全文与派生卡片分别标记。')}</p>
    <p role="status">{t('已选择 {0} 份资料，已加载 {1} 份',value.length,items.length)}{complete?' · '+t('目录已读完'):''}</p>
    {catalog.isPending&&<p>{t('正在读取资料目录…')}</p>}
    {catalog.error&&<div role="alert"><p>{t('资料目录暂不可用或已变化，请重新读取后确认选择。')}</p><p>{uiMessage(catalog.error.message)}</p><button type="button" className="btn-secondary" onClick={()=>void client.resetQueries({queryKey,exact:true})}>{t('重新读取目录')}</button></div>}
    {!catalog.isPending&&!catalog.error&&!items.length&&<p>{t('当前分组没有可用资料，请先在资料库添加并标记研究样本。')}</p>}
    <div className="research-source-options">{items.map(item=>{
      const unavailable=reason(item),selected=value.includes(item.id)
      return <label key={item.id}><input type="checkbox" checked={selected}
        disabled={!selected&&(!!unavailable||!!catalog.error||value.length>=limit)}
        onChange={event=>onChange(event.target.checked?[...value,item.id]:value.filter(id=>id!==item.id))}/>
        <span>{item.name} <small>{unavailable||({bibliography:t('书目记录'),abstract:t('摘要'),fulltext:t('全文')} as Record<string,string>)[item.material_kind||'']}{item.work_id&&' · '+item.work_id}</small></span></label>
    })}</div>
    <div className="run-control-actions">
      {catalog.hasNextPage&&<button type="button" className="btn-secondary" disabled={catalog.isFetchingNextPage||!!catalog.error} onClick={()=>void catalog.fetchNextPage()}>{catalog.isFetchingNextPage?t('正在加载…'):t('加载更多资料')}</button>}
      <button type="button" className="btn-ghost" disabled={allLoaded.length===value.length||allLoaded.length>limit||!!catalog.error} onClick={()=>onChange(allLoaded)}>{t('选择已加载的可用资料')}</button>
      {!!value.length&&<button type="button" className="btn-ghost" onClick={()=>onChange([])}>{t('清除样本选择')}</button>}
    </div>
    {(value.length>=limit||allLoaded.length>limit)&&<p>{t('当前研究计划最多可选择 {0} 份资料。',limit)}</p>}
    {!!value.length&&<details><summary>{t('查看已选资料')}</summary><ul>{value.map(id=><li key={id}>{names.get(id)||t('尚未载入的所选资料：{0}',id)} <button type="button" className="btn-ghost" aria-label={t('移除样本 {0}',names.get(id)||id)} onClick={()=>onChange(value.filter(item=>item!==id))}>{t('移除')}</button></li>)}</ul></details>}
  </div>
}
