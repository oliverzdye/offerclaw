import Choice from '../../components/Choice'
import { useConfirm } from '../../components/Confirm'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Play,
  Pause,
  Square,
  RotateCcw,
  AlertCircle,
  LogIn,
  CheckCircle,
  ArrowRight,
  ListChecks,
  History,
  Settings,
  ShieldCheck,
} from 'lucide-react'
import clsx from 'clsx'
import { useStats } from '../../contexts/StatsContext'
import { useWebSocket } from '../../hooks/useWebSocket'
import { JobPreset, TaskConfig } from '../../types'

const phaseTitleMap: Record<string, string> = {
  idle: '准备就绪',
  interrupted: '任务已中断',
  starting: '任务启动中',
  authenticating: '准备登录',
  waiting_login: '等待你登录',
  searching: '正在搜索',
  review_pending: '等待人工确认',
  applying_approved: '正在处理已确认事项',
  applying: '正在自动提交',
  paused: '任务已暂停',
  stopped: '任务已停止',
  completed: '任务已完成',
  running: '任务执行中',
}

const phaseHintMap: Record<string, string> = {
  waiting_login: '登录后点“已登录，继续”',
  review_pending: '前往「待确认」查看结果',
  paused: '可继续或停止当前任务',
  interrupted: '可以恢复上次中断任务，或直接开始新任务',
}

