import { useRef, useState } from 'react'
import { t, systemMessage } from '../i18n'

type Choice = 'narrow' | 'search' | 'sources'

export interface Discussion {
  id: string
  question: string
  items: Array<{
    claim_id: string
    text: string
    reason: string
    passages: Array<{citation_id: number; quote: string}>
  }>
  actions: Choice[]
}

export type DiscussionReply = {discussion_id: string} & (
  {reply: string} | {request_id: string} & ({search_query: string} | {add_source_urls: string[]})
)

export default function EvidenceDiscussion({discussion, busy, onReply}: {
  discussion: Discussion
  busy: boolean
  onReply: (reply: DiscussionReply) => void
}) {
  const [choice, setChoice] = useState(discussion.actions[0])
  const [drafts, setDrafts] = useState({narrow:'', search:'', sources:''})
  const retry = useRef<{key:string; id:string}>()
  const labels = {narrow:t('收窄结论'), search:t('继续检索'), sources:t('补充来源')}
  const questions = {
    narrow:t('你希望保留哪些有原文支持的研究对象、条件或结论？'),
    search:t('希望用什么关键词继续公开检索？'),
    sources:t('补充公开论文或资料链接'),
  }
  const text = drafts[choice] || ''
  const links = [...new Set(text.split(/\r?\n/).map(line => line.trim()).filter(Boolean))]
  const valid = choice !== 'sources' ? !!text.trim() : links.length > 0 && links.length <= 5 && links.every(link => {
    try {
      const url = new URL(link)
      return url.protocol === 'https:' && !url.username && !url.password
    } catch { return false }
  })
  function submit() {
    if (!valid || busy || !discussion.actions.includes(choice)) return
    const discussion_id = discussion.id
    if (choice === 'narrow') {
      onReply({discussion_id, reply:text.trim()})
      return
    }
    const payload = choice === 'sources' ? {add_source_urls:links} : {search_query:text.trim()}
    const key = JSON.stringify(payload)
    if (retry.current?.key !== key) retry.current = {key,id:crypto.randomUUID()}
    onReply({discussion_id,request_id:retry.current.id,...payload})
  }
  return (
    <form className="stop-diagnosis evidence-discussion" onSubmit={event => { event.preventDefault(); submit() }}>
      <h3 role="heading" aria-live="polite">{systemMessage(discussion.question)}</h3>
      <ul>
        {discussion.items.map((item,index) => {
          const evidence = <>
            <span>{item.reason}</span>
            {item.passages.map((passage,i) => (
              <blockquote key={i}><strong>[{passage.citation_id}]</strong> <q>{passage.quote}</q></blockquote>
            ))}
          </>
          return <li key={item.claim_id}>
            {index === 0 ? <><p>{item.text}</p>{evidence}</> :
              <details><summary>{item.text}</summary>{evidence}</details>}
          </li>
        })}
      </ul>
      <fieldset disabled={busy}>
        <legend>{t('你的答复用于确定研究方向，结论仍需核对原文。')}</legend>
        <div className="run-control-actions">
          {discussion.actions.map(action => (
            <label key={action}>
              <input type="radio" name="direction" checked={choice === action} onChange={() => setChoice(action)} />
              {labels[action]}
            </label>
          ))}
        </div>
        {choice && <label className="choice-field">
          <span>{questions[choice]}</span>
          <textarea value={text} rows={3} maxLength={choice === 'sources' ? 10240 : choice === 'search' ? 300 : 1000}
            onChange={event => setDrafts({...drafts, [choice]:event.target.value})}/>
        </label>}
        {choice === 'sources' && <small>{t('每行一个 HTTPS 链接，最多五个。')}</small>}
        {choice === 'sources' && text.trim() && !valid && <p role="alert">{t('请检查链接，勿包含账号密码。')}</p>}
      </fieldset>
      <button type="submit" className="btn-primary" disabled={busy || !valid}>
        {busy ? t('正在继续…') : t('答复并继续')}
      </button>
    </form>
  )
}
