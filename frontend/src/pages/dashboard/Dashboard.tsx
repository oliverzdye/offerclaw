import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Activity, AlertCircle, ArrowRight, CalendarDays, CheckCheck, ChevronDown, ChevronRight, CircleDashed, FileCheck2, History, ListChecks, RefreshCw } from 'lucide-react'
import { useStats } from '../../contexts/StatsContext'
import { useWebSocket } from '../../hooks/useWebSocket'
import { TaskPanel } from './TaskPanel'
import { platformText } from '../../platforms'
import './dashboard.css'

type Day = {date:string; success:number; failed:number; dry_run:number; unconfirmed:number}
type Overview = {
  today:string
  days:Day[]
  totals:Omit<Day,'date'> & {pending:number; approved:number}
  recent:{id:number; job_title:string; company:string; status:string; applied_at:string}[]
}
const statusNames: Record<string,string> = {
  success:'已成功', failed:'未成功', unconfirmed:'待核实', pending:'待确认', approved:'待提交', dry_run:'已模拟', rejected:'已忽略', skipped:'已跳过',
}
const dayLabel = new Intl.DateTimeFormat('zh-CN',{month:'long',day:'numeric',weekday:'long',timeZone:'Asia/Shanghai'})
const dayKey = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'})

function Summary({ data }: { data: Overview }) {
  const cells = [
    { label:'待确认', value:data.totals.pending, icon:ListChecks, color:'violet', to:'/review' },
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

function Week({days}:{days:Day[]}) {
  const totals = days.map(day => day.success + day.failed + day.dry_run + (day.unconfirmed || 0))
  const max = Math.max(1,...totals)
  const total = totals.reduce((sum,n) => sum+n,0)
  return <section className="card desk-week">
    <div className="desk-caption"><h2>近 7 天动态</h2><span>共 {total} 条结果</span></div>
    <div className="desk-chart">
      {days.map((day,i) => {
        const details = day.date + '，成功 ' + day.success + '，失败 ' + day.failed + '，模拟 ' + day.dry_run + (day.unconfirmed ? '，待核实 ' + day.unconfirmed : '')
        return <Link key={day.date} to={'/history?date=' + day.date} title={details} aria-label={details}>
          <div>
            <b>{totals[i]}</b>
            {day.dry_run > 0 && <i className="chart-demo" style={{height: day.dry_run/max * 80 + '%'}}/>}
            {day.unconfirmed > 0 && <i className="chart-check" style={{height: day.unconfirmed/max * 80 + '%'}}/>}
            {day.failed > 0 && <i className="chart-fail" style={{height: day.failed/max * 80 + '%'}}/>}
            {day.success > 0 && <i className="chart-good" style={{height: day.success/max * 80 + '%'}}/>}
          </div>
          <span>{i === days.length-1 ? '今天' : day.date.slice(5).replace('-','/')}</span>
        </Link>
      })}
    </div>
    <div className="desk-legend"><span><i className="chart-good"/>成功</span><span><i className="chart-fail"/>失败</span><span><i className="chart-demo"/>模拟</span>{days.some(day=>day.unconfirmed>0) && <span><i className="chart-check"/>待核实</span>}</div>
  </section>
}

function Recent({data}:{data: Overview}) {
  return <section className="card desk-recent">
    <div className="desk-caption"><h2>最近记录</h2><Link to="/history">查看全部<ArrowRight size={14}/></Link></div>
    <div className="desk-rows">{data.recent.slice(0,4).map(row => {
      const date = row.applied_at.slice(0,10)
      return <Link key={row.id} to={'/history?date=' + date + (statusNames[row.status] ? '&status=' + row.status : '') + '&record=' + row.id}>
        <span className={'recent-mark ' + row.status}>{row.company?.slice(0,1) || <History size={15}/>}</span>
        <span><b>{row.job_title || '未命名事项'}</b><small>{row.company}</small></span>
        <span className={'recent-status ' + row.status}>{statusNames[row.status] || '待更新'}</span>
        <time dateTime={row.applied_at.replace(' ','T')}>{date === data.today ? row.applied_at.slice(11,16) : date.slice(5).replace('-','/')}</time>
      </Link>
    })}</div>
  </section>
}

function ActivityLog() {
  const { logs, connected } = useWebSocket()
  const { stats } = useStats()
  const [open, setOpen] = useState(stats.task_running)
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
    async function read() {
      try {
        const res = await fetch(import.meta.env.BASE_URL + 'api/overview',{signal:controller.signal,cache:'no-store'})
        if (!res.ok) throw new Error()
        const next = await res.json()
        if (!controller.signal.aborted) {
          setData(next)
          setFailed(false)
        }
      } catch {
        if (!controller.signal.aborted) setFailed(true)
      } finally {
        if (!controller.signal.aborted) setLoading(false)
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
    {available === false && <div className="desk-alert" role="alert">暂时无法确认任务进度，已暂停操作。<button onClick={reload}>重试</button></div>}
    <TaskPanel revision={revision} reload={reload} empty={empty}/>
    {failed && <div className="desk-alert" role="alert">概览暂时无法更新。<button onClick={reload}>重试</button></div>}
    {data && !empty ? <>
      {data.totals.unconfirmed > 0 && <div className="desk-alert">
        <AlertCircle size={16}/>有 {data.totals.unconfirmed} 条投递待核实
        <Link to="/history?status=unconfirmed">查看记录</Link>
      </div>}
      <Summary data={data}/>
      <div className="desk-panels"><Week days={data.days}/><Recent data={data}/></div>
    </> : loading && !data && <div role="status" className="card flex items-center justify-center gap-2"><CircleDashed className="animate-spin" size={16}/>正在读取记录…</div>}
    <ActivityLog/>
  </div>
}
