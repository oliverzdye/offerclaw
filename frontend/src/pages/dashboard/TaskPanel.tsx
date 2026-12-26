import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  AlertCircle, ArrowRight, ExternalLink, CheckCircle2, ChevronRight, ListFilter, FileCheck, SlidersHorizontal, Loader2, LogIn, Pause, Play, Plus, RotateCcw, ShieldCheck, Square, X,
} from 'lucide-react'
import Choice from '../../components/Choice'
import { useConfirm } from '../../components/Confirm'
import { useStats } from '../../contexts/StatsContext'
import { api, singleChannel, cloud as readOnly, type AppConfig } from '../config/model'
import type { TaskConfig } from '../../types'
import { platformOptions, platformText } from '../../platforms'

const phases: Record<string, string> = {
  starting: '正在准备任务', authenticating: '正在检查登录状态', waiting_login: '请先完成登录',
  searching: '正在搜索', applying_approved: '正在处理已确认事项', applying: '正在提交',
  paused: '任务已暂停', running: '任务进行中', stopped: '任务已停止', completed: '本轮任务已完成',
}
type Channel = TaskConfig['platform']
type Task = TaskConfig & { review_first: boolean }
type Action = 'start' | 'pause' | 'resume' | 'stop' | 'restart-last' | 'confirm-login' | 'check'
const feedback: Record<Action,string> = {
  start: '已开始新任务', pause: '任务已暂停', resume: '任务已继续', stop: '任务已停止',
  'restart-last': '已恢复上次任务', 'confirm-login': '已确认登录', check: '登录状态正常',
}

function bossCheckHint(status: unknown) {
  switch (status) {
    case 'blocked': return 'BS 暂时限制访问。请在 BS 查看账号状态，恢复后再试。'
    case 'verification': return 'BS 需要安全验证。请在 BS 手动完成验证后再检查登录。'
    case 'login_required': return '尚未登录 BS。请启动 BS 任务，在打开的窗口中登录。'
    default: return '暂时无法确认 BS 登录状态，请检查网络和浏览器后重试。'
  }
}

