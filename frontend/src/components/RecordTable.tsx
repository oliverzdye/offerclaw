import { useLayoutEffect, useRef, useState } from 'react'
import { Check, ChevronRight, Copy, ExternalLink, MessageSquare, Send, X } from 'lucide-react'
import { Link } from 'react-router-dom'
import type { ReviewRecord } from '../types'
import { recordPlatform, readOnly, type useRecordActions } from './RecordActions'
import { Pagination, type PaginationProps, singleChannel, useRecordRoute } from './RecordViews'
import { useConfirm } from './Confirm'
import MatchDetails, { useRecordDraft } from './MatchDetails'
import { bossFallbackGreeting, platforms, platformText, usesBossCommonGreeting } from '../platforms'
import { statuses } from '../recordStatus'

export { statuses }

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

function ManualGreeting({ message }: { message: string | null }) {
  const [copy, setCopy] = useState<'ready' | 'busy' | 'done' | 'failed'>('ready')
  async function copyGreeting() {
    if (!message) return
    setCopy('busy')
    try {
      await navigator.clipboard.writeText(message)
      setCopy('done')
    } catch {
      setCopy('failed')
    }
  }

  return <div className="record-message">
    <p>请打开 BS 职位，点击「立即沟通」并发送模板招呼语。确认已发出后，再标记已投递。工作台不会代发。</p>
    {message && <>
      <div className="manual-message">{message}</div>
      <div className="manual-copy">
        {copy === 'failed' && <span role="alert">请选中招呼语，手动复制。</span>}
        {copy === 'done' && <span role="status">已复制</span>}
        <button type="button" className="btn btn-secondary btn-sm" disabled={copy === 'busy'} onClick={copyGreeting}>
          <Copy size={15} />复制招呼语
        </button>
      </div>
    </>}
  </div>
}