export default function Dashboard() {
  const { stats, setStats, refreshStats } = useStats()
  const { logs, clearLogs, waitingForLogin, setWaitingForLogin } = useWebSocket((newStats) => {
    setStats(newStats)
  })
  const { ask, dialog } = useConfirm()
  const [defaults, setDefaults] = useState<'loading' | 'ready' | 'error'>('loading')
  const [starting, setStarting] = useState(false)
  const [reviewFirst, setReviewFirst] = useState(true)
  const [bossReview, setBossReview] = useState(true)
  const [taskMessage, setTaskMessage] = useState('')
  const [taskError, setTaskError] = useState('')
  const [bossChecking, setBossChecking] = useState(false)
  const [jobPresets, setJobPresets] = useState<JobPreset[]>([])
  const logContainerRef = useRef<HTMLDivElement>(null)

  const [taskConfig, setTaskConfig] = useState<TaskConfig>({
    keywords: '',
    job_preset_id: '',
    city: '北京',
    daily_limit: 0,
    dry_run: false,
    min_score: 55,
    salary_min: 0,
    salary_max: 0,
    platform: 'liepin',
    run_approved_only: false,
    max_pages: 5,
  })

  const parseNonNegativeInt = (value: unknown, fallback = 0) => {
    const num = Number(value)
    if (!Number.isFinite(num)) return fallback
    return Math.max(0, Math.trunc(num))
  }

  const normalizePlatform = (value: unknown): TaskConfig['platform'] => {
    const v = String(value || '').trim().toLowerCase()
    if (v === 'boss' && import.meta.env.VITE_LIEPIN_ONLY !== 'true') return 'boss'
    return 'liepin'
  }

  const pickCityName = (search: Record<string, unknown>, fallback: string) => {
    const cityName = String(search.city_name || '').trim()
    if (cityName) return cityName
    const city = String(search.city || '').trim()
    const commonCities = new Set(['北京', '上海', '深圳', '杭州', '广州', '成都'])
    if (commonCities.has(city)) return city
    return fallback
  }

  const fetchTaskDefaults = async () => {
    try {
      const res = await fetch(import.meta.env.BASE_URL + 'api/config')
      if (!res.ok) throw new Error()
      const config = (await res.json()) as Record<string, unknown>
      const search = (config.search || {}) as Record<string, unknown>
      const apply = (config.apply || {}) as Record<string, unknown>
      const filter = (config.filter || {}) as Record<string, unknown>
      const salary = (filter.salary_range || {}) as Record<string, unknown>
      const fallbackCity = pickCityName(search, '北京')
      const rawPresets = Array.isArray(search.job_presets) ? search.job_presets : []
      const presets = rawPresets
        .map((preset, index) => {
          const row = preset as Record<string, unknown>
          const keywords = String(row.keywords || '').trim()
          if (!keywords) return null
          return {
            id: String(row.id || `job_${index + 1}`),
            name: String(row.name || keywords.split('\n')[0] || `岗位 ${index + 1}`),
            keywords,
            city_name: String(row.city_name || fallbackCity).trim() || fallbackCity,
          } satisfies JobPreset
        })
        .filter(Boolean) as JobPreset[]
      const defaultPresetId = String(search.default_job_preset_id || presets[0]?.id || '')
      const selectedPreset = presets.find((preset) => preset.id === defaultPresetId) || presets[0]

      setDefaults('ready')
      setReviewFirst(apply.require_confirmation !== false)
      setBossReview(search.boss_review_first !== false)
      setJobPresets(presets)

      setTaskConfig((prev) => ({
        ...prev,
        keywords: selectedPreset?.keywords || String(search.keywords || ''),
        job_preset_id: selectedPreset?.id || '',
        city: selectedPreset?.city_name || pickCityName(search, prev.city),
        daily_limit: parseNonNegativeInt(apply.daily_limit, prev.daily_limit),
        dry_run: Boolean(apply.dry_run),
        min_score: parseNonNegativeInt(apply.min_score, prev.min_score),
        salary_min: parseNonNegativeInt(salary.min, prev.salary_min),
        salary_max: parseNonNegativeInt(salary.max, prev.salary_max),
        platform: normalizePlatform(search.platform || prev.platform),
        max_pages: Math.max(1, parseNonNegativeInt(search.max_pages, prev.max_pages)),
      }))
    } catch (error) {
      setDefaults('error')
    }
  }

  useEffect(() => {
    fetchTaskDefaults()
  }, [])

  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        refreshStats()
      }
    }
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
  }, [refreshStats])

  useEffect(() => {
    if (logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight
    }
  }, [logs])

  useEffect(() => {
    if (!stats.task_running && !stats.waiting_for_login && taskMessage && stats.task_phase === 'idle') {
      const timer = window.setTimeout(() => setTaskMessage(''), 3000)
      return () => window.clearTimeout(timer)
    }
  }, [stats.task_running, stats.waiting_for_login, stats.task_phase, taskMessage])

  useEffect(() => {
    if (stats.task_running || stats.waiting_for_login) return
    if (logs.length === 0) return

    const lastLog = logs[logs.length - 1]
    const looksLikeWaitState =
      lastLog.source === '系统' && lastLog.message.includes('翻页前等待')
      || (lastLog.source === '投递' && lastLog.message.includes('仍在处理'))

    if (stats.task_phase === 'interrupted' && looksLikeWaitState) {
      setTaskError('上一轮任务已经中断。最后停留在等待步骤，常见原因是网络抖动或浏览器会话失效。')
    }
  }, [logs, stats.task_running, stats.waiting_for_login, stats.task_phase])

  const parseJsonSafe = (text: string) => {
    if (!text || !text.trim()) return null
    try {
      return JSON.parse(text) as Record<string, unknown>
    } catch {
      return null
    }
  }

  const requestTaskApi = async (path: string, method: 'POST', body?: unknown) => {
    const res = await fetch(import.meta.env.BASE_URL + path.slice(1), {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
    })
    const raw = await res.text()
    const data = parseJsonSafe(raw)

    if (!res.ok || data?.success === false) {
      const detail = typeof data?.message === 'string' ? data.message : typeof data?.detail === 'string' ? data.detail : '请求未完成，请刷新后重试'
      throw new Error(detail)
    }
    if (!data) {
      throw new Error('暂时无法连接，请稍后重试')
    }
    return data
  }

  const needsReview = reviewFirst || (taskConfig.platform === 'boss' && bossReview)
  const startTask = async () => {
    setTaskError('')
    setTaskMessage('')
    setWaitingForLogin(false)
    if (!canStartFresh) {
      setTaskError('请先选择一个要投递的岗位')
      return
    }
    try {
      setStarting(true)
      const data = await requestTaskApi('/api/task/start', 'POST', {
        ...taskConfig,
        review_first: needsReview,
      })
      if (data.success === true) {
        refreshStats()
        setTaskMessage(
          (data.message as string) ||
            '已开始新任务'
        )
      } else {
        setTaskError((data.message as string) || '启动失败')
      }
    } catch (error) {
      setTaskError(error instanceof TypeError ? '连接失败，请检查网络后重试' : (error as Error).message)
    } finally {
      setStarting(false)
    }
  }

  const handleStart = () => {
    if (needsReview || taskConfig.dry_run) return startTask()
    ask({title: '确认直接投递？', detail: `${taskConfig.city} · ${selectedPreset?.name}。匹配的岗位将直接投递，可能发送消息或简历。可在投递配置中开启人工确认。`,
      action: '确认投递', accept: startTask})
  }

  const handleCheckBoss = async () => {
    setTaskError('')
    setTaskMessage('')
    setBossChecking(true)
    try {
      const data = await requestTaskApi('/api/boss/check', 'POST', {})
      if (data.success === true) {
        setTaskMessage((data.message as string) || 'BOSS Chrome 登录态正常')
      } else {
        setTaskError((data.message as string) || 'BOSS 检测未通过')
      }
    } catch (error) {
      setTaskError(`BOSS 检测失败: ${(error as Error).message}`)
    } finally {
      setBossChecking(false)
    }
  }

  const handlePause = async () => {
    setTaskError('')
    setTaskMessage('')
    try {
      const data = await requestTaskApi('/api/task/pause', 'POST')
      refreshStats()
      setTaskMessage((data.message as string) || '任务已暂停')
    } catch (error) {
      setTaskError(`暂停失败: ${(error as Error).message}`)
    }
  }

  const handleResume = async () => {
    setTaskError('')
    setTaskMessage('')
    try {
      const data = await requestTaskApi('/api/task/resume', 'POST')
      refreshStats()
      setTaskMessage((data.message as string) || '任务已恢复')
    } catch (error) {
      setTaskError(`恢复失败: ${(error as Error).message}`)
    }
  }

  const handleRestartInterruptedTask = async () => {
    setTaskError('')
    setTaskMessage('')
    setWaitingForLogin(false)
    try {
      const data = await requestTaskApi('/api/task/restart-last', 'POST')
      if (data.success === true) {
        refreshStats()
        setTaskMessage((data.message as string) || '正在恢复上次中断任务')
      } else {
        setTaskError((data.message as string) || '恢复中断任务失败')
      }
    } catch (error) {
      setTaskError(`恢复中断任务失败: ${(error as Error).message}`)
    }
  }

  const handleStop = async () => {
    setTaskError('')
    setTaskMessage('')
    try {
      const data = await requestTaskApi('/api/task/stop', 'POST')
      refreshStats()
      setTaskMessage((data.message as string) || '任务已停止')
    } catch (error) {
      setTaskError(`停止失败: ${(error as Error).message}`)
    }
  }

  const handleConfirmLogin = async () => {
    setTaskError('')
    setTaskMessage('')
    try {
      const data = await requestTaskApi('/api/task/confirm-login', 'POST')
      if (data.success === true) {
        setWaitingForLogin(false)
        refreshStats()
        setTaskMessage((data.message as string) || '登录已确认')
      } else {
        setTaskError((data.message as string) || '确认登录失败')
      }
    } catch (error) {
      setTaskError(`确认登录失败: ${(error as Error).message}`)
    }
  }

  const getLogClass = (level: string) => {
    switch (level) {
      case 'success':
        return 'log-success'
      case 'warning':
        return 'log-warning'
      case 'error':
        return 'log-error'
      default:
        return 'log-info'
    }
  }

  const parseKeywordList = (raw: string) =>
    raw
      .split(/[\n,，;；]+/)
      .map((item) => item.trim())
      .filter((item, index, arr) => item.length > 0 && arr.indexOf(item) === index)

  const phaseTitle = phaseTitleMap[stats.task_phase] || stats.task_message || '准备就绪'
  const phaseHint = phaseHintMap[stats.task_phase] || ''
  const effectiveWaitingForLogin =
    (waitingForLogin || stats.waiting_for_login) &&
    !['idle', 'stopped', 'completed'].includes(stats.task_phase)
  const keywordList = parseKeywordList(taskConfig.keywords)
  const selectedPreset = jobPresets.find((preset) => preset.id === taskConfig.job_preset_id) || null

  const isTaskPaused = stats.task_running && stats.task_paused
  const isTaskActive = stats.task_running && !stats.task_paused && !effectiveWaitingForLogin
  const isIdleLike = !stats.task_running && !effectiveWaitingForLogin
  const canEditTaskConfig = isIdleLike && !starting && !bossChecking
  const canStartFresh = canEditTaskConfig && defaults === 'ready' && !!selectedPreset && keywordList.length > 0
  const canResumeInterruptedTask = isIdleLike && stats.interrupted_task_resumable
  const canResumeApproved = isIdleLike && stats.resumable_approved_count > 0
  const canStopTask = stats.task_running || stats.task_paused || effectiveWaitingForLogin

  const quickLinks = [
    {
      to: '/review',
      title: '待确认',
      icon: ListChecks,
    },
    {
      to: '/history',
      title: '历史记录',
      icon: History,
    },
    {
      to: '/config',
      title: '系统配置',
      icon: Settings,
    },
  ]

  return (
    <div className="space-y-6 animate-fade-in">
      <div>
        <h1
          className="text-[22px] font-semibold text-[var(--text-primary)]"
          style={{ fontFamily: 'var(--font-display)' }}
        >
          工作台
        </h1>
      </div>

      {dialog}
      {defaults === 'ready' && !jobPresets.length && isIdleLike && (
        <div className="flex flex-col gap-4 rounded-2xl border border-teal-300/20 bg-teal-400/5 p-5 sm:flex-row sm:items-center sm:justify-between">
          <div><h2 className="font-semibold">创建第一个搜索方案</h2>
          <p className="mt-1 text-sm text-slate-300">设置关键词和城市，筛选符合条件的结果。</p></div>
          <Link to="/config?add=1" className="btn btn-primary shrink-0">添加方案 <ArrowRight size={16} /></Link>
        </div>
      )}
      {defaults === 'error' && <button className="btn btn-secondary w-full" onClick={fetchTaskDefaults}>方案加载失败，点击重试</button>}
      {taskError && (
        <div className="flex items-center gap-3 rounded-2xl border border-[rgba(255,77,106,0.2)] bg-[var(--accent-danger-light)] p-4">
          <AlertCircle className="h-5 w-5 flex-shrink-0 text-[var(--accent-danger)]" />
          <p className="text-[14px] text-[var(--accent-danger)]">{taskError}</p>
        </div>
      )}

      {taskMessage && (
        <div className="flex items-center gap-3 rounded-2xl border border-[rgba(0,214,143,0.2)] bg-[var(--accent-success-light)] p-4">
          <CheckCircle className="h-5 w-5 flex-shrink-0 text-[var(--accent-success)]" />
          <p className="text-[14px] text-[var(--accent-success)]">{taskMessage}</p>
        </div>
      )}

      <div className="grid gap-4 xl:grid-cols-[1.15fr_0.85fr]">
        <div className="card space-y-5">
          <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
            <div>
              <div className="text-[12px] uppercase tracking-[0.18em] text-[var(--text-tertiary)]">当前进度</div>
              <div className="mt-2 text-[24px] font-semibold text-[var(--text-primary)]">{phaseTitle}</div>
              {(stats.task_message || phaseHint) && (
                <p className="mt-2 max-w-2xl text-[14px] leading-6 text-[var(--text-secondary)]">
                  {stats.task_message || phaseHint}
                </p>
              )}
            </div>
          </div>

          <div className="grid grid-cols-3 gap-2 sm:gap-3 [&>div]:max-sm:flex-col [&>div]:max-sm:gap-2 [&>div]:max-sm:px-1">
            <div className="flex items-center justify-between rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] p-4">
              <div className="text-[12px] text-[var(--text-tertiary)]">今日成功</div>
              <div className="text-[26px] font-semibold leading-none text-[var(--text-primary)]">{stats.today_applied}</div>
            </div>
            <div className="flex items-center justify-between rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] p-4">
              <div className="text-[12px] text-[var(--text-tertiary)]">剩余待确认</div>
              <div className="text-[26px] font-semibold leading-none text-[var(--text-primary)]">{stats.pending_review_count}</div>
            </div>
            <div className="flex items-center justify-between rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] p-4">
              <div className="text-[12px] text-[var(--text-tertiary)]">累计提交</div>
              <div className="text-[26px] font-semibold leading-none text-[var(--text-primary)]">{stats.total_applied}</div>
            </div>
          </div>

          {stats.resumable_approved_count > 0 && (
            <div className="rounded-3xl border border-[var(--border-default)] bg-[linear-gradient(135deg,rgba(0,229,204,0.1),rgba(255,255,255,0.02))] p-5">
              <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                <div className="text-[14px] text-[var(--text-primary)]">
                  检测到 {stats.resumable_approved_count} 条待继续处理的记录
                </div>
                <Link to="/history?status=approved" className="inline-flex items-center gap-2 whitespace-nowrap text-[13px] font-medium text-[var(--accent-primary)]">
                  <span className="whitespace-nowrap">查看待处理记录</span>
                  <ArrowRight className="w-4 h-4" />
                </Link>
              </div>
            </div>
          )}

          <div className="hidden lg:block space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-[15px] font-medium text-[var(--text-primary)]">常用入口</h2>
            </div>

            <div className="grid gap-3 md:grid-cols-3">
              {quickLinks.map(({ to, title, icon: Icon }) => (
                <Link
                  key={to}
                  to={to}
                  className="flex h-full min-h-[84px] items-center justify-between rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] px-4 py-3 transition-all hover:border-[rgba(0,229,204,0.24)] hover:bg-[var(--bg-surface)]"
                >
                  <div className="flex items-center gap-3">
                    <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-[var(--bg-surface)]">
                      <Icon className="h-4 w-4 text-[var(--accent-primary)]" />
                    </div>
                    <div className="flex items-center">
                      <div className="text-[14px] font-medium text-[var(--text-primary)]">{title}</div>
                    </div>
                  </div>
                  <ArrowRight className="h-4 w-4 flex-shrink-0 text-[var(--text-quaternary)]" />
                </Link>
              ))}
            </div>
          </div>
        </div>

        <div className="card space-y-4 max-xl:order-first">
          <div className="flex items-center justify-between">
            <h2 className="text-[15px] font-medium text-[var(--text-primary)]">任务操作</h2>
            <div className="text-[12px] text-[var(--text-tertiary)]">
              {taskConfig.city} / {selectedPreset?.name || `${keywordList.length} 个关键词`}
            </div>
          </div>

          <div className="space-y-2">
            <div className="text-[12px] text-[var(--text-tertiary)]">本轮搜索方案</div>
            {jobPresets.length ? <Choice label="本轮搜索方案" value={taskConfig.job_preset_id || ''}
              options={jobPresets.map(p => ({value:p.id, label:p.name + ' · ' + p.city_name}))}
              disabled={!canEditTaskConfig}
              onChange={id => {
                const next = jobPresets.find(p => p.id === id)
                if (next) setTaskConfig(prev => ({ ...prev, job_preset_id:id, keywords:next.keywords, city:next.city_name }))
              }} /> : <span className="text-sm text-slate-400">{defaults === 'loading' ? '正在读取方案…' : '尚未选择方案'}</span>}
            {selectedPreset && isIdleLike && <p className="text-sm text-teal-200" role="status">
              {needsReview ? '先搜索，审核通过后再提交' : taskConfig.dry_run ? '模拟运行' : '匹配后自动发送'}
              {taskConfig.dry_run && ' · 模拟模式，不会实际发送'}
            </p>}
          </div>

          <details className="text-sm text-[var(--text-secondary)]">
            <summary className="cursor-pointer rounded-lg py-2 focus-visible:ring-2 focus-visible:ring-teal-300">
              数据来源 · {taskConfig.platform === 'boss' ? '渠道 B' : '渠道 L'}
            </summary>
            <div className="flex gap-2">
              {(import.meta.env.VITE_LIEPIN_ONLY === 'true' ? ['liepin'] : ['liepin', 'boss']).map((platform) => (
                <button
                  key={platform}
                  onClick={() => setTaskConfig((prev) => ({ ...prev, platform: platform as TaskConfig['platform'] }))}
                  aria-pressed={taskConfig.platform === platform}
                  disabled={!canEditTaskConfig}
                  className={clsx('flex-1 rounded-xl border px-4 py-3 text-[13px] font-medium transition-all')}
                  style={
                    taskConfig.platform === platform
                      ? { background: 'var(--accent-primary)', color: 'var(--text-inverse)', borderColor: 'var(--accent-primary)' }
                      : { background: 'var(--bg-base)', color: 'var(--text-secondary)', borderColor: 'var(--border-default)' }
                  }
                >
                  {platform === 'liepin' ? '猎聘' : 'BOSS直聘'}
                </button>
              ))}
            </div>

            {import.meta.env.VITE_LIEPIN_ONLY !== 'true' && taskConfig.platform === 'boss' && isIdleLike && (
              <button className="btn btn-secondary w-full" onClick={handleCheckBoss} disabled={bossChecking || starting}>
                <ShieldCheck className={clsx('w-4 h-4', bossChecking && 'animate-pulse')} />
                {bossChecking ? '正在检测 Chrome 登录态' : '仅检测 BOSS 登录态'}
              </button>
            )}
          </details>

          {isIdleLike && import.meta.env.VITE_CLOUD_APPLY_UNAVAILABLE === 'true' && (
            <p className="text-sm text-[var(--text-secondary)]">
              云端浏览器登录尚未开放，暂时无法启动任务。
            </p>
          )}

          {isIdleLike && import.meta.env.VITE_CLOUD_APPLY_UNAVAILABLE !== 'true' && (
            <div
              className={clsx(
                'grid gap-3',
                canResumeInterruptedTask && canResumeApproved && 'sm:grid-cols-3',
                ((canResumeInterruptedTask && !canResumeApproved) || (!canResumeInterruptedTask && canResumeApproved)) && 'sm:grid-cols-2',
                !canResumeInterruptedTask && !canResumeApproved && 'sm:grid-cols-1',
              )}
            >
              {canResumeInterruptedTask && (
                <button className="btn btn-primary" onClick={() => ask({title:'恢复上次中断的任务？', detail:'会沿用上次的岗位和投递方式，真实投递可能发送消息或简历。', action:'确认恢复', accept:handleRestartInterruptedTask})}>
                  <RotateCcw className="w-4 h-4" />
                  恢复中断任务
                </button>
              )}
              <button className="btn btn-primary" onClick={handleStart} disabled={!canStartFresh}>
                <Play className="w-4 h-4" />
                {starting ? '正在启动…' : '开始新任务'}
              </button>
              {canResumeApproved && (
                <Link to="/history?status=approved" className="btn btn-secondary">
                  选择待提交项（{stats.resumable_approved_count}）
                </Link>
              )}
            </div>
          )}

          {isTaskActive && (
            <div className="grid gap-3 sm:grid-cols-2">
              <button className="btn btn-secondary" onClick={handlePause}>
                <Pause className="w-4 h-4" />
                暂停任务
              </button>
              <button className="btn btn-danger" onClick={handleStop}>
                <Square className="w-4 h-4" />
                停止任务
              </button>
            </div>
          )}

          {isTaskPaused && (
            <div className="grid gap-3 sm:grid-cols-2">
              <button className="btn btn-primary" onClick={handleResume}>
                <RotateCcw className="w-4 h-4" />
                继续当前任务
              </button>
              <button className="btn btn-danger" onClick={handleStop}>
                <Square className="w-4 h-4" />
                停止任务
              </button>
            </div>
          )}

          {effectiveWaitingForLogin && (
            <div className="grid gap-3 sm:grid-cols-1">
              <button className="btn btn-danger" onClick={handleStop} disabled={!canStopTask}>
                <Square className="w-4 h-4" />
                停止任务
              </button>
            </div>
          )}

          {effectiveWaitingForLogin && (
            <div className="rounded-2xl border border-[rgba(255,184,0,0.18)] bg-[rgba(255,184,0,0.08)] p-4">
              <div className="flex items-start gap-3">
                <LogIn className="mt-0.5 h-4 w-4 flex-shrink-0 text-[var(--accent-warning)]" />
                <div className="space-y-3">
                  <div>
                    <div className="text-[14px] font-medium text-[var(--text-primary)]">需要你接管登录验证</div>
                    <div className="mt-1 text-[13px] leading-6 text-[var(--text-secondary)]">登录后点击继续</div>
                  </div>
                  <button className="btn btn-primary" onClick={handleConfirmLogin}>
                    <LogIn className="w-4 h-4" />
                    已登录，继续
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>

      <div className="card">
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h2 className="text-[15px] font-medium text-[var(--text-primary)]">实时日志</h2>
          </div>
          <button onClick={clearLogs} className="text-[13px] text-[var(--text-tertiary)] transition-colors hover:text-[var(--text-primary)]">
            清空
          </button>
        </div>

        <div ref={logContainerRef} className="log-container h-[340px] lg:h-[400px]">
          {logs.length === 0 ? (
            <div className="empty-state">
              <AlertCircle className="empty-state-icon" />
              <p className="empty-state-title">暂无日志</p>
            </div>
          ) : (
            logs.map((log, index) => (
              <div key={index} className={clsx('log-entry', getLogClass(log.level))}>
                <span className="log-time">[{log.time}]</span>
                <span className="log-source">[{log.source}]</span>
                <span className="log-message">{log.message}</span>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  )
}
