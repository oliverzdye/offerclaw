import { useLayoutEffect, useRef, useState } from 'react'
import { Check, ChevronRight, ExternalLink, MessageSquare, Send, X } from 'lucide-react'
import { Link } from 'react-router-dom'
import type { ReviewRecord } from '../types'
import { recordPlatform, readOnly, type useRecordActions } from './RecordActions'
import MatchDetails from './MatchDetails'
import { platforms, platformText } from '../platforms'

export const statuses = {
  success: '投递成功', failed: '投递失败', unconfirmed: '待核实', pending: '待确认', approved: '已确认待投递',
  rejected: '已忽略', skipped: '已跳过', dry_run: '模拟投递',
}

function Status({ value }: { value: string }) {
  const label = Object.hasOwnProperty.call(statuses, value) ? statuses[value as keyof typeof statuses] : '待更新'
  return <span className="record-status" data-status={value}>{label}</span>
}

function dateTime(raw: string) {
  if (!raw) return '—'
  const normalized = raw.replace(' ', 'T')
  const date = new Date(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(normalized)
    ? normalized + '+08:00' : normalized)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  })
}

function Score({ value }: { value: number | null }) {
  if (value == null || !Number.isFinite(value)) return <>—</>
  const width = Math.min(100, Math.max(0, value))
  return (
    <span className="record-score">
      <span aria-hidden><i style={{ width: width + '%', backgroundColor: width >= 80 ? 'var(--accent-success)' : undefined }} /></span>
      {value.toFixed(1)}
    </span>
  )
}

function RecordDetail({ record: initial, close, send, verify, onUpdate }: {
  record: ReviewRecord; close: () => void; send?: () => void; verify?: () => void; onUpdate: (row: ReviewRecord) => void
}) {
  const [updated, setUpdated] = useState<ReviewRecord>()
  const [editing, setEditing] = useState(false)
  const record = updated || initial
  const ref = useRef<HTMLDialogElement>(null)
  const platform = recordPlatform(record.job_url)
  const verificationHint = platform === 'boss'
    ? '尚未确认简历是否已发送。请在 BS 查看聊天中的简历卡片，系统不会重复发送。'
    : '尚未收到明确的发送回执。请在 ' + (platform ? platforms[platform] : '招聘平台') + ' 核对投递记录或聊天中的简历卡片，系统不会重复发送。'
  const pending = record.status === 'pending'
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])

  return (
    <dialog ref={ref} className="record-detail" aria-label="投递详情" onCancel={close}
      onClick={event => { if (event.currentTarget === event.target) close() }}>
      <div>
        <div className="record-detail-heading">
          <h3>投递详情</h3>
          <button className="btn btn-ghost btn-sm" aria-label="关闭详情" onClick={close}><X size={18} /></button>
        </div>
        <div className="record-detail-content">
          <Status value={record.status} />
          <h4>{record.job_title || '未命名职位'}</h4>
          <p>{[record.company, record.location].filter(Boolean).join(' · ')}</p>
          <dl>
            <div><dt>薪资范围</dt><dd>{record.salary || '—'}</dd></div>
            <div><dt>匹配分</dt><dd><Score value={record.score} /></dd></div>
            <div><dt>所属平台</dt><dd>{platform ? platforms[platform] : '—'}</dd></div>
            <div><dt>记录时间</dt><dd>{dateTime(record.applied_at)}</dd></div>
          </dl>
          {record.status === 'unconfirmed' && <p>{platform === 'boss' && record.failure_hint
            ? platformText(record.failure_hint) : verificationHint}</p>}
          {record.status === 'failed' && record.failure_hint && <p>{platformText(record.failure_hint)}</p>}
          <MatchDetails record={record} onEditing={setEditing} onUpdate={row=>{ setUpdated(row); onUpdate(row) }}/>
          {pending && record.message && <div className="record-message"><p>招呼语</p>{record.message}</div>}
          {record.status === 'dry_run' && <p>模拟投递不会向招聘方发送消息或简历。</p>}
          {!platform && ['pending', 'approved', 'failed'].includes(record.status) && <p>此记录缺少有效的职位链接，暂时无法投递。</p>}
        </div>
        <div className="record-detail-actions">
          {platform && record.job_url && (
            <a href={record.job_url} target="_blank" rel="noreferrer" className="btn btn-secondary">
              职位原文 <ExternalLink size={15} />
            </a>
          )}
          {editing ? null : verify && !readOnly ?
            <button className="btn btn-primary" onClick={() => { close(); verify() }}>标记已投递</button>
            : send && !readOnly ? (
            <button className="btn btn-primary" onClick={() => { close(); send() }}>
              {record.status === 'failed' ? '再次投递' : pending ? '通过并投递' : '开始投递'}
            </button>
          ) : pending && !readOnly && !send && platform
            ? <Link className="btn btn-primary" to="/review">前往待确认</Link>
            : <button className="btn btn-secondary" onClick={close}>关闭</button>}
        </div>
      </div>
    </dialog>
  )
}

