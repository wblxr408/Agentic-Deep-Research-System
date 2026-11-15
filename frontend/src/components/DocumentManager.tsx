import {uiDefinition,localeCode,useLocale,t,uiMessage} from '../i18n'
import {useEffect,useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Icon,Modal} from './Interface'
import {CollectionHeader,CollectionTabs,CollectionEmpty,ActionFooter,collectionRequest,jsonOptions,useCollectionAction} from './CollectionUI'
import DocumentBatchIntake from './DocumentBatchIntake'
import DocumentParsingPanel from './DocumentParsingPanel'
import ChunkPolicyPanel,{defaultChunkDraft,chunkPolicyRequest} from './ChunkPolicyPanel'
import ChunkPlanPanel from './ChunkPlanPanel'
import FeaturePolicyPanel,{defaultFeatureDraft,featurePolicyRequest,indexPolicyRequest} from './FeaturePolicyPanel'
import type {IndexMode} from './FeaturePolicyPanel'
import FeatureViewPanel from './FeatureViewPanel'
import SourceIndexPanel from './SourceIndexPanel'
import {defaultRetentionDraft,retentionPolicyRequest} from './RetentionPolicyPanel'
import SourceLifecyclePanel from './SourceLifecyclePanel'
import SourceBatchPublication from './SourceBatchPublication'
import SourceSyncPanel from './SourceSyncPanel'
import SourceCdcPanel from './SourceCdcPanel'
import TemporalTrendPanel from './TemporalTrendPanel'
import ImageSearchPanel from './ImageSearchPanel'
import KombaiDocument,{bindAction,bindLink,bindSearch,renderSlots,setCopy,templateField,translateCopy} from './KombaiDocument'