export function TaskPanel({ revision, reload, empty }: {revision: number; reload: () => void; empty:boolean}) {
  const { stats, available, refreshStats } = useStats()
  const { ask, dialog } = useConfirm()
  const [search, setSearch] = useSearchParams()
  const [config, setConfig] = useState<AppConfig>()
  const [failed, setFailed] = useState(false)
  const [channel, setChannel] = useState<Channel>()
  const [busy, setBusy] = useState<Action>()
  const [note, setNote] = useState<{text:string; error?:boolean}>()

  useEffect(() => {
    const controller = new AbortController()
    setFailed(false)
    fetch(api + 'config', {signal: controller.signal, cache: 'no-store'})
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
  const requested = search.get('preset')
  const selected = presets.find(p => p.id === (requested || config?.search.default_job_preset_id)) || presets[0]
  const missing = !!requested && requested !== selected?.id
  const platform = singleChannel ? 'liepin' : channel || (config?.search.platform === 'boss' ? 'boss' : 'liepin')
  const review = config?.apply.require_confirmation !== false || (platform === 'boss' && config?.search.boss_review_first !== false)
  const dry = config?.apply.dry_run === true
  const waiting = stats.waiting_for_login
  const paused = stats.task_paused
  const running = stats.task_running || waiting || paused
  const canResume = stats.interrupted_task_resumable && !running
  const bossInterrupted = !running && stats.current_platform === 'boss' && stats.task_phase === 'interrupted'
  const interrupted = canResume || bossInterrupted
  const manualSearch = interrupted && stats.current_platform === 'liepin' && stats.manual_search_url
  const taskMessage = platformText(stats.task_message || '')
  const verifying = waiting && stats.current_platform === 'boss' && stats.task_phase === 'waiting_verification'
  const deliveryHint = interrupted && stats.current_platform === 'liepin' && [
    'LP 职位页未能加载，请查看职位原文后再恢复任务。',
    '未能确认 LP 登录状态，请重新登录后再恢复任务。',
    '请先在 LP 完成安全验证，再恢复任务。',
  ].find(hint => hint === taskMessage)
  const directLinks = !running && !readOnly && !missing && platform === 'liepin' && selected?.liepin_links
  const locked = !!busy || !available
  const first = !selected && !running
  const pending = stats.pending_review_count
  const approved = stats.resumable_approved_count

  async function execute(action: Action, task?: Task) {
    if (locked) return
    setBusy(action)
    setNote(undefined)
    try {
      const res = await fetch(api + (action === 'check' ? 'boss/check' : 'task/' + action), {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: action === 'check' ? '{}' : JSON.stringify(task),
      })
      if (res.status === 401) return window.location.reload()
      const result = res.ok ? await res.json() : null
      if (!res.ok || result?.success !== true) {
        const text = res.status === 409 ? '任务或方案已有变化，请刷新后再确认。'
          : action === 'check' ? bossCheckHint(result?.status)
          : '操作未完成，请刷新查看当前进度。'
        setNote({ text, error:true })
      } else if (action !== 'confirm-login' || stats.current_platform !== 'boss') {
        // BS checks the window again after the user acknowledges the prompt.
        setNote({text: feedback[action]})
      }
    } catch {
      setNote({text:'暂时无法确认操作结果，请恢复连接后先查看任务进度。', error:true})
    } finally {
      await refreshStats()
      setBusy(undefined)
    }
  }

  function start() {
    if (!config || !selected || locked || readOnly || running || missing) return
    const {apply, filter} = config
    const task: Task = {
      job_preset_id: selected.id, city: selected.city_name, keywords: selected.keywords,
      daily_limit: apply.daily_limit, dry_run: dry, min_score: apply.min_score,
      salary_min: filter.salary_range.min, salary_max: filter.salary_range.max,
      platform, run_approved_only:false, max_pages: Math.max(1, config.search.max_pages || 5), review_first:review,
    }
    if (dry || review) return void execute('start', task)
    ask({title:'确认直接投递？', detail: selected.city_name + ' · ' + selected.name + '。匹配的岗位将直接投递，可能向招聘方发送消息或简历。已发出的内容无法撤回。',
      action:'确认投递', accept: () => void execute('start',task)})
  }

  const noResults = stats.task_phase === 'completed' && stats.task_message?.includes('没有新增匹配')
  const mode = dry ? '模拟运行' : review ? '人工确认' : '直接提交'
  const title = verifying ? '请先完成 BS 安全验证' : waiting ? '请先完成登录' : paused ? '任务已暂停' : running ? phases[stats.task_phase] || '任务进行中'
    : bossInterrupted ? 'BS 任务已中断'
    : manualSearch ? 'LP 职位页未能打开' : deliveryHint ? 'LP 投递已中断' : interrupted ? '上次任务已中断' : pending ? '有 ' + pending + ' 项待你确认' : approved ? '有 ' + approved + ' 项等待提交'
    : first ? '创建第一个搜索方案' : readOnly ? '管理搜索方案' : noResults ? '本轮没有新增结果' : phases[stats.task_phase] || '准备开始新任务'
  const subtitle = verifying ? '请在打开的窗口中完成验证，再点击「已完成验证」。检查后本轮任务会结束，剩余任务需手动恢复。'
    : waiting && stats.current_platform === 'liepin' ? '请在弹窗中登录 LP。若登录后窗口变空白，请点击「已登录，继续」重新检查。'
    : waiting ? '在弹出的窗口中登录，完成后回到这里继续。' : paused ? '你可以继续当前任务，或停止后重新选择方案。'
    : running && stats.task_phase === 'searching' ? '正在按方案查找匹配结果，你可以在下方查看进度。'
    : running && stats.current_platform === 'liepin' && stats.task_phase === 'starting' ? '正在准备任务，搜索公开职位无需登录。'
    : running && stats.current_platform === 'liepin' && stats.task_phase === 'authenticating' ? '正在后台核对职位，只有需要登录时才会打开窗口。'
    : running && ['starting','authenticating'].includes(stats.task_phase) ? '请留意新打开的窗口，首次使用可能需要登录。'
    : running ? '本轮已成功 ' + stats.current_session_success_count + ' 项，最新进度会自动更新。'
    : bossInterrupted ? taskMessage || '请先在 BS 检查账号状态，再查看投递记录。'
    : manualSearch ? '已停止翻页。你可以直接在 LP 查看这一页，或稍后恢复任务。'
    : deliveryHint ? deliveryHint
    : interrupted ? '恢复后将沿用上次的方案和处理方式。'
    : pending ? '查看搜索结果，挑选想要继续处理的事项。' : approved ? '从已确认的记录中选择要继续的事项。'
    : first ? '填写名称和城市，保存常用的搜索条件。'
    : readOnly ? '这里可以管理搜索条件，查看已有结果。'
    : noResults ? '试试更宽泛的关键词，或放宽筛选条件。'
    : dry ? '本轮只做模拟，不会发送任何内容。' : review ? '搜索完成后，由你确认哪些结果需要提交。' : '匹配结果将自动提交，开始前需要再次确认。'
  const next = !running && (interrupted || pending > 0 || approved > 0)
  const notReady = !running && (!config || failed || available === null)
  const showStart = !running && !readOnly && !next
  const startButton = <button className={next ? 'btn btn-secondary' : 'btn btn-primary'} disabled={locked || !selected || failed || missing} onClick={start}>
    {busy === 'start' ? <Loader2 size={16} className="animate-spin"/> : <Play size={15} fill="currentColor"/>}开始新任务
  </button>

  return <>
    <section className={'launch' + (next && !first ? ' with-next' : '')}>
      <div className="launch-top">
        <div className="launch-body">
          {notReady ? failed ? <div role="alert"><h2>暂时无法读取方案</h2><button className="btn btn-secondary mt-4" onClick={reload}>重新加载</button></div>
            : <div role="status" className="flex items-center gap-2"><Loader2 size={18} className="animate-spin"/>正在准备工作台…</div>
            : <>
              <div className="launch-kicker">
                <span className={waiting || interrupted || paused ? 'attention' : running ? 'live' : ''}>
                  <i/>{waiting || paused || interrupted ? '需要操作' : running ? '运行中' : next ? '下一步' : first ? '快速开始' : mode}
                </span>
                {!first && !running && !next && <Link to="/config?tab=apply">更改方式</Link>}
              </div>
              <h2 aria-live="polite">{title}</h2>
              <p>{subtitle}</p>
              <div className="launch-controls">
                {running ? <>
                  <button className="btn btn-primary" disabled={locked} onClick={() => void execute(waiting ? 'confirm-login' : paused ? 'resume' : 'pause')}>
                    {verifying ? <><ShieldCheck size={16}/>已完成验证</> : waiting ? <><LogIn size={16}/>已登录，继续</> : paused ? <><Play size={16}/>继续任务</> : <><Pause size={16}/>暂停任务</>}
                  </button>
                  <button className="btn btn-secondary stop-task" disabled={locked} onClick={() => ask({title:'停止当前任务？',detail:'停止后将保留已有记录。已经提交的内容无法撤回。',action:'停止任务',accept:()=>void execute('stop')})}><Square size={14}/>停止任务</button>
                </> : next ? <>
                  {bossInterrupted && !canResume && <Link className="btn btn-primary" to="/history?platform=BS">查看 BS 记录<ArrowRight size={16}/></Link>}
                  {manualSearch && <a className="btn btn-primary" href={manualSearch} target="_blank" rel="noopener noreferrer">在 LP 查看本页<ExternalLink size={16}/></a>}
                  {canResume && !readOnly && <button className={manualSearch ? 'btn btn-secondary' : 'btn btn-primary'} disabled={locked} onClick={() => ask({title:'恢复上次中断的任务？', detail:'会沿用上次的岗位和投递方式，真实投递可能发送消息或简历。',action:'确认恢复',accept:()=>void execute('restart-last')})}><RotateCcw size={16}/>恢复中断任务</button>}
                  {pending > 0 && <Link className={'btn ' + (interrupted ? 'btn-secondary' : 'btn-primary')} to="/review">查看待确认<ArrowRight size={16}/></Link>}
                  {approved > 0 && <Link className={'btn ' + (interrupted || pending ? 'btn-secondary' : 'btn-primary')} to="/history?status=approved">选择待提交项<ArrowRight size={16}/></Link>}
                </> : first ? <>
                  <Link to="/config?add=1" className="btn btn-primary"><Plus size={18}/>添加方案</Link>
                  {showStart && <button disabled className="btn btn-secondary"><Play size={15}/>开始新任务</button>}
                </> : noResults && !readOnly ? <Link to="/config?tab=filter" className="btn btn-secondary"><ListFilter size={16}/>调整筛选规则</Link> : null}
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
        {platform === 'boss' && !readOnly && <button className="btn btn-ghost btn-sm" disabled={locked} onClick={() => void execute('check')}><ShieldCheck size={15}/>{busy === 'check' ? '正在检查' : '检查登录'}</button>}
        {next && <Link className="launch-mode" to="/config?tab=apply">{mode}</Link>}
        {!readOnly && startButton}
        {readOnly && <Link className="btn btn-secondary" to="/config">管理方案</Link>}
      </div>}
      {directLinks && directLinks.length > 0 && <div className="launch-direct">
        <span>在 LP 查看</span>
        {directLinks.map((url, index) => <a key={url} href={url} target="_blank" rel="noopener noreferrer">
          {selected?.keywords.split('\n')[index]}<ExternalLink size={14}/>
        </a>)}
      </div>}
    </section>
    {missing && !running && <p role="alert" className="desk-alert">原方案已更改，请重新选择本轮方案。<Link to="/dashboard">使用默认方案</Link></p>}
    {readOnly && <p className="desk-alert">当前环境支持管理方案和查看记录。请在本地工作台启动任务。</p>}
    {note && <div role={note.error ? 'alert':'status'} className={'desk-alert ' + (note.error ? '':'ok')}>
      {note.error ? <AlertCircle size={17}/> : <CheckCircle2 size={17}/>}<span>{note.text}</span>
      {note.error && <button onClick={() => {setNote(undefined);reload()}}>刷新</button>}
      <button className="icon-button" aria-label="关闭提示" onClick={() => setNote(undefined)}><X size={16}/></button>
    </div>}
    {empty && config && !running && !notReady && !next && !noResults && (
      <section className="card first-steps">
        <h2>首次运行前</h2>
        <p>默认设置可以直接使用，也可以按需调整。</p>
        {[
          {icon:ListFilter, color:'violet', name:'筛选规则', to:'/config?tab=filter',
            detail:'设置关键词、薪资范围和排除条件，减少不相关的结果。'},
          {icon:SlidersHorizontal, color:'blue', name:'处理方式', to:'/config?tab=apply',
            detail:dry ? '已开启模拟运行，不会向对方发送内容。' : review ? '当前需要人工确认。想先演练一次，可以开启模拟模式。' : '已开启直接提交。你可以改为先查看结果，再人工确认。'},
          {icon:FileCheck, color:'green', name:'结果与进度', to:'/history',
            detail:'运行后可按日期和状态回顾结果，近 7 天的统计会显示在工作台。'},
        ].map(({icon:Icon,color,name,to,detail}) => <Link to={to} key={to}>
          <span className={'desk-icon '+color}><Icon size={20}/></span>
          <span><strong>{name}</strong>{detail}</span><ChevronRight size={16}/>
        </Link>)}
      </section>
    )}
    {dialog}
  </>
}
