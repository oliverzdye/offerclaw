import { apiFetch } from '../../apiFetch'
import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  AlertCircle, ArrowRight, ExternalLink, CheckCircle2, ListFilter, Loader2, LogIn, Pause, Play, Plus, RotateCcw, ShieldCheck, Square, X,
} from 'lucide-react'
import Choice from '../../components/Choice'
import { progressWarning, useConfirm } from '../../components/Confirm'
import { useStats } from '../../contexts/StatsContext'
import { useTaskSelection } from '../../contexts/TaskSelection'
import { FirstSteps, SearchSummary, settingsUrl } from './SearchSummary'
import { api, parseList, singleChannel, cloud as readOnly, type AppConfig } from '../config/model'
import type { TaskConfig } from '../../types'
import { bossCheckHint, bossPagePrompt, bossListing, bossProgress, deliveryResult, needsDeliveryCheck } from '../../taskStatus'
import { bossLoginRequired, platformOptions, platforms, platformText } from '../../platforms'

const phases: Record<string, string> = {
  starting: '正在准备任务', authenticating: '正在检查登录状态', waiting_login: '请先完成登录',
  searching: '正在搜索', applying_approved: '正在处理已确认事项', applying: '正在提交',
  paused: '任务已暂停', running: '任务进行中', stopped: '任务已停止', completed: '本轮任务已完成',
}
type Task = TaskConfig & { review_first: boolean }
type Action = 'start' | 'pause' | 'resume' | 'stop' | 'restart-last' | 'confirm-login' | 'check' | 'check-confirm' | 'check-close' | 'manual'
const feedback: Record<Action,string> = {
  start: '已开始新任务', pause: '任务已暂停', resume: '任务已继续', stop: '任务已停止',
  'restart-last': '已恢复上次任务', 'confirm-login': '已确认登录', check: '登录状态正常',
  'check-confirm':'已确认 BS 登录成功，未启动任务。', 'check-close':'已关闭 BS 专用窗口',
  manual:'已确认 BS 登录成功，未启动任务。',
}

