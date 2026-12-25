import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import type { ReviewRecord } from '../types'
import { readOnly } from './RecordActions'
import { platformText } from '../platforms'

type Props = {
  record: ReviewRecord
  onUpdate: (row: ReviewRecord) => void
  onEditing: (active: boolean) => void
}

export default function MatchDetails({ record, onUpdate, onEditing }: Props) {
  const { match } = record
  const pending = record.status === 'pending'
  const url = import.meta.env.BASE_URL + 'api/records/' + record.id + '/description'
  const [draft, setDraft] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const section = useRef<HTMLElement>(null)

  function edit(text: string | null) {
    setDraft(text)
    setError('')
    onEditing(text !== null)
  }

  async function request(save: boolean) {
    setBusy(true)
    setError('')
    try {
      const response = await fetch(url, save ? {
        method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({description:draft}),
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
      } else edit(data.description)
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
        <p className="match-error">低于最低匹配分 {match.threshold}，投递时会跳过。可补充资料或调整投递设置。</p>}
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
        <label>职位描述
          <textarea className="input" maxLength={12000} rows={5} disabled={busy} autoFocus
            placeholder="粘贴职位职责、技能要求和工作年限" value={draft} onChange={e=>setDraft(e.target.value)}/>
        </label>
        <p>保存后将更新匹配分和排序，不会发起投递。</p>
        <div className="match-buttons">
          <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={()=>edit(null)}>取消</button>
          <button className="btn btn-primary btn-sm" disabled={busy || (!match?.has_jd && !draft.trim())}>
            {busy ? '正在评分…' : '保存并重算'}
          </button>
        </div>
      </form>)}
    {error && <p className="match-error" role="alert">{error}</p>}
  </section>
}
