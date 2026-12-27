import { apiFetch } from '../../apiFetch'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Activity, AlertCircle, ArrowRight, CalendarDays, CheckCheck, ChevronDown, ChevronRight, CircleDashed, FileCheck2, History, ListChecks, RefreshCw } from 'lucide-react'
import { useStats } from '../../contexts/StatsContext'
import { useWebSocket } from '../../hooks/useWebSocket'
import { TaskPanel } from './TaskPanel'
import { platformText } from '../../platforms'
import { statuses } from '../../recordStatus'
import { cloud } from '../config/model'
import './dashboard.css'

type Day = {date:string; success:number; failed:number; dry_run:number; unconfirmed:number}
type Overview = {
  today:string
  days:Day[]
  totals:Omit<Day,'date'> & {pending:number; approved:number}
  recent:{id:number; job_title:string; company:string; status:string; applied_at:string}[]
}
const dayLabel = new Intl.DateTimeFormat('zh-CN',{month:'long',day:'numeric',weekday:'long',timeZone:'Asia/Shanghai'})
const dayKey = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'})

function Summary({ data }: { data: Overview }) {
  const cells = [
    { label:'全部待确认', value:data.totals.pending, icon:ListChecks, color:'violet', to:'/review' },
    { label:'今日成功', value:data.days[data.days.length-1]?.success || 0, icon:FileCheck2, color:'blue', to:'/history?status=success&date=' + data.today },
    { label:'累计成功', value:data.totals.success, icon:CheckCheck, color:'green', to:'/history?status=success' },
    { label:'失败记录', value:data.totals.failed, icon:AlertCircle, color:'orange', to:'/history?status=failed' },
  ]
  return <section className="desk-metrics" aria-label="任务概览">
    {cells.map(({label,value,icon:Icon,color,to}) =>
      <Link className="card" key={label} to={to}>
        <span className={'desk-icon '+color}><Icon size={20}/></span>
        <span>{label}<strong>{value.toLocaleString('zh-CN')}</strong></span><ChevronRight size={15}/>
      </Link>)}
  </section>
}

const outcomes = [
  { key:'success', label:'成功', color:'chart-good' },
  { key:'failed', label:'失败', color:'chart-fail' },
  { key:'unconfirmed', label:'待核实', color:'chart-check' },
  { key:'dry_run', label:'模拟', color:'chart-demo' },
] as const
type Outcome = typeof outcomes[number]['key']

function Week({days}:{days:Day[]}) {
  const [filter, setFilter] = useState<Outcome | 'outcomes'>('outcomes')
  const shown = outcomes.filter(item => filter === 'outcomes' || item.key === filter)
  const totals = days.map(day => shown.reduce((sum, item) => sum + (day[item.key] || 0), 0))
  const max = Math.max(1,...totals)
  const total = totals.reduce((sum,n) => sum+n,0)
  return <section className="card desk-week">
    <div className="desk-caption"><h2>近 7 天投递</h2><span aria-live="polite">{filter === 'outcomes' ? '共' : statuses[filter]} {total} 条</span></div>
    <div className="desk-chart">
      {days.map((day,i) => {
        const details = [day.date, ...shown.map(item => item.label + ' ' + (day[item.key] || 0))].join('，')
        return <Link key={day.date} to={'/history?date=' + day.date + '&status=' + filter} title={details} aria-label={details}>
          <div>
            <b>{totals[i]}</b>
            {shown.slice().reverse().map(({key,color}) => day[key] > 0 &&
              <i key={key} className={color} style={{height: day[key]/max * 80 + '%'}}/>)}
          </div>
          <span>{i === days.length-1 ? '今天' : day.date.slice(5).replace('-','/')}</span>
        </Link>
      })}
    </div>
    <div className="desk-legend" role="group" aria-label="按投递结果查看趋势">
      <button aria-pressed={filter === 'outcomes'} onClick={() => setFilter('outcomes')}>全部</button>
      {outcomes.map(({key,label,color}) =>
        <button key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}><i className={color}/>{label}</button>)}
    </div>
  </section>
}

function Recent({data}:{data: Overview}) {
  return <section className="card desk-recent">
    <div className="desk-caption"><h2>最近记录</h2><Link to="/history">查看全部<ArrowRight size={14}/></Link></div>
    <div className="desk-rows">{data.recent.slice(0,4).map(row => {
      const date = row.applied_at?.slice(0,10)
      const status = Object.hasOwnProperty.call(statuses, row.status) ? statuses[row.status as keyof typeof statuses] : null
      const params = new URLSearchParams()
      if (date) params.set('date', date)
      if (status) params.set('status', row.status)
      params.set('record', String(row.id))
      const to = row.status === 'pending' ? '/review?record=' + row.id : '/history?' + params
      return <Link key={row.id} to={to}>
        <span className={'recent-mark ' + row.status}>{row.company?.slice(0,1) || <History size={15}/>}</span>
        <span><b>{row.job_title || '未命名事项'}</b><small>{row.company}</small></span>
        <span className={'recent-status ' + row.status}>{status || '待更新'}</span>
        {date && <time dateTime={row.applied_at.replace(' ','T')}>{date === data.today ? row.applied_at.slice(11,16) : date.slice(5).replace('-','/')}</time>}
      </Link>
    })}</div>
  </section>
}

