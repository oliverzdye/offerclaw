import { apiFetch } from '../apiFetch'
import { createContext, useContext, useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import type { ReviewRecord } from '../types'
import { readOnly } from './RecordActions'
import { platformText } from '../platforms'

type Draft = { original: string; text: string }
const Drafts = createContext<Map<number, Draft> | null>(null)

// Scoped to the signed-in workspace. Neither the URL nor browser storage receives job text.
export function RecordDraftProvider({ children }: { children: ReactNode }) {
  const [drafts] = useState(() => new Map<number, Draft>())
  return <Drafts.Provider value={drafts}>{children}</Drafts.Provider>
}

export function useRecordDraft(record: ReviewRecord) {
  const drafts = useContext(Drafts)
  const [initial] = useState(() => record.status === 'pending' && !readOnly ? drafts?.get(record.id) : undefined)
  const [draft, setDraft] = useState<Draft | null>(initial || null)

  function updateDraft(next: Draft | null) {
    if (next && next.text !== next.original) drafts?.set(record.id, next)
    // A response arriving after Back must not wipe edits made after reopening the job.
    else if (draft && drafts?.get(record.id) === draft) drafts.delete(record.id)
    setDraft(next)
  }
  return {draft, updateDraft, recovered: draft === initial, dirty: draft?.text !== draft?.original}
}

type Props = {
  record: ReviewRecord
  onUpdate: (row: ReviewRecord) => void
  draft: Draft | null
  recovered: boolean
  onDraft: (value: Draft | null) => void
}

export default function MatchDetails({ record, onUpdate, draft, recovered, onDraft }: Props) {
  const { match } = record
  const pending = record.status === 'pending'
  const url = import.meta.env.BASE_URL + 'api/records/' + record.id + '/description'
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const section = useRef<HTMLElement>(null)

  function edit(text: string | null) {
    onDraft(text === null ? null : {original: text, text})
    setError('')
  }

  async function request(save: boolean) {
    setBusy(true)
    setError('')
    try {
      const response = await apiFetch(url, save ? {
        method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({description:draft?.text}),
      } : {})
      if (!response.ok) {
        setError(response.status === 409 ? '请在任务结束后刷新列表，再保存描述。' : '请刷新列表，确认职位仍待确认。')
        return
      }
      const data = await response.json()
      if (save) {
        onUpdate(data)
        edit(null)
        section.current?.scrollIntoView({block:'start'})
      } else edit(data.description || '')
    } catch {
      setError('连接中断，请检查网络后重试。')
    } finally {
      setBusy(false)
    }
  }

  if (!match && (!pending || readOnly)) return null
  return <section className="match-detail" aria-label="匹配分析" ref={section}>
    {match && <>
      <div className="match-heading">
        <h5>匹配依据</h5>
        <span>{match.ceiling < 100 ? '初评 · 最高 ' + match.ceiling + ' 分' : '简历与职位描述对照'}</span>
      </div>
      {pending && record.score != null && record.score < match.threshold &&
        <p className="match-error">低于最低匹配分 {match.threshold}。{record.manual_only
          ? '请核对职位要求后再决定是否投递。' : '投递时会跳过。可补充资料或调整投递设置。'}</p>}
      {match.parts.map(part => <div className="match-factor" key={part.label}>
        <div>{part.label}<p>{platformText(part.reason)}</p></div>
        <span>{part.points} <small>/ {part.limit}</small></span>
      </div>)}
      {!!match.gaps.length && <div className="match-gaps">
        <h5>待核实</h5>
        <ul>{match.gaps.map(gap => <li key={gap}>{platformText(gap)}</li>)}</ul>
      </div>}
    </>}
    {pending && !readOnly && (draft === null ?
      <div className="match-buttons">
        {match && !match.has_resume && <Link to="/config?tab=apply" className="record-link">上传简历</Link>}
        <button className="record-link" disabled={busy} onClick={()=>void request(false)}>
          {match?.has_jd ? '编辑职位描述' : '补充职位描述'}
        </button>
      </div> :
      <form onSubmit={event=>{event.preventDefault(); void request(true)}}>
        {recovered && <p role="status" className="record-draft">已恢复未保存的职位描述。刷新或退出登录后会清除草稿。</p>}
        <label>职位描述
          <textarea className="input" maxLength={12000} rows={5} disabled={busy} autoFocus
            placeholder="粘贴职位职责、技能要求和工作年限" value={draft.text}
            onChange={e => onDraft({...draft, text:e.target.value})}/>
        </label>
        <p>保存后将更新匹配分和排序，不会发起投递。</p>
        <div className="match-buttons">
          <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={()=>edit(null)}>取消</button>
          <button className="btn btn-primary btn-sm" disabled={busy || (!match?.has_jd && !draft.text.trim())}>
            {busy ? '正在评分…' : '保存并重算'}
          </button>
        </div>
      </form>)}
    {error && <p className="match-error" role="alert">{error}</p>}
  </section>
}