interface Source {id:string;name:string;group_name:string;file_name:string|null;file_ext:string|null;status:string;lifecycle_state?:string|null;metadata:Record<string,any>;updated_at:string}
const sourceState=(source:Source)=>source.lifecycle_state==='tombstone'?'deleted':source.status
const states:Record<string,string>=uiDefinition({active:'使用中',archived:'已归档',deleted:'已隐藏'})
const format=(source:Source)=>(source.file_ext||'TXT').replace(/^\./,'').toUpperCase()
const protectedMetadata=new Set(['content_hash','source_version','owner_scope','chunking_version','document_parse','parse_profile','parse_version_id','parsing_reviews','chunk_plan','chunking_profile','feature_plan','feature_profile','dense_profile','index_policy','retention_policy','revision_intake_key','source_sync','source_cdc'])
const editableAttributes=(source:Source)=>Object.entries(source.metadata).filter(([key,value])=>!protectedMetadata.has(key)&&['string','number','boolean'].includes(typeof value)).map(([key,value])=>({key,value:String(value),kind:typeof value}))
const attributeIdentity=(rows:ReturnType<typeof editableAttributes>)=>JSON.stringify(rows.map(item=>[item.key.trim(),item.kind==='number'?Number(item.value):item.kind==='boolean'?item.value==='true':item.value]).sort((a,b)=>String(a[0]).localeCompare(String(b[0]))))
const date=(value:string)=>new Date(value).toLocaleDateString(localeCode(),{month:'short',day:'numeric'})
export default function DocumentManager(){
  useLocale()

 const client=useQueryClient(),action=useCollectionAction(),[search,setSearch]=useState(''),[group,setGroup]=useState(''),[state,setState]=useState('visible'),[order,setOrder]=useState('recent'),[adding,setAdding]=useState(false),[syncOpen,setSyncOpen]=useState(false),[syncTab,setSyncTab]=useState('web'),[intakeBusy,setIntakeBusy]=useState(false),[selected,setSelected]=useState<string|null>(null),[batch,setBatch]=useState(false),[checked,setChecked]=useState<string[]>([]),[notice,setNotice]=useState('')
 const [kind,setKind]=useState(''),[filterMode,setFilterMode]=useState<'format'|'group'|'sort'|null>(null),[detailTab,setDetailTab]=useState<'read'|'records'>('read')
 const query=useQuery<{items:Source[]}>({queryKey:['document-sources','collection'],queryFn:({signal})=>collectionRequest('/api/v1/documents/sources?summary=true',{signal})})
 const items=query.data?.items||[],groups=[...new Set(items.map(source=>source.group_name))].sort((a,b)=>a.localeCompare(b,localeCode()))
 const selectedSource=items.find(source=>source.id===selected)
 const filtered=items.filter(source=>(!kind||format(source)===kind)&&(!group||source.group_name===group)&&(state==='all'||state==='visible'&&sourceState(source)!=='deleted'||sourceState(source)===state)&&[source.name,source.group_name,source.file_name].join(' ').toLowerCase().includes(search.trim().toLowerCase())).sort((a,b)=>order==='name'?a.name.localeCompare(b.name,localeCode()):b.updated_at.localeCompare(a.updated_at))
 const refresh=async()=>{await client.invalidateQueries({queryKey:['document-sources']});await client.invalidateQueries({queryKey:['document-chunks']});await client.invalidateQueries({queryKey:['library-reading']})}
 const fullTools=new URLSearchParams(window.location.search).get('tools')==='documents'
 const openIntake=()=>{action.setError('');setAdding(true)}
 const openSource=(id:string,tab:'read'|'records'='read')=>{action.setError('');setDetailTab(tab);setSelected(id)}
 const bindLibrary=(doc:Document,first:boolean)=>{
  const find=(selector:string)=>doc.querySelector(selector)
  if(first){
   const rail=find('.rail')
   const links=[...doc.querySelectorAll('.rail a.rail-item')]
   const findItem=(label:string)=>links.find(node=>[...node.childNodes].some(child=>child.nodeType===3&&child.textContent?.trim()===label))
   const local=findItem('Files'), sync=findItem('Integrations'), tools=findItem('Doc parsing')
   const groupNode=find('.rail-group')
   for(const entry of [local,sync,tools]) {
    if(entry){entry.querySelectorAll('.chev,.badge,.badge-new').forEach(node=>node.remove());groupNode?.append(entry)}
   }
   if(rail&&groupNode)rail.replaceChildren(groupNode)
   bindAction(local,()=>{setSearch('');setGroup('');setKind('');setState('visible');setOrder('recent')},t('全部资料'))
   bindAction(sync,()=>setSyncOpen(true),t('同步来源'))
   bindLink(tools,'documents',t('批量与维护'),'documents')
   translateCopy(doc,{Files:t('资料库'),File:t('资料名称'),'File ID':'ID',Type:t('格式'),Source:t('分组'),Created:t('更新时间')})
   const searchBox=find('.toolbar .search')
   if(searchBox)[...searchBox.childNodes].filter(node=>node.nodeType===3).forEach(node=>node.remove())
   find('.toolbar .btn-soft .n')?.remove()
   find('.toolbar .btn-soft .count')?.remove()
  }
  const searchInput=templateField(find('.toolbar .search'),'search',()=>{
   const input=doc.createElement('input');input.type='search'
   input.style.cssText='background:transparent;border:0;min-width:0;width:100%;font:inherit;color:inherit'
   return input
  })
  bindSearch(searchInput,search,t('搜索资料'),setSearch)
  const chips=doc.querySelectorAll('.toolbar .chip-add')
  bindAction(chips[0],()=>setFilterMode('format'),kind||t('格式'))
  bindAction(chips[1],()=>setFilterMode('group'),group||t('分组'))
  const sort=find('.toolbar .btn-soft')
  sort?.querySelectorAll('span').forEach(node=>{if(/^\d+$/.test(node.textContent?.trim()??''))node.remove()})
  bindAction(sort,()=>setFilterMode('sort'),t('状态与排序'))
  const filterEmpty=!query.isPending&&!query.error&&!filtered.length
  setCopy(find('.main-head p'),notice||(query.error?t('暂时无法读取资料'):query.isPending?t('正在读取资料…'):filterEmpty?t('没有符合条件的资料'):t('{0} 份资料',filtered.length)))
  bindAction(find('.main-head .btn-primary'),openIntake,t('上传资料'))
  renderSlots(find('tbody'),filtered,(row,source)=>{
   const slot=row.querySelector('.fname')
   const name=doc.createElement('button');name.type='button';name.textContent=source.name
   name.style.cssText='appearance:none;background:none;border:0;padding:0;color:inherit;font:inherit;text-align:left;cursor:pointer'
   slot?.replaceChildren(name);bindAction(name,()=>openSource(source.id))
   setCopy(row.querySelector('.fsize'),source.file_name||states[sourceState(source)]||t('已保存'))
   setCopy(row.querySelector('.pill.type'),format(source))
   setCopy(row.querySelector('.pill.src'),source.group_name)
   setCopy(row.querySelector('.date'),date(source.updated_at))
   const id=row.querySelector('.id-chip')
   setCopy(id,source.id.length>14?`${source.id.slice(0,8)}…${source.id.slice(-4)}`:source.id)
   bindAction(id,()=>{if(navigator.clipboard)void navigator.clipboard.writeText(source.id).then(()=>setNotice(t('已复制资料 ID'))).catch(()=>setNotice(source.id));else setNotice(source.id)})
   id?.setAttribute('aria-label',t('复制资料 ID'))
   const maintenance=row.querySelector('.trash')
   bindAction(maintenance,()=>openSource(source.id,'records'))
   maintenance?.setAttribute('aria-label',t('管理资料 {0}',source.name))
  })
 }
 return <>{fullTools?<div className="collection-workspace"><CollectionHeader title={t("资料库")} count={t("{0} 份资料", items.filter(source=>sourceState(source)!=='deleted').length)} action={<div className="source-sync-header-actions"><a href="?view=documents" className="btn-ghost">{t('返回资料库')}</a><button type="button" className="btn-secondary" onClick={()=>setSyncOpen(true)}>{t("同步来源")}</button><button type="button" className="btn-primary" onClick={openIntake}><Icon name="plus" size={17}/>{t("添加资料")}</button></div>}/>
  {notice&&<div role="status" className="collection-notice">{uiMessage(notice)}<button type="button" className="icon-button" aria-label={t("关闭提示")} onClick={()=>setNotice('')}><Icon name="close" size={13}/></button></div>}
  <div className="collection-toolbar"><label className="collection-search"><Icon name="search" size={17}/><input type="search" aria-label={t("搜索资料")} placeholder={t("搜索名称或分组")} value={search} onChange={event=>setSearch(event.target.value)}/></label><select aria-label={t("资料分组筛选")} value={group} onChange={event=>setGroup(event.target.value)}><option value="">{t("全部分组")}</option>{groups.map(name=><option key={name} value={name}>{name}</option>)}</select><select aria-label={t("资料状态筛选")} value={state} onChange={event=>setState(event.target.value)}>{Object.entries({visible:t("可见资料"),active:t("使用中"),archived:t("已归档"),deleted:t("已隐藏"),all:t("全部状态")}).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select><select aria-label={t("资料排序")} value={order} onChange={event=>setOrder(event.target.value)}><option value="recent">{t("最近更新")}</option><option value="name">{t("按名称")}</option></select></div>
  <details className="collection-advanced"><summary>{t('资料时间分布')}</summary><TemporalTrendPanel groups={groups} selectedGroup={group} onOpen={setSelected}/></details>
  <details className="collection-advanced"><summary>{t('图片查找')}</summary><ImageSearchPanel groups={groups} selectedGroup={group} onOpen={setSelected}/></details>
  <div className="collection-list-heading"><p className="collection-results">{query.isPending?t("正在读取资料…"):t("{0} 份资料", filtered.length)}</p><button type="button" className="btn-ghost" onClick={()=>{setBatch(!batch);setChecked([])}}>{batch?t("结束选择"):t("批量操作")}</button></div>
  {batch&&<div className="collection-batch"><SourceBatchPublication sourceIds={checked} sourceNames={Object.fromEntries(items.map(item=>[item.id,item.name]))} onChanged={refresh}/></div>}
  {query.error?<CollectionEmpty title={t("暂时无法读取资料")} action={<button type="button" className="btn-ghost" onClick={()=>void query.refetch()}>{t("重新读取")}</button>}/>:!query.isPending&&!filtered.length?<CollectionEmpty title={items.length?t("没有符合条件的资料"):t("把研究材料放在一起")} action={items.length?<button type="button" className="btn-ghost" onClick={()=>{setSearch('');setGroup('');setState('visible')}}>{t("清除筛选")}</button>:<button type="button" className="btn-primary" onClick={()=>setAdding(true)}>{t("添加资料")}</button>}/>:<div className="collection-list">{filtered.map(source=><div className="collection-row" key={source.id}>{batch&&<input type="checkbox" aria-label={t("选择资料 {0}", source.name)} checked={checked.includes(source.id)} disabled={!checked.includes(source.id)&&checked.length>=20} onChange={event=>setChecked(event.target.checked?[...checked,source.id]:checked.filter(id=>id!==source.id))}/>}<button type="button" className="collection-row-main" aria-label={t("阅读资料 {0}", source.name)} onClick={()=>openSource(source.id)}><span className="collection-file-icon">{format(source)}</span><span className="collection-row-copy"><strong>{source.name}</strong><small>{source.group_name}{source.file_name&&source.file_name!==source.name?' · '+source.file_name:''}</small></span><span className="collection-status" data-state={sourceState(source)}>{states[sourceState(source)]||t("已保存")}</span><span className="collection-row-date">{date(source.updated_at)}</span><Icon name="arrow" size={16}/></button></div>)}</div>}
  </div>:<KombaiDocument name="corvid" title={`${t('资料库')} · Corvid`} bind={bindLibrary}/>}
  <Modal open={Boolean(filterMode)} onClose={()=>setFilterMode(null)} title={filterMode==='format'?t('格式'):filterMode==='group'?t('分组'):t('状态与排序')}>
   <div className="collection-dialog collection-form">
    {filterMode==='format'&&<label className="collection-field">{t('格式')}<select value={kind} onChange={event=>{setKind(event.target.value);setFilterMode(null)}}><option value="">{t('全部格式')}</option>{[...new Set(items.map(format))].sort().map(value=><option key={value}>{value}</option>)}</select></label>}
    {filterMode==='group'&&<label className="collection-field">{t('分组')}<select value={group} onChange={event=>{setGroup(event.target.value);setFilterMode(null)}}><option value="">{t('全部分组')}</option>{groups.map(value=><option key={value}>{value}</option>)}</select></label>}
    {filterMode==='sort'&&<><label className="collection-field">{t('状态')}<select value={state} onChange={event=>setState(event.target.value)}>{Object.entries({visible:t('可见资料'),active:t('使用中'),archived:t('已归档'),deleted:t('已隐藏'),all:t('全部状态')}).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
     <label className="collection-field">{t('资料排序')}<select value={order} onChange={event=>setOrder(event.target.value)}><option value="recent">{t('最近更新')}</option><option value="name">{t('按名称')}</option></select></label></>}
   </div>
  </Modal>
  <Modal open={adding} onClose={()=>{if(!action.busy&&!intakeBusy)setAdding(false)}} title={t("添加资料")} wide>{adding&&<DocumentIntake group={group} groups={groups} action={action} onBusyChange={setIntakeBusy} onClose={()=>setAdding(false)} onSaved={async()=>{await refresh();setNotice(t("资料已保存"))}}/>}</Modal>
  <Modal open={syncOpen} onClose={()=>{setSyncOpen(false);void refresh()}} title={t("同步来源")} wide>{syncOpen&&<><CollectionTabs value={syncTab} items={{web:t('公开来源'),database:t('数据库')}} onChange={setSyncTab}/>{syncTab==='web'?<SourceSyncPanel group={group} groups={groups} onChanged={refresh}/>:<SourceCdcPanel group={group} groups={groups} onChanged={refresh}/>}</>}</Modal>
  <Modal open={!!selectedSource} onClose={()=>{if(!action.busy)setSelected(null)}} title={selectedSource?.name||t("资料")} wide>{selectedSource&&<DocumentDetail key={selectedSource.id} source={selectedSource} groups={groups} action={action} onChanged={refresh} initialTab={detailTab}/>}</Modal>
 </>
}
function DocumentIntake({group,groups,action,onClose,onSaved,onBusyChange}:{group:string;groups:string[];action:ReturnType<typeof useCollectionAction>;onClose:()=>void;onSaved:()=>Promise<void>;onBusyChange:(busy:boolean)=>void}){
  useLocale()

 const [mode,setMode]=useState('file'),[name,setName]=useState(''),[groupName,setGroupName]=useState(group||'我的资料'),[text,setText]=useState(''),[file,setFile]=useState<File|null>(null),[textFormat,setTextFormat]=useState('txt'),[ocr,setOcr]=useState(false),[chunk,setChunk]=useState(()=>structuredClone(defaultChunkDraft)),[feature,setFeature]=useState(()=>structuredClone(defaultFeatureDraft)),[index,setIndex]=useState<IndexMode>('lexical'),[retention,setRetention]=useState(()=>structuredClone(defaultRetentionDraft)),[size,setSize]=useState(400),[overlap,setOverlap]=useState(80),[link,setLink]=useState(''),[validation,setValidation]=useState(''),[batchBusy,setBatchBusy]=useState(false)
 useEffect(()=>{onBusyChange(batchBusy);return ()=>onBusyChange(false)},[batchBusy,onBusyChange])
 const busy=action.busy||batchBusy
 function options(){
  if(!groupName.trim())throw new Error(t("请填写资料分组"))
  if(!Number.isInteger(size)||size<100||size>4000||!Number.isInteger(overlap)||overlap<0||overlap>1000||overlap>=size)throw new Error(t("片段长度为 100—4000，重叠应小于片段长度"))
  let task=retention.task_id
  if(retention.reuse_scope==='task'&&link.trim()){let url:URL;try{url=new URL(link)}catch{throw new Error(t("请粘贴研究工作区的完整链接"))}task=url.searchParams.get('session')||'';if(!task)throw new Error(t("请从研究工作区复制链接"))}
  return {chunk_policy:chunkPolicyRequest(chunk),feature_policy:featurePolicyRequest(feature),index_policy:indexPolicyRequest(index),retention_policy:retentionPolicyRequest({...retention,task_id:task})}
 }
 const batchRetention=(()=>{try{return {...retention,task_id:link?new URL(link).searchParams.get('session')||'':retention.task_id}}catch{return retention}})()
 async function save(){await action.run(async()=>{
  const policy=options();let result
  if(mode==='text'){
   if(!name.trim()||!text.trim())throw new Error(t("请填写资料名称和内容"))
   result=await collectionRequest('/api/v1/documents/sources',jsonOptions({name:name.trim(),group_name:groupName.trim(),content:text,file_ext:textFormat,metadata:{},chunk_size:size,chunk_overlap:overlap,...policy}))
  }else{
   if(!file)throw new Error(t("请选择文件"))
   if(!/\.(pdf|docx|txt|md|json)$/i.test(file.name))throw new Error(t("请选择 PDF、Word、TXT、Markdown 或 JSON 文件"))
   const form=new FormData();form.append('file',file);form.append('name',name.trim()||file.name);form.append('group_name',groupName.trim());form.append('chunk_size',String(size));form.append('chunk_overlap',String(overlap));form.append('allow_ocr',String(ocr))
   for(const [key,value]of Object.entries(policy))form.append(key+'_json',JSON.stringify(value))
   result=await collectionRequest('/api/v1/documents/upload',{method:'POST',body:form})
  }
  if(!result.source_id)throw new Error(t("暂未取得保存结果，请保留当前内容重试"))
  await onSaved();onClose()
 })}
 return <div className="collection-dialog collection-form"><CollectionTabs value={mode} items={{file:t("上传文件"),text:t("粘贴内容"),batch:t("批量导入")}} disabled={busy} onChange={next=>{setMode(next);setValidation('');action.setError('')}}/><fieldset disabled={busy}>
  <div className="collection-columns">{mode!=='batch'&&<label className="collection-field">{t("资料名称")}<input aria-label={t("资料名称")} maxLength={200} value={name} placeholder={mode==='file'?t("默认使用文件名称"):t("给这份资料起个名字")} onChange={event=>{setName(event.target.value);action.setError('')}}/></label>}<label className="collection-field">{t("放入分组")}<input aria-label={t("资料分组")} list="library-groups" maxLength={100} value={groupName} onChange={event=>{setGroupName(event.target.value);action.setError('')}}/><datalist id="library-groups">{groups.map(value=><option key={value} value={value}/>)}</datalist></label></div>
  {mode==='file'?<label className="collection-drop" onDragOver={event=>event.preventDefault()} onDrop={event=>{event.preventDefault();if(!busy)setFile(event.dataTransfer.files[0]||null)}}><Icon name="source" size={29}/><strong>{file?.name||t("选择文件，或拖到这里")}</strong><span>PDF · Word · TXT · Markdown · JSON</span><input type="file" aria-label={t("上传资料文件")} accept=".pdf,.docx,.txt,.md,.json" onChange={event=>{setFile(event.target.files?.[0]||null);action.setError('')}}/></label>:mode==='text'&&<><label className="collection-field">{t("资料内容")}<textarea aria-label={t("资料内容")} rows={7} value={text} placeholder={t("粘贴需要在研究中参考的内容")} onChange={event=>{setText(event.target.value);action.setError('')}}/></label><label className="collection-field">{t("内容格式")}<select aria-label={t("资料内容格式")} value={textFormat} onChange={event=>setTextFormat(event.target.value)}><option value="txt">{t("纯文本")}</option><option value="md">Markdown</option><option value="json">JSON</option></select></label></>}
  <label className="collection-field">{t("哪些研究可以使用")}<select aria-label={t("资料使用范围")} value={retention.reuse_scope} onChange={event=>{setRetention({...retention,reuse_scope:event.target.value as typeof retention.reuse_scope,task_id:''});setLink('');action.setError('')}}><option value="task">{t("仅指定的研究")}</option><option value="group">{t("选择这个分组的研究")}</option><option value="owner">{t("我的全部研究")}</option></select></label>
  {retention.reuse_scope==='task'&&<label className="collection-field">{t("研究链接")}<input type="url" aria-label={t("资料关联研究链接")} value={link} placeholder={t("粘贴研究工作区链接，也可以稍后绑定")} onChange={event=>{setLink(event.target.value);action.setError('')}}/>{!link&&<small>{t("未绑定时，仅可直接阅读。")}</small>}</label>}
  <details className="collection-advanced"><summary>{t("阅读与处理设置")}</summary><div><label className="collection-field">{t("资料用途")}<select aria-label={t("资料用途")} value={index} onChange={event=>{setIndex(event.target.value as IndexMode);if(event.target.value==='direct')setFeature({...feature,dense:false,sparse:false,englishStemming:false,multivector:false})}}><option value="lexical">{t("研究时可检索")}</option><option value="direct">{t("仅保存与阅读")}</option></select></label><label className="collection-checks"><input type="checkbox" checked={ocr} onChange={event=>setOcr(event.target.checked)}/>{t("识别扫描页文字")}</label><div className="collection-columns"><label className="collection-field">{t("每个片段长度")}<input aria-label={t("片段长度")} type="number" min={100} max={4000} value={size} onChange={event=>setSize(Number(event.target.value))}/></label><label className="collection-field">{t("相邻片段重叠")}<input aria-label={t("片段重叠")} type="number" min={0} max={1000} value={overlap} onChange={event=>setOverlap(Number(event.target.value))}/></label></div><details className="collection-advanced"><summary>{t("进一步设置")}</summary><div><ChunkPolicyPanel value={chunk} onChange={setChunk}/><FeaturePolicyPanel value={feature} onChange={setFeature} indexMode={index} onIndexChange={next=>{setIndex(next);if(next==='direct')setFeature({...feature,dense:false,sparse:false,englishStemming:false,multivector:false})}}/><div className="collection-columns">{(['valid_from','valid_until','purge_after'] as const).map((key,i)=><label className="collection-field" key={key}>{[t("生效时间"),t("失效时间"),t("旧版本清理时间")][i]}<input type="datetime-local" aria-label={[t("资料生效时间"),t("资料失效时间"),t("旧版本清理时间")][i]} value={retention[key]} onChange={event=>setRetention({...retention,[key]:event.target.value})}/></label>)}</div></div></details></div></details>
 </fieldset>{mode==='batch'&&<DocumentBatchIntake groupName={groupName} chunkSize={size} chunkOverlap={overlap} chunkDraft={chunk} featureDraft={feature} indexMode={index} retentionDraft={batchRetention} allowOcr={ocr} onRunningChange={setBatchBusy} validateBeforeStart={options} onSaved={onSaved}/>}
 <ActionFooter busy={busy} error={validation||action.error} onCancel={onClose} label={mode==='text'?t("保存资料"):t("上传资料")} onSave={mode==='batch'?undefined:()=>void save()} disabled={mode==='file'&&!file}/></div>
}
function DocumentDetail({source,groups,action,onChanged,initialTab}:{source:Source;groups:string[];action:ReturnType<typeof useCollectionAction>;onChanged:()=>Promise<void>;initialTab:string}){
  useLocale()

 const [tab,setTab]=useState(initialTab),[name,setName]=useState(source.name),[group,setGroup]=useState(source.group_name),[state,setState]=useState(sourceState(source)),[saved,setSaved]=useState(false),[attributes,setAttributes]=useState(()=>editableAttributes(source))
 const attributesChanged=attributeIdentity(attributes)!==attributeIdentity(editableAttributes(source))
 const content=useQuery<{text:string|null}>({queryKey:['library-reading',source.id,source.updated_at],enabled:tab==='read',queryFn:({signal})=>collectionRequest(`/api/v1/documents/sources/${source.id}/parsing?include_content=true`,{signal})})
 return <div className="collection-dialog collection-form"><div className="collection-detail-heading"><p>{source.group_name} · {format(source)}</p><span className="collection-status" data-state={sourceState(source)}>{states[sourceState(source)]||t("已保存")}</span></div><CollectionTabs value={tab} items={{read:t("阅读"),settings:t("资料设置"),records:t("处理与维护")}} disabled={action.busy} onChange={next=>{setTab(next);setSaved(false);action.setError('')}}/>
 {tab==='read'?<>{content.isPending?<p role="status">{t("读取原文…")}</p>:content.error?<CollectionEmpty title={t("暂时无法读取原文")} action={<button type="button" className="btn-ghost" onClick={()=>void content.refetch()}>{t("重新读取")}</button>}/>:content.data?.text?<div className="collection-reading" aria-label={t("资料原文")}>{content.data.text}</div>:<CollectionEmpty title={t("这份资料没有可展示的原文")}/>}</>:tab==='settings'?<><fieldset disabled={action.busy||sourceState(source)==='deleted'}><div className="collection-columns"><label className="collection-field">{t("名称")}<input aria-label={t("编辑资料名称")} maxLength={200} value={name} onChange={event=>{setName(event.target.value);setSaved(false)}}/></label><label className="collection-field">{t("分组")}<input aria-label={t("编辑资料分组")} list="edit-library-groups" maxLength={100} value={group} onChange={event=>{setGroup(event.target.value);setSaved(false)}}/><datalist id="edit-library-groups">{groups.map(value=><option key={value} value={value}/>)}</datalist></label></div><label className="collection-field">{t("状态")}<select aria-label={t("编辑资料状态")} value={state} onChange={event=>{setState(event.target.value);setSaved(false)}}><option value="active">{t("供研究使用")}</option><option value="archived">{t("归档保存")}</option>{sourceState(source)==='deleted'&&<option value="deleted">{t("已隐藏")}</option>}</select></label><details className="collection-advanced"><summary>{t("其他资料信息")}</summary><div>{attributes.map((attribute,index)=><div className="collection-attribute" key={index}><input aria-label={t("属性{0}名称", index+1)} placeholder={t("例如：作者")} value={attribute.key} onChange={event=>{setAttributes(attributes.map((item,i)=>i===index?{...item,key:event.target.value}:item));setSaved(false);action.setError('')}}/>{attribute.kind==='boolean'?<select aria-label={t("属性{0}内容", index+1)} value={attribute.value} onChange={event=>setAttributes(attributes.map((item,i)=>i===index?{...item,value:event.target.value}:item))}><option value="true">{t("是")}</option><option value="false">{t("否")}</option></select>:<input aria-label={t("属性{0}内容", index+1)} type={attribute.kind==='number'?'number':'text'} placeholder={t("填写内容")} value={attribute.value} onChange={event=>{setAttributes(attributes.map((item,i)=>i===index?{...item,value:event.target.value}:item));setSaved(false);action.setError('')}}/>}<button type="button" className="icon-button" aria-label={t("移除属性{0}", index+1)} onClick={()=>setAttributes(attributes.filter((_,i)=>i!==index))}><Icon name="close" size={15}/></button></div>)}<button type="button" className="btn-ghost" onClick={()=>setAttributes([...attributes,{key:'',value:'',kind:'string'}])}>{t("添加信息")}</button></div></details></fieldset><div className="collection-detail-actions"><button type="button" className="btn-primary" disabled={action.busy||sourceState(source)==='deleted'||!name.trim()||!group.trim()||name===source.name&&group===source.group_name&&state===source.status&&!attributesChanged} onClick={()=>void action.run(async()=>{if(attributes.some(item=>!item.key.trim()||protectedMetadata.has(item.key.trim())||item.kind==='number'&&!Number.isFinite(Number(item.value)))||new Set(attributes.map(item=>item.key.trim())).size!==attributes.length)throw new Error(t("请填写不重复的属性名称及有效内容"));const oldKeys=new Set(editableAttributes(source).map(item=>item.key));const metadata=Object.fromEntries([...Object.entries(source.metadata).filter(([key])=>!protectedMetadata.has(key)&&!oldKeys.has(key)),...attributes.map(item=>[item.key.trim(),item.kind==='number'?Number(item.value):item.kind==='boolean'?item.value==='true':item.value])]);await collectionRequest('/api/v1/documents/sources/'+source.id,jsonOptions({name:name.trim(),group_name:group.trim(),status:state,...(attributesChanged?{metadata}:{})},'PUT'));await onChanged();setSaved(true)})}>{t("保存修改")}</button><button type="button" className="btn-ghost" onClick={()=>setTab('records')}>{sourceState(source)==='deleted'?t("管理与恢复"):t("更多资料管理")}</button></div>{saved&&<p role="status" className="collection-note">{t("已保存修改")}</p>}{action.error&&<p role="alert">{uiMessage(action.error)}</p>}</>:<div className="collection-records"><details className="collection-advanced"><summary>{t("解析与原文定位")}</summary><DocumentParsingPanel sourceId={source.id} onChanged={onChanged}/></details><details className="collection-advanced"><summary>{t("资料片段")}</summary><ChunkPlanPanel key={source.updated_at} sourceId={source.id} groupName={source.group_name}/></details><details className="collection-advanced"><summary>{t("检索设置")}</summary><SourceIndexPanel key={'index-'+source.updated_at} sourceId={source.id}/></details><details className="collection-advanced"><summary>{t("内容特征")}</summary><FeatureViewPanel key={'features-'+source.updated_at} sourceId={source.id}/></details><details className="collection-advanced"><summary>{t("保存范围、版本与恢复")}</summary><SourceLifecyclePanel sourceId={source.id} onChanged={onChanged}/></details></div>}</div>
}