function ActivityLog() {
  const { logs, connected } = useWebSocket()
  const { stats } = useStats()
  const [open, setOpen] = useState(true)
  useEffect(() => { if (stats.task_running) setOpen(true) }, [stats.task_running])
  return <section className="card desk-log">
    <h2><button aria-expanded={open} aria-controls="activity-log" onClick={() => setOpen(!open)}>
      <Activity size={18}/>实时日志
      <span>{stats.task_running ? connected ? '实时更新中' : '正在重新连接' : logs.length ? logs[logs.length - 1].time : '暂无动态'}</span>
      <ChevronDown size={17}/></button></h2>
    <div hidden={!open} id="activity-log">
      {!logs.length ? <p>{stats.task_running ? '正在准备任务，请稍候。' : '启动任务后，这里会显示每一步进度。'}</p> :
        <ol aria-label="最新进度">{logs.slice().reverse().map((entry,index) =>
          <li key={logs.length-index} data-level={entry.level}><time>{entry.time}</time>{platformText(entry.message)}</li>)}</ol>}
    </div>
  </section>
}

export default function Dashboard() {
  const { stats, available, refreshStats } = useStats()
  const [revision, setRevision] = useState(0)
  const [data, setData] = useState<Overview>()
  const [failed, setFailed] = useState(false)
  const [loading, setLoading] = useState(true)
  const today = dayKey.format(new Date())
  const counts = [stats.success_count,stats.failed_count,stats.unconfirmed_count,stats.pending_review_count,stats.resumable_approved_count,stats.task_phase].join('/')
  useEffect(() => {
    const controller = new AbortController()
    let request = 0
    async function read() {
      const id = ++request
      try {
        const res = await apiFetch(import.meta.env.BASE_URL + 'api/overview',{signal:controller.signal,cache:'no-store'})
        if (!res.ok) throw new Error()
        const next = await res.json()
        if (!Array.isArray(next?.days) || !Array.isArray(next.recent) || !next.totals) throw new Error()
        if (!controller.signal.aborted && id === request) {
          setData(next)
          setFailed(false)
        }
      } catch {
        if (!controller.signal.aborted && id === request) setFailed(true)
      } finally {
        if (!controller.signal.aborted && id === request) setLoading(false)
      }
    }
    void read()
    function visible() { if (!document.hidden) void read() }
    const timer = window.setInterval(visible,30000)
    document.addEventListener('visibilitychange',visible)
    return () => {
      controller.abort()
      clearInterval(timer)
      document.removeEventListener('visibilitychange',visible)
    }
  }, [revision,counts,today])
  function reload() {
    setLoading(true)
    setRevision(n=>n+1)
    void refreshStats()
  }
  const empty = data?.recent.length === 0
  const logFirst = stats.task_running || stats.waiting_for_login
  return <div className={logFirst ? "desk is-running" : "desk"}>
    <div className="desk-heading">
      <h1>工作台</h1>
      <div><CalendarDays size={16}/>{dayLabel.format(new Date())}</div>
      <button className="btn btn-secondary btn-sm" aria-label="刷新工作台" onClick={reload} disabled={loading}><RefreshCw size={15} className={loading ? 'animate-spin' : ''}/><span>刷新</span></button>
    </div>
    {available === false && <div className="desk-alert" role="alert">暂时无法获取进度，任务可能仍在运行。请恢复连接后再操作。<button onClick={reload}>重试</button></div>}
    <TaskPanel revision={revision} reload={reload} empty={empty}/>
    {failed && <div className="desk-alert" role="alert">{data ? '概览更新失败，当前显示上次的记录。' : '概览加载失败，请检查网络。'}<button onClick={reload}>重试</button></div>}
    {data && !empty ? <>
      {data.totals.unconfirmed > 0 && <div className="desk-alert">
        <AlertCircle size={16}/>有 {data.totals.unconfirmed} 条投递待核实
        <Link to="/history?status=unconfirmed">查看记录</Link>
      </div>}
      <Summary data={data}/>
    </> : loading && !data && <div role="status" className="card flex items-center justify-center gap-2"><CircleDashed className="animate-spin" size={16}/>正在读取记录…</div>}
    {!cloud && <ActivityLog/>}
    {data && !empty && <div className="desk-panels"><Week days={data.days}/><Recent data={data}/></div>}
  </div>
}
