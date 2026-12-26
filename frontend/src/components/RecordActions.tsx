import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { AlertCircle, ArrowRight, CheckCircle2, Loader2, X } from 'lucide-react'
import { useStats } from '../contexts/StatsContext'
import { platforms } from '../platforms'
import type { ApplyRecord } from '../types'
import { useConfirm, useDeliveryConfirm } from './Confirm'

export const readOnly = import.meta.env.VITE_CLOUD_APPLY_UNAVAILABLE === 'true'

export function recordPlatform(url: string | null) {
  if (!url) return ''
  try {
    const { protocol, hostname, username, password } = new URL(url)
    if (protocol !== 'https:' || username || password) return ''
    if (/(^|\.)zhipin\.com$/.test(hostname)) return 'boss'
    if (/(^|\.)liepin\.com$/.test(hostname)) return 'liepin'
  } catch {
    return ''
  }
  return ''
}

type Notice = { text: string; error?: boolean; link?: 'history' | 'dashboard' }

function RecordNotice({ notice, close }: { notice: Notice; close: () => void }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    ref.current?.scrollIntoView({ block: 'nearest' })
  }, [notice])
  return (
    <div ref={ref} className={'record-notice' + (notice.error ? ' is-error' : '')} role={notice.error ? 'alert' : 'status'}>
      {notice.error ? <AlertCircle size={17} /> : <CheckCircle2 size={17} />}
      <div>
        {notice.text}
        {notice.link && (
          <Link to={notice.link === 'history' ? '/history?status=rejected' : '/dashboard'}>
            {notice.link === 'history' ? '查看已忽略' : '查看进度'} <ArrowRight size={14} />
          </Link>
        )}
      </div>
      <button className="btn btn-ghost btn-sm" aria-label="关闭提示" onClick={close}><X size={16} /></button>
    </div>
  )
}

function actionError(status: number, detail?: string) {
  // Only present known, actionable failure reasons to the user.
  if (detail === '投递模式已变化，请重新确认') return '投递模式已更改，请重新确认后再试。'
  if (detail === '岗位状态已变化，请刷新后重新选择') return '有记录已处理，请刷新列表后重新选择。'
  if (detail === '有岗位缺少有效的招聘平台链接，请重新选择') return '部分职位缺少有效链接，请取消选择后再试。'
  if (status === 400) return '请按平台筛选后重新选择，每次只能投递同一平台的职位。'
  if (status === 409) return '有任务正在进行，请等待任务结束，再刷新列表重试。'
  if (status === 503) return '暂时无法投递，请稍后重试。'
  return '无法确认处理结果，请先刷新列表，避免重复操作。'
}

type Decision = 'approved' | 'rejected' | 'retry' | 'confirmed'

export function useRecordActions(onSaved: (ids: number[]) => void, platform?: string) {
  const { dialog, confirmDelivery, checking } = useDeliveryConfirm()
  const confirm = useConfirm()
  const { refreshStats } = useStats()
  const [notice, setNotice] = useState<Notice | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const locked = checking || submitting || !!dialog || !!confirm.dialog
  const warn = (text: string) => setNotice({ text, error: true })

  async function submit(decision: Decision, ids: number[], dry_run?: boolean) {
    if (readOnly || !ids.length || submitting) return
    setSubmitting(true)
    setNotice(null)
    const retry = decision === 'retry'
    const verified = decision === 'confirmed'
    const url = verified ? 'api/records/' + ids[0] + '/confirm-delivery'
      : retry ? 'api/records/retry' : 'api/review/decision'
    try {
      const response = await fetch(import.meta.env.BASE_URL + url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: verified ? undefined : JSON.stringify({
          record_ids: ids, dry_run,
          ...(retry ? { platform: platform || undefined } : { decision }),
        }),
      })
      const data = await response.json()
      if (!response.ok || data?.success !== true) {
        warn(actionError(response.status, data?.detail))
        return
      }
      setNotice(verified ? { text:'已标记为投递成功，未重复发送简历。' } : decision === 'rejected'
        ? { text: '已忽略 ' + ids.length + ' 条记录。', link: 'history' }
        : { text: '已开始' + (dry_run ? '模拟投递' : '投递') + '，共 ' + ids.length + ' 条。', link: 'dashboard' })
      onSaved(ids)
      void refreshStats()
    } catch {
      warn(actionError(0))
    } finally {
      setSubmitting(false)
    }
  }

  function send(ids: number[], retry: boolean, summary: string) {
    if (locked || readOnly) return
    setNotice(null)
    void confirmDelivery(ids, (confirmed, dry) => submit(retry ? 'retry' : 'approved', confirmed, dry), warn, summary)
  }

  function dismiss(ids: number[], summary: string) {
    if (locked || readOnly) return
    confirm.ask({
      title: '确认忽略 ' + ids.length + ' 条记录？',
      detail: (summary ? summary + '。' : '') + '忽略后将从待确认列表移除，仍可在历史记录中查看。此操作无法撤销。',
      action: '确认忽略',
      accept: () => void submit('rejected', ids),
    })
  }

  function verify(record: ApplyRecord) {
    if (locked || readOnly) return
    const channel = recordPlatform(record.job_url)
    const name = channel ? platforms[channel] : '招聘平台'
    const summary = [record.company, record.job_title].filter(Boolean).join(' · ')
    const check = channel === 'boss'
      ? '请核对 BS 聊天中的简历卡片。如果只发了招呼语，请保留待核实状态。'
      : '请先核对 ' + name + ' 投递记录或聊天中的简历卡片。'
    confirm.ask({
      title: '已在 ' + name + ' 确认投递成功？',
      detail: (summary ? summary + '。' : '') + check + '确认后只更新本地记录，保留原投递时间，不会重新发送。',
      action: '确认已投递',
      accept: () => void submit('confirmed', [record.id]),
    })
  }

  return {
    locked, send, dismiss, verify, warn,
    clearWarning: () => setNotice(prev => prev?.error ? null : prev),
    feedback: <>
      {dialog}
      {confirm.dialog}
      {(checking || submitting) && (
        <div role="status" className="record-notice is-busy"><Loader2 size={17} className="animate-spin" />
          {checking ? '正在确认投递模式…' : '正在提交…'}
        </div>
      )}
      {notice && <RecordNotice notice={notice} close={() => setNotice(null)} />}
    </>,
  }
}
