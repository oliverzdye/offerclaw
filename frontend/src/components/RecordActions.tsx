import { apiFetch } from '../apiFetch'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { AlertCircle, ArrowRight, CheckCircle2, Loader2, X } from 'lucide-react'
import { useStats } from '../contexts/StatsContext'
import { bossLoginRequired, platforms } from '../platforms'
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
            {notice.link === 'history' ? '查看已忽略' : notice.error ? '前往工作台' : '查看进度'} <ArrowRight size={14} />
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

type Decision = 'approved' | 'rejected' | 'retry' | 'confirmed' | 'manual-sent'

export function useRecordActions(onSaved: (ids: number[]) => void) {
  const { dialog, confirmDelivery, checking } = useDeliveryConfirm()
  const confirm = useConfirm()
  const { stats, available, refreshStats } = useStats()
  const [notice, setNotice] = useState<Notice | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const locked = checking || submitting || !!dialog || !!confirm.dialog
  const warn = (text: string) => setNotice({ text, error: true })

  async function submit(decision: Decision, ids: number[], dry_run?: boolean, platform?: keyof typeof platforms) {
    if (readOnly || !ids.length || submitting) return
    setSubmitting(true)
    setNotice(null)
    const retry = decision === 'retry'
    const verified = decision === 'confirmed'
    const manual = decision === 'manual-sent'
    const url = manual ? 'api/boss/manual/' + ids[0] + '/sent'
      : verified ? 'api/records/' + ids[0] + '/confirm-delivery'
      : retry ? 'api/records/retry' : 'api/review/decision'
    try {
      const response = await apiFetch(import.meta.env.BASE_URL + url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...((retry || decision === 'approved') && stats.task_key ? {'X-Mistfold-Task':stats.task_key} : {}),
        },
        body: verified || manual ? undefined : JSON.stringify({
          record_ids: ids, dry_run,
          ...(retry ? { platform } : { decision }),
        }),
      })
      const data = await response.json()
      if (!response.ok || data?.success !== true) {
        if (response.status === 409 && data?.detail === '任务已变化，请核对当前进度后再操作') {
          setNotice({ text:'任务已变化，本次没有提交。请核对工作台进度后重新确认。', error:true, link:'dashboard' })
          void refreshStats()
          return
        }
        if (response.status === 409 && data?.detail === bossLoginRequired) {
          setNotice({ text: '尚未提交。请前往工作台，在专用 Chrome 中登录 BS 并确认后再提交。', error: true, link: 'dashboard' })
          void refreshStats()
          return
        }
        warn(manual ? '未能标记为已投递，请刷新并核对该职位的状态。' : actionError(response.status, data?.detail))
        return
      }
      setNotice(manual ? { text:'已记录手动投递，工作台未代发招呼语。' }
        : verified ? { text:'已标记为投递成功，仅更新了本地记录。' } : decision === 'rejected'
        ? { text: '已忽略 ' + ids.length + ' 条记录。', link: 'history' }
        : data.platform === 'boss' && !dry_run
        ? { text: ids.length + ' 个 BS 岗位已加入投递队列。可在工作台查看投递结果。', link: 'dashboard' }
        : { text: '已开始' + (dry_run ? '模拟投递' : '投递') + '，共 ' + ids.length + ' 条。', link: 'dashboard' })
      onSaved(ids)
      void refreshStats()
    } catch {
      warn(actionError(0))
    } finally {
      setSubmitting(false)
    }
  }

  function send(ids: number[], retry: boolean, summary: string, platform: keyof typeof platforms) {
    if (locked || readOnly) return
    if (!available || stats.task_running || stats.boss_check_phase) {
      const text = !available ? '暂时无法确认任务进度，请稍后再试。'
        : stats.boss_check_phase ? '请先在工作台确认或关闭 BS 登录窗口，再提交所选岗位。'
        : '当前任务尚未结束，请等任务结束后再提交所选岗位。'
      setNotice({ text, error:true, link:'dashboard' })
      void refreshStats()
      return
    }
    setNotice(null)
    void confirmDelivery(ids, (confirmed, dry) => submit(retry ? 'retry' : 'approved', confirmed, dry, platform),
      warn, summary, platform === 'boss')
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
      ? '请确认 BS 聊天中有你发出的模板招呼语。仅打开聊天窗口或输入草稿不算投递成功。'
      : '请先核对 ' + name + ' 投递记录或聊天中的简历卡片。'
    confirm.ask({
      title: '已在 ' + name + ' 确认投递成功？',
      detail: (summary ? summary + '。' : '') + check + '确认后只更新本地记录，保留原投递时间，不会重新发送。',
      action: '确认已投递',
      accept: () => void submit('confirmed', [record.id]),
    })
  }

  function decideManual(record: ApplyRecord, choice: 'skip' | 'sent') {
    if (locked || readOnly || !record.manual_only || record.status !== 'pending') return
    const summary = [record.company, record.job_title].filter(Boolean).join(' · ')
    const sent = choice === 'sent'
    confirm.ask({
      title: sent ? '已在 BS 手动发出招呼语？' : '确认跳过这个职位？',
      detail: (summary ? summary + '。' : '') + (sent
        ? '请在 BS 聊天中核对你发出的模板招呼语。确认后只更新本地记录，不会重复发送。'
        : '跳过后可在历史记录的「已忽略」中查看，无法撤销。'),
      action: sent ? '确认已投递' : '确认跳过',
      accept: () => void submit(sent ? 'manual-sent' : 'rejected', [record.id]),
    })
  }

  return {
    locked, send, dismiss, verify, decideManual, warn,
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