export function TaskPanel({ revision, reload, empty }: {revision: number; reload: () => void; empty:boolean}) {
  const { stats, available, refreshStats } = useStats()
  const { ask, dialog } = useConfirm()
  const [search, setSearch] = useSearchParams()
  const [config, setConfig] = useState<AppConfig>()
  const [failed, setFailed] = useState(false)
  const { preset, setPreset, channel, setChannel } = useTaskSelection()
  const [busy, setBusy] = useState<Action>()
  const [note, setNote] = useState<{text:string; error?:boolean; loginSuccess?:boolean}>()

  useEffect(() => {
    const controller = new AbortController()
    setFailed(false)
    apiFetch(api + 'config', {signal: controller.signal, cache: 'no-store'})
      .then(res => res.ok ? res.json() : Promise.reject())
      .then((data: AppConfig) => {
        if (!data.apply || !data.filter?.salary_range || !data.search?.job_presets) throw new Error()
        if (!controller.signal.aborted) setConfig(data)
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [revision])
  useEffect(() => {
    if (!note || note.error) return
    const timer = window.setTimeout(() => setNote(undefined), 4000)
    return () => clearTimeout(timer)
  }, [note])
  const presets = config?.search.job_presets.filter(item => item.keywords.trim()) || []
  const routePreset = search.get('preset')
  const requested = routePreset || preset
  useEffect(() => {
    if (routePreset) setPreset(routePreset)
  }, [routePreset, setPreset])
  const checkpoint = stats.current_platform === 'boss' && stats.interrupted_task_resumable
    && stats.task_progress?.stage === 'search' ? stats.task_progress : null
  const matching = checkpoint ? presets.filter(p => p.city_name === checkpoint.city
    && parseList(p.keywords).includes(checkpoint.keyword)) : []
  const savedPlan = presets.find(p => p.id === checkpoint?.preset_id) || (matching.length === 1 ? matching[0] : undefined)
  const selected = presets.find(p => p.id === (requested || savedPlan?.id || config?.search.default_job_preset_id)) || presets[0]
  const missing = !!requested && requested !== selected?.id
  const settings = (tab: 'apply' | 'filter') => settingsUrl(tab, missing ? undefined : selected?.id)
  const dry = config?.apply.dry_run === true
  const localBoss = !readOnly && !singleChannel
  const checking = localBoss && stats.boss_check_phase
  const bossRunning = !readOnly && stats.current_platform === 'boss' && stats.task_running
  const loginBlank = bossRunning && stats.task_phase === 'waiting_boss_login_blank'
  const loginReturn = bossRunning && stats.task_phase === 'waiting_boss_return'
  const initialLogin = loginBlank || loginReturn || (bossRunning && stats.task_phase === 'waiting_boss_login')
  const waiting = stats.waiting_for_login || !!checking || initialLogin
  const paused = stats.task_paused
  const running = stats.task_running || waiting || paused
  // Checking the dedicated browser must not hide or invalidate the saved task.
  const hasCheckpoint = stats.interrupted_task_resumable && !stats.task_running && !stats.waiting_for_login && !paused
  const canResume = hasCheckpoint && !running
  const bossInterrupted = !running && stats.current_platform === 'boss' && stats.task_phase === 'interrupted'
  const lastBossTask = stats.current_platform === 'boss' && stats.task_phase !== 'idle'
  const platform = singleChannel ? 'liepin' : channel || (lastBossTask || config?.search.platform === 'boss' ? 'boss' : 'liepin')
  // Reconnecting to an idle service must not switch the displayed channel
  // back to LP while the user is starting another BS search.
  useEffect(() => {
    if (lastBossTask && !channel && localBoss) setChannel('boss')
  }, [lastBossTask, channel, localBoss, setChannel])
  const review = config?.apply.require_confirmation !== false || (platform === 'boss' && config?.search.boss_review_first !== false)
  const interrupted = canResume || bossInterrupted
  const manualSearch = interrupted && stats.current_platform === 'liepin' && stats.manual_search_url
  const taskMessage = platformText(stats.task_message || '')
  const needsBossLogin = localBoss && (stats.boss_login_page_lost
    ?? (stats.current_platform === 'boss' && stats.task_phase === 'interrupted' && taskMessage.startsWith('BS 登录页未能保持打开')))
  const blockStart = platform === 'boss' && needsBossLogin
  const lostLoginPage = needsBossLogin && (checking === 'blank' || (!running
    && (bossInterrupted || (!interrupted && platform === 'boss'))))
  const returned = lostLoginPage && checking === 'blank' && stats.boss_entry_returned === true
  const needsAction = waiting || paused || interrupted || lostLoginPage || needsDeliveryCheck(stats)
  const sessionOpen = localBoss && !running && stats.boss_session_open
  const offerManual = localBoss && !needsBossLogin && !sessionOpen && bossInterrupted && /空白|手动登录/.test(taskMessage)
  const verifying = waiting && stats.current_platform === 'boss' && stats.task_phase === 'waiting_verification'
  const pagePrompt = bossRunning && waiting && bossPagePrompt(stats.task_phase, taskMessage)
  const deliveryHint = interrupted && stats.current_platform === 'liepin' && [
    'LP 职位页未能加载，请查看职位原文后再恢复任务。',
    '未能确认 LP 登录状态，请重新登录后再恢复任务。',
    '请先在 LP 完成安全验证，再恢复任务。',
  ].find(hint => hint === taskMessage)
  const directLinks = !running && !readOnly && !missing && platform === 'liepin' && selected?.liepin_links
  const locked = !!busy || !available
  const first = !selected && !running
  const pending = stats.pending_review_count
  const latest = !readOnly && !singleChannel && ['review_pending', 'idle'].includes(stats.task_phase) ? stats.latest_pending_review_count : null
  const currentOnly = latest != null && latest > 0
  const approved = stats.resumable_approved_count
  const progress = localBoss && stats.current_platform === 'boss'
    && (bossRunning || hasCheckpoint) ? stats.task_progress : null
  const saved = progress && bossProgress(progress, hasCheckpoint)
  const approvedDelivery = bossRunning && progress?.mode === 'approved' && !progress.dry_run
  const result = !readOnly && !running && !interrupted && !lostLoginPage && deliveryResult(stats)
  const verify = !running && !lostLoginPage && needsDeliveryCheck(stats)
  const canBrowse = returned && platform === 'boss' && !stats.task_running && !paused && !stats.waiting_for_login
    && stats.task_phase !== 'waiting_verification' && !/限制访问|安全验证/.test(taskMessage)
    && !locked && !note?.error
  const listing = canBrowse && (hasCheckpoint
    ? checkpoint && checkpoint.page <= checkpoint.max_pages && checkpoint.completed_pages < checkpoint.total_pages
      && bossListing(checkpoint.keyword, checkpoint.city, checkpoint.page)
    : !stats.task_progress && !missing && selected && !failed
      && bossListing(parseList(selected.keywords)[0], selected.city_name, 1))

  async function execute(action: Action, task?: Task | {resume_key: string | null}) {
    if (locked) return
    setBusy(action)
    setNote(undefined)
    try {
      const check = action === 'manual' ? 'manual' : action === 'check' ? 'open' : action === 'check-confirm' ? 'confirm'
        : action === 'check-close' ? 'close' : null
      const res = await apiFetch(api + (check ? 'boss/check' : 'task/' + action), {
        method: 'POST', headers: {
          'Content-Type':'application/json',
          ...(!check && stats.task_key ? {'X-Mistfold-Task':stats.task_key} : {}),
          ...(action === 'confirm-login' && initialLogin ? {'X-BS-Login-Phase':'initial'} : {}),
        },
        body: JSON.stringify(check ? {action:check} : task),
      })
      if (res.status === 401) return window.location.reload()
      const result = res.ok || res.status === 409 ? await res.json().catch(() => null) : null
      if (result?.waiting === true && (action === 'check' || action === 'manual'
        || (action === 'check-confirm' && result.status === 'blank'))) return
      if (!res.ok || result?.success !== true) {
        const text = res.status === 409 && result?.detail === '任务已变化，请核对当前进度后再操作'
          ? '任务已变化，本次操作未执行。请核对当前进度。'
          : res.status === 409 && result?.detail === bossLoginRequired ? bossLoginRequired
          : res.status === 409 && result?.detail === '筛选或投递设置已变化，请刷新后重新确认'
            ? '筛选或投递设置已变化，请刷新工作台，核对条件后再开始。'
          : res.status === 409 && action === 'restart-last' ? '任务或方案已有变化，请刷新后核对。若已更改筛选条件，请开始新任务。'
          : res.status === 409 ? '任务或方案已有变化，请刷新后再确认。'
          : action === 'manual' && !result ? '未能打开登录窗口，请检查本机是否已安装 Chrome。'
          : action === 'check-close' ? '暂时无法关闭专用窗口，请查看窗口状态后重试。'
          : check ? bossCheckHint(result?.status)
          : '操作未完成，请刷新查看当前进度。'
        setNote({ text, error:true })
      } else if (stats.current_platform !== 'boss' || (action !== 'confirm-login' && action !== 'restart-last')) {
        // Acknowledging either request only schedules a check of the original tab.
        setNote({text: feedback[action], loginSuccess: !!check && action !== 'check-close'})
      }
    } catch {
      setNote({text:'暂时无法确认操作结果，请恢复连接后先查看任务进度。', error:true})
    } finally {
      await refreshStats()
      setBusy(undefined)
    }
  }

  function start() {
    if (!config || !selected || locked || readOnly || running || missing || blockStart) return
    const {apply, filter} = config
    const task: Task = {
      job_preset_id: selected.id, city: selected.city_name, keywords: selected.keywords,
      daily_limit: apply.daily_limit, dry_run: dry, min_score: apply.min_score,
      salary_min: filter.salary_range.min, salary_max: filter.salary_range.max,
      platform, run_approved_only:false, max_pages: Math.max(1, config.search.max_pages || 5), review_first:review,
    }
    const replace = progressWarning(stats)
    const direct = !dry && !review
    if (!replace && !direct) return void execute('start', task)
    ask({title:direct ? '确认直接投递？' : '开始新任务？',
      detail: platforms[platform] + ' · ' + selected.city_name + ' · ' + selected.name + '。' + replace
        + (!direct ? '' : platform === 'boss'
          ? '工作台将向匹配的岗位发送模板招呼语，不发送简历。已发出的消息无法撤回。'
          : '匹配的岗位将直接投递，可能向招聘方发送消息或简历。已发出的内容无法撤回。'),
      action:direct ? '确认投递' : '开始新任务', accept: () => void execute('start',task)})
  }

  function restart() {
    // Keep the original task's key even if another tab changes the task while the dialog is open.
    const key = progress?.resume_key
    ask({
      title: saved ? `恢复 BS 任务 · ${saved.label}？` : '恢复上次中断的任务？',
      detail: saved ? `${saved.position}。${saved.effect}`
        : stats.current_platform === 'boss' ? '将沿用上次的方案和投递方式。真实投递时只发送模板招呼语。待核实的记录不会重复发送。'
        : '将沿用上次的方案和投递方式，继续处理剩余任务。真实投递可能向招聘方发送消息或简历。待核实的记录不会重复发送。',
      action:'确认恢复', accept:()=>void execute('restart-last', key ? {resume_key:key} : undefined),
    })
  }

  const noResults = stats.task_phase === 'completed' && stats.task_message?.includes('没有新增匹配')
  const mode = dry ? '模拟投递' : review ? '人工确认' : '直接投递'
  const directMode = !dry && !review && !readOnly
  const emptyAfterCheck = lostLoginPage && checking === 'blank'
  const title = returned ? 'BS 页面再次退回'
    : emptyAfterCheck ? '专用 Chrome 未显示 BS 页面'
    : lostLoginPage ? '请重新打开 BS 登录页'
    : loginBlank || checking === 'blank' ? (loginBlank && taskMessage.startsWith('仍未') ? 'BS 页面仍未显示' : 'BS 页面未能显示')
    : initialLogin && taskMessage.startsWith('仍未') ? '仍未确认 BS 登录状态'
    : loginReturn ? '专用 Chrome 已离开登录页'
    : initialLogin ? '请在 BS 窗口中登录'
    : pagePrompt ? pagePrompt.title
    : verifying && taskMessage.startsWith('仍未') ? '仍未通过 BS 安全验证'
    : checking === 'verification' || verifying ? '请先完成 BS 安全验证' : checking ? '请在 BS 窗口中登录'
    : waiting ? '请先完成登录' : paused ? '任务已暂停'
    : approvedDelivery && stats.task_phase === 'applying_approved' ? '正在投递已确认的 BS 岗位'
    : running ? phases[stats.task_phase] || '任务进行中'
    : verify ? '上次发送结果待核实'
    : bossInterrupted ? 'BS 任务已中断'
    : manualSearch ? 'LP 职位页未能打开' : deliveryHint ? 'LP 投递已中断' : interrupted ? '上次任务已中断'
    : result ? '本轮 ' + platforms[stats.current_platform] + ' 投递结果'
    : pending && latest != null ? latest ? `本轮有 ${latest} 个岗位待确认` : '本轮暂无待确认岗位'
    : pending ? '有 ' + pending + ' 个岗位待确认' : approved ? '有 ' + approved + ' 个岗位已确认待投递'
    : first ? '创建第一个搜索方案' : readOnly ? '管理搜索方案' : noResults ? '本轮没有新增结果' : phases[stats.task_phase] || '准备开始新任务'
  const loginInstruction = loginBlank ? '请等待原标签页显示 BS 页面。' : '请在专用 Chrome 中登录 BS。'
  const subtitle = returned ? (hasCheckpoint ? '进度已保留。' : '')
      + '无需反复打开登录页。若已在原标签页登录，点「检查登录」。'
    : emptyAfterCheck ? (hasCheckpoint ? '进度已保留。' : '')
      + '若页面一直退出，请先暂停尝试。原标签页能正常登录后，点「检查登录」即可。'
    : lostLoginPage ? (hasCheckpoint ? '进度已保留。' : '')
      + '请在专用 Chrome 登录，确认后再' + (hasCheckpoint ? '恢复任务。' : '开始任务。')
      + (sessionOpen || checking === 'blank' ? '若已登录，直接点「检查登录」。' : '')
    : loginReturn ? '任务正在等待登录。若原标签页无法登录，可以停止本轮任务。'
    : initialLogin ? loginInstruction + '检测到登录后，任务会在同一标签页自动继续。如遇安全验证，任务会暂停，请本人完成验证。'
    : pagePrompt ? pagePrompt.instruction + '请在 5 分钟内检查当前页面。本轮结束后可手动恢复任务。'
    : checking ? (checking === 'blank' ? '如果原标签页一直空白，可关闭专用窗口。若已在原标签页登录，请点「确认登录」。'
      : checking === 'verification' ? '请在专用 Chrome 中完成安全验证，再点击「已完成验证」。'
      : loginInstruction + '登录后点击「确认登录」。') + '本次只检查登录，不会启动任务。'
    : verifying ? '工作台会一直等待。请本人在原标签页完成验证，再点击「已完成验证」复查。检查通过后，如有剩余任务，请点击「恢复中断任务」。'
    : waiting && stats.current_platform === 'boss' ? (taskMessage.startsWith('还未检测到') ? taskMessage
      : '请在专用 Chrome 中登录，登录后任务将自动继续。')
    : waiting && stats.current_platform === 'liepin' ? '请在弹窗中登录 LP。若登录后窗口变空白，请点击「已登录，继续」重新检查。'
    : waiting ? '在弹出的窗口中登录，完成后回到这里继续。' : paused ? '你可以继续当前任务，或停止后重新选择方案。'
    : running && stats.task_phase === 'searching' ? saved?.effect || '正在按方案查找匹配结果，你可以在下方查看进度。'
    : running && stats.current_platform === 'liepin' && stats.task_phase === 'starting' ? '正在打开 LP 窗口搜索公开职位，无需登录。'
    : running && stats.current_platform === 'liepin' && stats.task_phase === 'authenticating' ? '正在 LP 窗口核对职位，请保持窗口打开。'
    : bossRunning && stats.task_phase === 'authenticating' && taskMessage === '正在重新检查 BS 状态' ? '正在检查当前页面，请保持任务窗口打开。'
    : approvedDelivery && ['starting','authenticating'].includes(stats.task_phase) ? '正在打开所选职位详情并检查 BS 登录状态，请保持专用 Chrome 窗口打开。'
    : approvedDelivery && stats.task_phase === 'applying_approved' ? '正在逐个核对并发送模板招呼语，已沟通的岗位会自动跳过。本轮投递成功 ' + stats.current_session_success_count + ' 个。'
    : bossRunning && ['starting','authenticating'].includes(stats.task_phase) ? '正在检查专用 Chrome 的当前标签页，请保持窗口打开。'
    : running && ['starting','authenticating'].includes(stats.task_phase) ? '请留意新打开的窗口，首次使用可能需要登录。'
    : running ? '本轮已成功 ' + stats.current_session_success_count + ' 项，最新进度会自动更新。'
    : verify ? stats.current_platform === 'boss' ? '请在 BS 聊天记录中核对招呼语，工作台不会重复发送。'
      : '请在 LP 核对投递记录或聊天中的简历卡片，工作台不会重复发送。'
    : bossInterrupted ? taskMessage || '请先在 BS 检查账号状态，再查看投递记录。'
    : manualSearch ? '已停止翻页。你可以直接在 LP 查看这一页，或稍后恢复任务。'
    : deliveryHint ? deliveryHint
    : interrupted ? '恢复后将沿用上次的方案和处理方式。'
    : result ? result.summary + '。' + (pending ? `另有 ${pending} 个岗位待确认。` : '')
    : pending && latest === 0 ? `之前还有 ${pending} 个岗位待确认，可继续查看和选择。`
    : (pending || approved) && readOnly ? '请在本地工作台确认并投递。'
    : pending && dry ? '当前为模拟模式，勾选确认后不会发送消息或简历。'
    : currentOnly && stats.current_platform === 'boss' ? '勾选并确认后，工作台会逐个发起沟通。发出模板招呼语即算投递成功，不发送简历。'
    : pending ? '勾选同一平台的岗位，确认后可批量投递。' : approved ? '在历史记录中勾选要继续投递的岗位。'
    : first ? '只需填写职位名称和城市。保存后可随时修改。'
    : readOnly ? '这里可以管理搜索条件，查看已有结果。'
    : noResults ? '试试更宽泛的关键词，或放宽筛选条件。'
    : dry ? (review ? '匹配岗位先进入待确认，勾选后可模拟投递。' : '匹配岗位将自动模拟投递。') + '不会发送消息或简历。'
    : review ? '符合条件的岗位会自动加入待确认。确认投递前，不会联系招聘方。'
    : platform === 'boss' ? '开始前需再次确认。搜索结束后会直接发送招呼语，不发送简历。'
    : '开始前需再次确认。搜索结束后会直接投递，可能发送消息或简历。'
  const next = !running && (lostLoginPage || interrupted || verify || !!result || pending > 0 || approved > 0)
  const notReady = !running && (!config || failed || available === null)
  const showStart = !running && !readOnly && !next
  const startButton = <button className={next ? 'btn btn-secondary' : 'btn btn-primary'} disabled={locked || !selected || failed || missing || blockStart} onClick={start}>
    {busy === 'start' ? <Loader2 size={16} className="animate-spin"/> : <Play size={15} fill="currentColor"/>}开始新任务
  </button>
  const stopButton = <button className="btn btn-secondary stop-task" disabled={locked} onClick={() => {
    if (hasCheckpoint) {
      const key = progress?.resume_key ?? null
      ask({
        title:'停止这轮中断任务？',
        detail:'停止后将清除本轮进度，无法再恢复。已保存的岗位和投递记录会保留，包括待确认和已确认待投递的岗位。',
        action:'停止任务', accept:()=>void execute('stop', {resume_key:key}),
      })
      return
    }
    ask({
      title:'停止当前任务？',
      detail:(progress ? '停止后无法从当前位置恢复，已有记录会保留。' : '停止后会保留已有记录。')
        + (bossRunning ? '专用 Chrome 窗口会保持打开。' : '')
        + (initialLogin ? '' : '已经提交的内容无法撤回。'),
      action:'停止任务',accept:()=>void execute('stop'),
    })
  }}><Square size={14}/>停止任务</button>
  const manualLoginButton = !returned && <button className={lostLoginPage && !emptyAfterCheck ? 'btn btn-primary' : 'btn btn-secondary btn-sm'} disabled={locked}
    onClick={() => {setChannel('boss'); void execute('manual')}}>
    <LogIn size={15}/>{busy === 'manual' ? '正在打开' : needsBossLogin ? '打开 BS 登录页' : '手动登录'}
  </button>
  const checkButton = <button className="btn btn-ghost btn-sm" disabled={locked} onClick={() => void execute(checking ? 'check-confirm' : 'check')}>
    <ShieldCheck size={15}/>{busy === 'check' || busy === 'check-confirm' ? '正在检查' : '检查登录'}
  </button>
  const closeButton = <button className="btn btn-secondary" disabled={locked} onClick={() => void execute('check-close')}>
    <X size={16}/>{busy === 'check-close' ? '正在关闭' : '关闭专用窗口'}
  </button>

  const sessionControls = checking ? <>
    {lostLoginPage ? <>{manualLoginButton}{checkButton}</> : <button className="btn btn-primary" disabled={locked} onClick={() => void execute('check-confirm')}>
      <ShieldCheck size={16}/>{busy === 'check-confirm' ? '正在检查' : checking === 'verification' ? '已完成验证' : '确认登录'}
    </button>}
    {hasCheckpoint && stats.current_platform === 'boss' && stopButton}
    {closeButton}
  </> : running ? <>
    <button className="btn btn-primary" disabled={locked} onClick={() => void execute(waiting ? 'confirm-login' : paused ? 'resume' : 'pause')}>
      {busy === 'confirm-login' ? <><Loader2 size={16} className="animate-spin"/>正在检查</>
        : pagePrompt ? <><ShieldCheck size={16}/>检查当前页面</>
        : initialLogin ? <><LogIn size={16}/>我已登录，继续</> : verifying ? <><ShieldCheck size={16}/>已完成验证</> : waiting ? <><LogIn size={16}/>已登录，继续</> : paused ? <><Play size={16}/>继续任务</> : <><Pause size={16}/>暂停任务</>}
    </button>
    {stopButton}
  </> : null

  return <>
    <section className={'launch' + (next && !first ? ' with-next' : '')}>
      <div className="launch-top">
        <div className="launch-body">
          {notReady ? failed ? <div role="alert"><h2>暂时无法读取方案</h2><button className="btn btn-secondary mt-4" onClick={reload}>重新加载</button></div>
            : <div role="status" className="flex items-center gap-2"><Loader2 size={18} className="animate-spin"/>正在准备工作台…</div>
            : <>
              <div className="launch-kicker">
                <span className={needsAction ? 'attention' : running ? 'live' : directMode && !first && !next ? 'direct' : ''}>
                  <i/>{needsAction ? '需要操作' : running ? '运行中' : next ? '下一步' : first ? '快速开始' : readOnly ? '搜索方案' : mode}
                </span>
                {!readOnly && !first && !running && !next && <Link to={settings('apply')}>更改方式</Link>}
                {!readOnly && !running && selected && !missing &&
                  <Link to={'/config?preset=' + encodeURIComponent(selected.id)}>编辑当前方案</Link>}
              </div>
              <h2 aria-live="polite">{title}</h2>
              <div>
                <p>{subtitle}</p>
                {!running && currentOnly && pending > latest && <Link className="launch-all" to="/review">
                  还有 {pending - latest} 个来自之前的搜索，查看全部 {pending} 个<ArrowRight size={14}/>
                </Link>}
                {saved && (!waiting || hasCheckpoint) && stats.task_phase !== 'authenticating' && (
                  <div role="status" aria-label="BS 任务进度" className="launch-progress">
                    <strong>{saved.label} · {saved.position}</strong>
                    {saved.counts && <span>{saved.counts}</span>}
                  </div>
                )}
              </div>
              <div className="launch-controls">
                {sessionControls || (next ? <>
                  {(offerManual || (lostLoginPage && !canResume)) && manualLoginButton}
                  {verify && <Link className="btn btn-primary" to={'/history?status=unconfirmed&record=' + stats.delivery_check_id}>核实投递记录<ArrowRight size={16}/></Link>}
                  {bossInterrupted && !canResume && !verify && <Link className="btn btn-primary" to="/history?platform=BS">查看 BS 记录<ArrowRight size={16}/></Link>}
                  {manualSearch && <a className="btn btn-primary" href={manualSearch} target="_blank" rel="noopener noreferrer">在 LP 查看本页<ExternalLink size={16}/></a>}
                  {canResume && !readOnly && <div className="interrupted-actions">
                    {lostLoginPage ? manualLoginButton : <button className={manualSearch || verify ? 'btn btn-secondary' : 'btn btn-primary'} disabled={locked} onClick={restart}><RotateCcw size={16}/>恢复中断任务</button>}
                    {stopButton}
                  </div>}
                  {result && <Link className="btn btn-primary" to={result.href}>{result.action}<ArrowRight size={16}/></Link>}
                  {pending > 0 && <Link className={'btn ' + (interrupted || verify || lostLoginPage || result ? 'btn-secondary' : 'btn-primary')}
                    to={currentOnly ? '/review?scope=current' : '/review'}>{currentOnly ? '查看本轮待确认' : '查看待确认'}<ArrowRight size={16}/></Link>}
                  {approved > 0 && <Link className={'btn ' + (interrupted || verify || lostLoginPage || pending || result ? 'btn-secondary' : 'btn-primary')} to="/history?status=approved">查看已确认待投递<ArrowRight size={16}/></Link>}
                  {first && <Link to="/config?add=1" className="btn btn-secondary"><Plus size={16}/>添加方案</Link>}
                </> : first ? <>
                  <Link to="/config?add=1" className="btn btn-primary"><Plus size={18}/>添加方案</Link>
                  {showStart && <button disabled className="btn btn-secondary"><Play size={15}/>开始新任务</button>}
                </> : noResults && !readOnly ? <Link to={settings('filter')} className="btn btn-secondary"><ListFilter size={16}/>调整筛选规则</Link> : null)}
              </div>
            </>}
        </div>
      </div>
      {!notReady && !running && selected && <div className="launch-bar">
        <span>本轮搜索方案</span>
        <Choice label="本轮搜索方案" options={presets.map(item => ({value:item.id, label:item.name + ' · ' + item.city_name}))}
          value={missing ? '' : selected.id} disabled={!!busy} onChange={id => {setSearch({preset:id}, {replace:true});setNote(undefined)}}/>
        {!singleChannel && <div className="channel-picker">
          <Choice label="选择渠道" value={platform} disabled={!!busy} options={platformOptions}
            onChange={value => {setChannel(value === 'boss' ? 'boss' : 'liepin');setNote(undefined)}}/>
        </div>}
        {platform === 'boss' && localBoss && !lostLoginPage && <>
          {!offerManual && (!sessionOpen || needsBossLogin) && manualLoginButton}
          {!sessionOpen && checkButton}
        </>}
        {next && !readOnly && <Link className={directMode ? 'launch-mode direct' : 'launch-mode'} to={settings('apply')}>{mode}</Link>}
        {!readOnly && startButton}
        {readOnly && <Link className="btn btn-secondary" to={missing ? '/config' : '/config?preset=' + encodeURIComponent(selected.id)}>管理方案</Link>}
      </div>}
      {!notReady && !running && selected && config && !missing && <SearchSummary config={config} plan={selected}/>}
      {sessionOpen && <div className="launch-session">
        <span>{needsBossLogin ? '检查登录只会查看原标签页，不会启动任务。' : '专用 Chrome 已打开，BS 任务将沿用原标签页。'}</span>
        {checkButton}
        {closeButton}
      </div>}
      {listing && <div className="launch-direct">
        <span>官网仅供浏览，登录状态不会同步，也不会恢复任务。</span>
        <a href={listing} target="_blank" rel="noopener noreferrer">在官网查看职位<ExternalLink size={14}/></a>
      </div>}
      {directLinks && directLinks.length > 0 && <div className="launch-direct">
        <span>在 LP 查看</span>
        {directLinks.map((url, index) => <a key={url} href={url} target="_blank" rel="noopener noreferrer">
          {selected?.keywords.split('\n')[index]}<ExternalLink size={14}/>
        </a>)}
      </div>}
    </section>
    {missing && !notReady && !running && selected && <p role="alert" className="desk-alert">原方案已更改，请重新选择本轮方案。
      <Link to={'/dashboard?preset=' + encodeURIComponent(config?.search.default_job_preset_id || presets[0].id)}
        onClick={() => setPreset()}>使用默认方案</Link></p>}
    {readOnly && <p className="desk-alert">当前环境支持管理方案和查看记录。请在本地工作台启动任务。</p>}
    {note && !(note.loginSuccess && needsBossLogin) && <div role={note.error ? 'alert':'status'} className={'desk-alert ' + (note.error ? '':'ok')}>
      {note.error ? <AlertCircle size={17}/> : <CheckCircle2 size={17}/>}<span>{note.text}</span>
      {note.error && <button onClick={() => {setNote(undefined);reload()}}>刷新</button>}
      <button className="icon-button" aria-label="关闭提示" onClick={() => setNote(undefined)}><X size={16}/></button>
    </div>}
    {empty && config && !running && !notReady && !next && !noResults &&
      <FirstSteps ready={!!selected && !missing} review={review} dry={dry}/>}
    {dialog}
  </>
}
