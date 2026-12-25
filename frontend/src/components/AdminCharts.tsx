import type {ReactNode} from 'react'
import {useState} from 'react'
import {t,localeCode,useLocale} from '../i18n'
import {Icon} from './Interface'
import type {Counts,Group} from './adminAnalyticsTypes'

export const amount=(value:number|null|undefined)=>value==null?'—':value.toLocaleString(localeCode(),{maximumFractionDigits:2})
export const compact=(value:number)=>Intl.NumberFormat(localeCode(),{notation:'compact',maximumFractionDigits:1}).format(value)
export const percent=(value:number|null|undefined)=>value==null?'—':`${amount(value)}%`
export const duration=(seconds:number|null|undefined)=>seconds==null?'—':seconds<60?`${amount(seconds)}s`:seconds<3600?`${amount(seconds/60)}m`:`${amount(seconds/3600)}h`
export const usd=(value:number)=>`$${value.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:4})}`
export function Card({title,kicker,icon='chart',tone='amber',children,className='',action}:{title:string;kicker?:string;icon?:string;tone?:string;children:ReactNode;className?:string;action?:ReactNode}) {
 useLocale()
 return <article className={`admin-card ${className}`} data-tone={tone}><header><div><h2>{title}</h2>{kicker&&<p>{kicker}</p>}</div>{action||<span className="admin-tactile-icon"><Icon name={icon} size={22}/></span>}</header>{children}</article>
}
export function Metric({value,label,unit,note}:{value:ReactNode;label:string;unit?:string;note?:string}) {
 useLocale()
 return <div className="admin-metric"><span>{label}</span><strong>{value}{unit&&<small>{unit}</small>}</strong>{note&&<p>{note}</p>}</div>
}
export function Ring({value,label,display,tone='amber',note}:{value:number|null;label:string;display?:string;tone?:string;note?:string}) {
 useLocale()
 const bounded=value==null?0:Math.min(100,Math.max(0,value)),circumference=2*Math.PI*43
 return <div className="admin-ring" data-tone={tone}><div><svg viewBox="0 0 112 112" role="img" aria-label={`${label}：${display||percent(value)}`}><circle className="admin-ring-rim" cx="56" cy="56" r="49"/><circle className="admin-ring-track" cx="56" cy="56" r="43"/><circle className="admin-ring-value" cx="56" cy="56" r="43" strokeDasharray={`${bounded/100*circumference} ${circumference}`} transform="rotate(135 56 56)"/></svg><strong aria-hidden="true">{display||percent(value)}</strong></div><b>{label}</b>{note&&<span>{note}</span>}</div>
}
export function Meter({label,value,total,tone='amber'}:{label:string;value:number;total:number;tone?:string}) {
 useLocale()
 return <div className="admin-meter" data-tone={tone}><div><span>{label}</span><b>{amount(value)}<small> / {amount(total)}</small></b></div><progress value={value} max={Math.max(1,total)} aria-label={label}/></div>
}
export function Bars({values,labelFor=(value)=>t(value),onSelect}:{values:Counts;labelFor?:(key:string)=>string;onSelect?:(key:string)=>void}) {
 useLocale()
 const [expanded,setExpanded]=useState(false)
 const entries=Object.entries(values).sort((a,b)=>b[1]-a[1]),max=Math.max(1,...entries.map(row=>row[1]))
 if(!entries.length)return <p className="admin-empty">{t('这个范围内暂无记录')}</p>
 return <div className="admin-bars">{(expanded?entries:entries.slice(0,7)).map(([key,value],index)=><div key={key} data-tone={['amber','green','blue'][index%3]}><div>{onSelect?<button type="button" onClick={()=>onSelect(key)}>{labelFor(key)}<Icon name="arrow" size={13}/></button>:<span>{labelFor(key)}</span>}<b>{amount(value)}</b></div><div className="admin-bar-track"><i style={{width:`${value/max*100}%`}}/></div></div>)}{entries.length>7&&<button type="button" className="admin-expand-bars" aria-expanded={expanded} onClick={()=>setExpanded(value=>!value)}>{expanded?t('收起分布'):t('显示全部 {0} 项',entries.length)}<Icon name="chevron" size={13}/></button>}</div>
}
export function Trend({data,field='tasks',label,onDay}:{data:Array<{date:string;tasks:number;completed:number;tokens:number;known_cost_usd:number}>;field?:'tasks'|'completed'|'tokens'|'known_cost_usd';label:string;onDay?:(day:string)=>void}) {
 useLocale()
 if(!data.length)return <p className="admin-empty">{t('这个范围内暂无记录')}</p>
 const max=Math.max(1,...data.map(row=>row[field])),width=660,height=170,step=(width-48)/Math.max(1,data.length-1)
 const points=data.map((row,i)=>`${24+i*step},${height-26-row[field]/max*118}`)
 return <figure className="admin-trend"><svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={label}>
  {[0,1,2].map(i=><line key={i} x1="24" x2={width-24} y1={26+i*59} y2={26+i*59} className="admin-gridline"/>)}
  <path d={`M${points.join(' L')}`} className="admin-trend-line"/>
  {data.map((row,i)=><g key={row.date} role={onDay?'button':undefined} tabIndex={onDay?0:undefined} aria-label={`${row.date} ${label} ${amount(row[field])}`} onClick={()=>onDay?.(row.date)} onKeyDown={event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();onDay?.(row.date)}}}>
    <title>{row.date} · {amount(row[field])}</title><circle cx={24+i*step} cy={height-26-row[field]/max*118} r={data.length<35?4:2} className="admin-trend-dot"/>
    {(i===0||i===data.length-1||i%Math.max(1,Math.floor(data.length/5))===0)&&<text x={24+i*step} y={height-3} textAnchor="middle">{row.date.slice(5)}</text>}
  </g>)}
 </svg><figcaption>{label} · {t('点击日期查看当天')}</figcaption></figure>
}
export function GroupTable({rows,label,onSelect,showTokens=true}:{rows:Group[];label:string;onSelect?:(value:string)=>void;showTokens?:boolean}) {
 useLocale()
 return <div className="admin-table-scroll"><table className="admin-table"><thead><tr><th>{label}</th><th>{t('调用次数')}</th><th>{t('请求成功率')}</th>{showTokens&&<th>Token</th>}<th>{t('已知费用')}</th><th>P95</th></tr></thead><tbody>{rows.map(row=><tr key={row.name}><td>{onSelect?<button type="button" className="admin-table-link" onClick={()=>onSelect(row.name)}>{t(row.name)}</button>:t(row.name)}</td><td>{amount(row.calls)}</td><td>{percent(row.success_rate)}<small>{row.success}/{row.closed_calls}</small></td>{showTokens&&<td>{amount(row.tokens)}</td>}<td>{usd(row.known_cost_usd)}{row.unknown_cost_calls>0&&<small>{t('{0} 次价格未知',row.unknown_cost_calls)}</small>}</td><td>{duration(row.latency.p95_ms==null?null:row.latency.p95_ms/1000)}<small>n={row.latency.n}</small></td></tr>)}</tbody></table>{!rows.length&&<p className="admin-empty">{t('这个范围内暂无记录')}</p>}</div>
}