function RecordDetail({ record: initial, close, send, verify, manual, onUpdate, review }: {
  record: ReviewRecord; close: () => void; send?: () => void; verify?: () => void; onUpdate: (row: ReviewRecord) => void
  manual?: (choice: 'skip' | 'sent') => void
  review: boolean
}) {
  const [updated, setUpdated] = useState<ReviewRecord>()
  const { draft, updateDraft, recovered, dirty } = useRecordDraft(initial)
  const editing = draft !== null
  const confirm = useConfirm()
  function requestClose() {
    if (!dirty) return close()
    confirm.ask({
      title: '放弃未保存的职位描述？',
      detail: '关闭后，本次修改会丢失。取消可继续编辑。',
      action: '放弃修改',
      accept: () => { updateDraft(null); close() },
    })
  }
  const record = updated || initial
  const ref = useRef<HTMLDialogElement>(null)
  const platform = recordPlatform(record.job_url)
  const verificationHint = platform === 'boss'
    ? '请在 BS 聊天中核实招呼语是否已发出，系统不会重复发送。'
    : '尚未收到明确的发送回执。请在 ' + (platform ? platforms[platform] : '招聘平台') + ' 核对投递记录或聊天中的简历卡片，系统不会重复发送。'
  const pending = record.status === 'pending'
  const boss = platform === 'boss'
  const beforeSend = pending || record.status === 'approved' || record.status === 'failed'
  const showGreeting = boss ? beforeSend || record.status === 'unconfirmed' || record.status === 'success' : pending
  const fallback = boss && beforeSend && usesBossCommonGreeting(record.message)
  const template = fallback ? bossFallbackGreeting : record.message
  const greetingLabel = !boss ? '招呼语' : record.status === 'success' ? '已发送的招呼语'
    : record.status === 'unconfirmed' ? '待核对的招呼语'
    : fallback ? '备用招呼语' : '自定义招呼语'
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    dialog.querySelector('textarea')?.focus()
    return () => dialog.close()
  }, [])

  return (
    <dialog ref={ref} className="record-detail" aria-label="投递详情"
      onCancel={event => {
        if (event.target !== event.currentTarget) return
        event.preventDefault()
        requestClose()
      }}
      onClick={event => { if (event.currentTarget === event.target) requestClose() }}>
      {confirm.dialog}
      <div>
        <div className="record-detail-heading">
          <h3>投递详情</h3>
          <button className="btn btn-ghost btn-sm" aria-label="关闭详情" onClick={requestClose}><X size={18} /></button>
        </div>
        <div className="record-detail-content">
          <Status value={record.status} />
          <h4>{record.job_title || '未命名职位'}</h4>
          <p>{[record.company, record.location].filter(Boolean).join(' · ')}</p>
          <dl>
            <div><dt>薪资范围</dt><dd>{record.salary || '—'}</dd></div>
            <div><dt>匹配分</dt><dd><Score value={record.score} /></dd></div>
            <div><dt>所属平台</dt><dd>{platform ? platforms[platform] : '—'}</dd></div>
            <div><dt>{pending ? '加入时间' : '记录时间'}</dt><dd>{dateTime(record.applied_at)}</dd></div>
          </dl>
          {record.status === 'unconfirmed' && <p>{platform === 'boss' && record.failure_hint
            ? platformText(record.failure_hint) : verificationHint}</p>}
          {['failed', 'skipped'].includes(record.status) && record.failure_hint && <p>{platformText(record.failure_hint)}</p>}
          {manual && <ManualGreeting message={template} />}
          {record.manual_only && record.status === 'success' && <p>此职位已由你手动标记为投递成功。</p>}
          <MatchDetails record={record} draft={draft} recovered={recovered} onDraft={updateDraft}
            onUpdate={row=>{ setUpdated(row); onUpdate(row) }}/>
          {!manual && showGreeting && template && <div className="record-message">
            <p>{greetingLabel}</p>{template}
            {fallback && <p className="mt-2">优先发送 BS「常用语」第一条，弹窗无常用语时发送上面的内容。</p>}
          </div>}
          {record.status === 'dry_run' && <p>模拟投递不会向招聘方发送消息或简历。</p>}
          {!platform && ['pending', 'approved', 'failed'].includes(record.status) && <p>此记录缺少有效的职位链接，暂时无法投递。</p>}
        </div>
        <div className="record-detail-actions">
          {manual && !editing && <>
            <button className="btn btn-ghost" onClick={() => { close(); manual('skip') }}>跳过</button>
            <button className="btn btn-secondary" onClick={() => { close(); manual('sent') }}>标记已投递</button>
          </>}
          {platform && record.job_url && (
            <a href={record.job_url} target="_blank" rel="noopener noreferrer" className={manual ? 'btn btn-primary' : 'btn btn-secondary'}>
              {manual ? '打开职位' : '职位原文'} <ExternalLink size={15} />
            </a>
          )}
          {editing || manual ? null : verify && !readOnly ?
            <button className="btn btn-primary" onClick={() => { close(); verify() }}>标记已投递</button>
            : send && !readOnly ? (
            <button className="btn btn-primary" onClick={() => { close(); send() }}>
              {record.status === 'failed' ? '再次投递' : pending ? '通过并投递' : '开始投递'}
            </button>
          ) : pending && !review && !readOnly && !send
            ? <Link className="btn btn-primary" to={'/review?record=' + record.id}>前往待确认</Link>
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
  selectionChannels?: ReadonlyMap<number, ReturnType<typeof recordPlatform>>
  linkedDetail?: ReviewRecord
  selectByPlatform?: boolean
  count: number
  scope: 'pending' | 'failed' | 'approved' | ''
  selected: number[]
  onSelect: (ids: number[]) => void
  onSelectAll?: () => void
  actions: ReturnType<typeof useRecordActions>
  disabled: boolean
  pagination: PaginationProps
}

export default function RecordTable({
  onUpdate, rows, allRows = rows, selectionChannels, linkedDetail, selectByPlatform, count, scope, selected, onSelect, onSelectAll, actions, disabled, pagination,
}: Props) {
  const { recordId, open, close } = useRecordRoute(scope === 'pending' ? pagination.page : undefined)
  const detail = linkedDetail || rows.find(row => row.id === recordId)
  const table = useRef<HTMLTableElement>(null)
  const lastDetail = useRef<number>()
  useLayoutEffect(() => {
    const previous = lastDetail.current
    lastDetail.current = detail?.id
    if (!previous || detail) return
    // A deep link has no opener for the browser to focus when the dialog closes.
    const row = table.current?.querySelector('tr[data-record="' + previous + '"]')
    if (!row || row.contains(document.activeElement)) return
    row.querySelector<HTMLButtonElement>('.record-job')?.focus({ preventScroll: true })
    row.scrollIntoView({ block: 'center' })
  }, [detail])
  const review = scope === 'pending'
  const checked = new Set(selected)
  const canSelect = !!scope && !readOnly
  const selectable = (row: ReviewRecord) => !row.manual_only && row.status === scope && (review || !!recordPlatform(row.job_url))
  const selectableRows = rows.filter(selectable)
  const all = selectableRows.length > 0 && selectableRows.every(row => checked.has(row.id))
  const some = selectableRows.some(row => checked.has(row.id))
  const disabledActions = disabled || actions.locked
  const sendText = review ? '通过并投递' : scope === 'approved' ? '开始投递' : '再次投递'
  const selectedElsewhere = selected.length - rows.filter(row => checked.has(row.id)).length
  const selectionBar = useRef<HTMLDivElement>(null)
  const byPlatform: Record<keyof typeof platforms, number[]> = { boss: [], liepin: [] }
  const known = new Map(allRows.map(row => [row.id, row]))
  if (linkedDetail) known.set(linkedDetail.id, linkedDetail)
  function channelOf(id: number) {
    const row = known.get(id)
    return row ? recordPlatform(row.job_url) : selectionChannels?.get(id) || ''
  }
  for (const id of selected) {
    const channel = channelOf(id)
    if (channel) byPlatform[channel].push(id)
  }
  const invalid = selected.length - byPlatform.boss.length - byPlatform.liepin.length
  const needsChannel = !!invalid || !!(byPlatform.boss.length && byPlatform.liepin.length)
  useLayoutEffect(() => {
    const bar = selectionBar.current
    const active = document.activeElement
    if (!bar || !(active instanceof HTMLElement) || bar.contains(active) ||
        !bar.closest('.record-panel')?.contains(active)) return
    const target = active.closest('.record-summary') && bar.parentElement?.querySelector('.record-job') || active
    const overlap = target.getBoundingClientRect().bottom - bar.getBoundingClientRect().top
    if (overlap > 0) window.scrollBy(0, overlap + 12)
  }, [selected.length, needsChannel, selectedElsewhere])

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
    const targets = ids.flatMap(id => known.get(id) || [])
    if (targets.some(row => row.manual_only)) return actions.warn('手动导入的职位请在详情中单独处理。')
    const channels = new Set(ids.map(channelOf))
    const missing = targets.length < ids.length
    if (missing && review) return actions.warn('有记录已处理，请刷新后重新选择。')
    if (!ignore && channels.has('')) return actions.warn('部分职位缺少有效链接，请取消选择后再试。')
    if (!ignore && channels.size !== 1) return actions.warn('请选择同一平台的职位，可先按平台筛选再批量投递。')

    const [platform] = channels
    const channel = [...channels].map(key => key && platforms[key]).filter(Boolean).join('、')
    const companies = new Set(targets.map(row => row.company).filter(Boolean))
    const company = companies.size > 2 ? companies.size + ' 家公司' : [...companies].join('、')
    const elsewhere = ids.length - rows.filter(row => wanted.has(row.id)).length
    const summary = [channel, missing ? '' : company, ids.length === 1 && targets[0]?.job_title,
      elsewhere > 0 && !linkedDetail && '含其他页 ' + elsewhere + ' 条']
      .filter(Boolean).join(' · ')
    if (ignore) actions.dismiss(ids, summary)
    else if (platform) actions.send(ids, !review, summary, platform)
  }

  const dialog = detail && (
    <RecordDetail key={detail.id} record={detail} review={review} onUpdate={onUpdate} close={close}
      manual={detail.manual_only && detail.status === 'pending' && !readOnly && !disabledActions
        ? choice => actions.decideManual(detail, choice) : undefined}
      verify={!disabledActions && !detail.manual_only && detail.status === 'unconfirmed' ? () => actions.verify(detail) : undefined}
      send={!disabledActions && !detail.manual_only && recordPlatform(detail.job_url) &&
        (review || detail.status === 'failed' || detail.status === 'approved') ? () => decide([detail.id]) : undefined} />
  )
  if (!rows.length) return dialog

  return (
    <>
      <div className="record-summary">
        <span>共 <strong>{count}</strong> 条</span>
        <Pagination {...pagination} jump />
        {canSelect && (selectableRows.length > 0 || onSelectAll || selectByPlatform) && <div>
          {selectableRows.length > 0 && (
            <label>
              <input type="checkbox" className="checkbox" aria-label="选择本页" checked={all}
                ref={input => { if (input) input.indeterminate = some && !all }}
                onChange={() => toggle(selectableRows.map(row => row.id), all)} disabled={disabledActions} />
              全选本页{!review && scope === 'failed' ? '可重投' : ''}
            </label>
          )}
          {selectByPlatform && <span>筛选平台后可跨页全选</span>}
          {onSelectAll && <button className="record-link" disabled={disabledActions} onClick={onSelectAll}>
            {disabled ? '正在选择…' : review ? '跨页全选' : scope === 'approved' ? '跨页全选待投递' : '跨页全选可重投'}
          </button>}
        </div>}
      </div>

      <table ref={table} className={'record-table' + (review ? ' is-review' : '')}>
        <thead>
          <tr>
            <th>职位 / 公司</th>
            {review && <th className="date-column">加入时间</th>}
            <th className="salary-column">薪资</th>
            <th className="score-column">匹配分</th>
            <th className="source-column">{review ? '平台' : '状态'}</th>
            {!review && <th className="date-column">记录时间</th>}
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(row => {
            const platform = recordPlatform(row.job_url)
            const active = checked.has(row.id)
            return (
              <tr key={row.id} data-record={row.id} className={active ? 'is-selected' : undefined}>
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
                      <button className="record-job" aria-haspopup="dialog" disabled={disabledActions} onClick={() => open(row.id)}
                        title={review && row.message ? '查看详情和招呼语' : '查看详情'}>
                        {row.job_title || '未命名职位'}
                        {review && row.message && <MessageSquare aria-label="含招呼语" size={13} />}
                      </button>
                      <p>{[!review && !singleChannel && platform && platforms[platform], row.company, row.location]
                        .filter(Boolean).join(' · ')}</p>
                    </div>
                  </div>
                </td>
                {review && <td className="record-date"><span>加入时间 </span>{dateTime(row.applied_at)}</td>}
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
                    {row.manual_only && row.status === 'pending' && !readOnly ? (
                      <button className="btn btn-secondary btn-sm record-approve" aria-haspopup="dialog"
                        disabled={disabledActions} onClick={() => open(row.id)}>手动处理{review && <ChevronRight size={15} />}</button>
                    ) : review && !readOnly ? <>
                      <button className="btn btn-ghost btn-sm" disabled={disabledActions}
                        onClick={() => decide([row.id], true)}>忽略</button>
                      <button className="btn btn-secondary btn-sm record-approve" disabled={disabledActions || !platform}
                        onClick={() => decide([row.id])}><Check size={15} />投递</button>
                    </> : (
                      <button className="btn btn-ghost btn-sm" aria-haspopup="dialog" disabled={disabledActions}
                        aria-label={'查看详情 ' + row.job_title} onClick={() => open(row.id)}>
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
      <Pagination {...pagination} />

      {canSelect && selected.length > 0 && (
        <div ref={selectionBar} className={'record-selection' + (needsChannel ? ' is-split' : '')}>
          <div>
            <strong role="status">已选 {selected.length} 条</strong>
            {needsChannel ? <span>{invalid ? invalid + ' 条无有效链接' : '请分平台投递'}</span>
              : selectedElsewhere > 0 && <span>含其他页 {selectedElsewhere} 条</span>}
            <button className="btn btn-ghost btn-sm" aria-label="取消全部选择" disabled={disabledActions}
              onClick={() => onSelect([])}><X size={16} /></button>
          </div>
          <div>
            {review && <button className="btn btn-secondary btn-sm" onClick={() => decide(selected, true)}
              disabled={disabledActions}>批量忽略</button>}
            {needsChannel ? (Object.keys(platforms) as (keyof typeof platforms)[]).map(key => byPlatform[key].length > 0 && (
              <button key={key} className="btn btn-secondary btn-sm record-retain" disabled={disabledActions}
                onClick={() => onSelect(byPlatform[key])}>仅选 {platforms[key]} · {byPlatform[key].length}</button>
            )) : <button className="btn btn-primary btn-sm" disabled={disabledActions} onClick={() => decide(selected)}>
              <Send size={15} />{sendText}
            </button>}
          </div>
        </div>
      )}
      {dialog}
    </>
  )
}