type Props = {
  onUpdate: (row: ReviewRecord) => void
  rows: ReviewRecord[]
  allRows?: ReviewRecord[]
  selectionPlatform?: string
  linkedDetail?: { record: ReviewRecord; close: () => void }
  count: number
  scope: 'pending' | 'failed' | 'approved' | ''
  selected: number[]
  onSelect: (ids: number[]) => void
  onSelectAll?: () => void
  actions: ReturnType<typeof useRecordActions>
  disabled: boolean
  pages: React.ReactNode
}

export default function RecordTable({
  onUpdate, rows, allRows = rows, selectionPlatform, linkedDetail, count, scope, selected, onSelect, onSelectAll, actions, disabled, pages,
}: Props) {
  const [opened, setDetail] = useState<ReviewRecord | null>(null)
  const detail = linkedDetail?.record || opened
  const review = scope === 'pending'
  const checked = new Set(selected)
  const canSelect = !!scope && !readOnly
  const selectable = (row: ReviewRecord) => row.status === scope && (review || !!recordPlatform(row.job_url))
  const selectableRows = rows.filter(selectable)
  const all = selectableRows.length > 0 && selectableRows.every(row => checked.has(row.id))
  const some = selectableRows.some(row => checked.has(row.id))
  const disabledActions = disabled || actions.locked
  const sendText = review ? '通过并投递' : scope === 'approved' ? '开始投递' : '再次投递'

  function toggle(ids: number[], remove: boolean) {
    const next = new Set(selected)
    for (const id of ids) {
      if (remove) next.delete(id)
      else next.add(id)
    }
    onSelect([...next])
  }

  function decide(ids: number[], ignore = false) {
    const wanted = new Set(ids)
    const targets = allRows.filter(row => wanted.has(row.id))
    const channels = new Set(targets.map(row => recordPlatform(row.job_url)))
    const offPage = targets.length < ids.length
    if (offPage && review) return actions.warn('有记录已处理，请刷新后重新选择。')
    if (offPage && (selectionPlatform === 'boss' || selectionPlatform === 'liepin')) channels.add(selectionPlatform)
    if (!ignore && channels.has('')) return actions.warn('部分职位缺少有效链接，请取消选择后再试。')
    if (!ignore && channels.size !== 1) return actions.warn('请选择同一平台的职位，可先按平台筛选再批量投递。')

    const channel = [...channels].map(key => key && platforms[key]).filter(Boolean).join('、')
    const companies = new Set(targets.map(row => row.company).filter(Boolean))
    const company = companies.size > 2 ? companies.size + ' 家公司' : [...companies].join('、')
    const summary = [channel, offPage ? '包含其他页的记录' : company, ids.length === 1 && targets[0]?.job_title]
      .filter(Boolean).join(' · ')
    if (ignore) actions.dismiss(ids, summary)
    else actions.send(ids, !review, summary)
  }

  return (
    <>
      <div className="record-summary">
        <span>共 <strong>{count}</strong> 条</span>
        {canSelect && (selectableRows.length > 0 || onSelectAll) && <div>
          {selectableRows.length > 0 && (
            <label>
              <input type="checkbox" className="checkbox" aria-label="选择本页" checked={all}
                ref={input => { if (input) input.indeterminate = some && !all }}
                onChange={() => toggle(selectableRows.map(row => row.id), all)} disabled={disabledActions} />
              全选本页{!review && scope === 'failed' ? '可重投' : ''}
            </label>
          )}
          {onSelectAll && <button className="record-link" disabled={disabledActions} onClick={onSelectAll}>
            {disabled ? '正在选择…' : review ? '跨页全选' : scope === 'approved' ? '跨页全选待投递' : '跨页全选可重投'}
          </button>}
        </div>}
      </div>

      <table className={'record-table' + (review ? ' is-review' : '')}>
        <thead>
          <tr>
            <th>职位 / 公司</th>
            <th>薪资</th>
            <th>匹配分</th>
            <th>{review ? '平台' : '状态'}</th>
            {!review && <th>记录时间</th>}
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(row => {
            const platform = recordPlatform(row.job_url)
            const active = checked.has(row.id)
            return (
              <tr key={row.id} className={active ? 'is-selected' : undefined}>
                <td className="record-title">
                  <div>
                    {canSelect && selectableRows.length > 0 && !selectable(row) && <span className="record-indent" />}
                    {canSelect && selectable(row) && (
                      <label>
                        <input type="checkbox" className="checkbox" aria-label={'选择 ' + row.job_title} checked={active}
                          onChange={() => toggle([row.id], active)} disabled={disabledActions} />
                      </label>
                    )}
                    <div>
                      <button className="record-job" aria-haspopup="dialog" onClick={() => setDetail(row)}
                        title={review && row.message ? '查看详情和招呼语' : '查看详情'}>
                        {row.job_title || '未命名职位'}
                        {review && row.message && <MessageSquare aria-label="含招呼语" size={13} />}
                      </button>
                      <p>{[row.company, row.location].filter(Boolean).join(' · ')}</p>
                    </div>
                  </div>
                </td>
                <td className="record-salary">{row.salary || '薪资未注明'}</td>
                <td className="record-rating"><span>匹配分 </span><Score value={row.score} />
                  {row.match && row.match.ceiling < 100 && <small>初评</small>}</td>
                <td className="record-source">
                  {review ? (platform && row.job_url
                    ? <a className="record-link" href={row.job_url} target="_blank" rel="noreferrer">
                        {platforms[platform]} <ExternalLink size={13} />
                      </a> : '无有效链接')
                    : <Status value={row.status} />}
                </td>
                {!review && <td className="record-date">{dateTime(row.applied_at)}</td>}
                <td className="record-controls">
                  <div>
                    {review && !readOnly ? <>
                      <button className="btn btn-ghost btn-sm" disabled={disabledActions}
                        onClick={() => decide([row.id], true)}>忽略</button>
                      <button className="btn btn-secondary btn-sm record-approve" disabled={disabledActions || !platform}
                        onClick={() => decide([row.id])}><Check size={15} />投递</button>
                    </> : (
                      <button className="btn btn-ghost btn-sm" aria-haspopup="dialog" aria-label={'查看详情 ' + row.job_title} onClick={() => setDetail(row)}>
                        详情 <ChevronRight size={15} />
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {pages}

      {canSelect && selected.length > 0 && (
        <div className="record-selection">
          <div>
            <strong role="status">已选 {selected.length} 条</strong>
            <button className="btn btn-ghost btn-sm" aria-label="取消全部选择" disabled={disabledActions}
              onClick={() => onSelect([])}><X size={16} /></button>
          </div>
          <div>
            {review && <button className="btn btn-secondary btn-sm" onClick={() => decide(selected, true)}
              disabled={disabledActions}>批量忽略</button>}
            <button className="btn btn-primary btn-sm" disabled={disabledActions} onClick={() => decide(selected)}>
              <Send size={15} />{sendText}
            </button>
          </div>
        </div>
      )}
      {detail && (
        <RecordDetail key={detail.id} record={detail} onUpdate={onUpdate} close={linkedDetail?.close || (() => setDetail(null))}
          verify={!disabledActions && detail.status === 'unconfirmed' ? () => actions.verify(detail) : undefined}
          send={!disabledActions && recordPlatform(detail.job_url) &&
            (review || detail.status === 'failed' || detail.status === 'approved') ? () => decide([detail.id]) : undefined} />
      )}
    </>
  )
}
