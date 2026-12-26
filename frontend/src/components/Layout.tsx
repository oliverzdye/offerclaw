import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { ArrowRight, CornerDownLeft, HelpCircle, History, LayoutDashboard, ListChecks, MapPin, Plus, Search, Settings, SlidersHorizontal, X } from 'lucide-react'
import { Logout } from './Account'
import { Brand } from './Brand'
import { useStats } from '../contexts/StatsContext'
import type { JobPreset } from '../types'
import './layout.css'

const phaseLabels: Record<string, string> = {
  idle: '准备就绪', starting: '任务启动中', authenticating: '正在检查登录状态', waiting_login: '等待登录',
  searching: '正在搜索', review_pending: '等待人工确认', applying_approved: '处理已确认事项',
  applying: '正在投递', paused: '任务已暂停', stopped: '任务已停止', completed: '任务已完成',
  interrupted: '任务已中断', running: '任务执行中', waiting_verification: '等待安全验证',
}

const sections = [
  { path: '/dashboard', label: '工作台', icon: LayoutDashboard },
  { path: '/review', label: '待确认', icon: ListChecks },
  { path: '/history', label: '历史记录', icon: History },
  { path: '/config', label: '系统配置', icon: Settings },
]
const destinations = [
  ...sections, { path: '/config?add=1', label: '添加搜索方案', icon: Plus },
  { path: '/config?tab=apply', label: '调整处理方式', icon: SlidersHorizontal },
  { path: '/history?status=approved', label: '已确认待提交', icon: ListChecks },
  { path: '/history?status=failed', label: '查看失败记录', icon: History },
]

function QuickJump({ close }: {close: () => void}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [query, setQuery] = useState('')
  const [plans, setPlans] = useState<JobPreset[]>([])
  const [active, setActive] = useState(0)
  const [offline, setOffline] = useState(false)
  const navigate = useNavigate()
  useLayoutEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    fetch(import.meta.env.BASE_URL + 'api/config', { signal: controller.signal })
      .then(res => res.ok ? res.json() : Promise.reject())
      .then(data => setPlans(data.search.job_presets || []))
      .catch(() => { if (!controller.signal.aborted) setOffline(true) })
    return () => controller.abort()
  }, [])
  const matches = [...destinations, ...plans.map(plan => ({
    path: '/dashboard?preset=' + encodeURIComponent(plan.id), label: plan.name + ' · ' + plan.city_name, icon: MapPin,
  }))].filter(item => item.label.toLowerCase().includes(query.trim().toLowerCase()))
  useEffect(() => { document.getElementById('jump-' + active)?.scrollIntoView({block:'nearest'}) }, [active, query])
  function go(index: number) {
    if (!matches[index]) return
    navigate(matches[index].path)
    close()
  }
  return <dialog ref={dialog} className="df-dialog jump-dialog" aria-label="快速前往" onCancel={close}>
    <div className="jump-search"><Search size={19}/>
      <input role="combobox" aria-label="搜索页面或方案" aria-controls="jump-list" aria-autocomplete="list" aria-expanded
        aria-activedescendant={matches[active] ? 'jump-' + active : undefined} placeholder="搜索页面、方案或城市" value={query}
        onChange={e => { setQuery(e.target.value); setActive(0) }}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing || !matches.length) return
          if (e.key === 'Enter') { e.preventDefault(); go(active) }
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault()
            setActive((active + matches.length + (e.key === 'ArrowDown' ? 1 : -1)) % matches.length)
          }
        }}/>
      <button className="icon-button" aria-label="关闭" onClick={close}><X size={18}/></button>
    </div>
    <div role="listbox" id="jump-list" aria-label="可前往的位置">
      {matches.map(({ path, label, icon: Icon }, i) => <div role="option" aria-selected={active === i} key={path} id={'jump-' + i}
        onMouseMove={() => setActive(i)} onClick={() => go(i)}><Icon size={17}/>{label}{i === active && <CornerDownLeft size={16}/>}</div>)}
    </div>
    {matches.length === 0 && <p>没有匹配的页面或方案，换个关键词试试。</p>}
    <footer>{offline ? '暂时无法读取方案，仍可前往其他页面。' : '选择方案只会切换工作台的当前方案。'}</footer>
  </dialog>
}

function Guide({close}:{close:()=>void}) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const node = ref.current!
    node.showModal()
    return () => node.close()
  }, [])
  return <dialog className="df-dialog journey-guide" ref={ref} aria-label="使用指南" onCancel={close}>
    <div><h2>使用指南</h2><button className="icon-button" aria-label="关闭" onClick={close}><X size={19}/></button></div>
    {[
      ['/config?add=1','添加方案','填写名称和城市，保存常用的搜索条件。'],
      ['/dashboard','运行任务','选择方案后开始任务。需要登录时，在打开的窗口中完成登录。'],
      ['/review','确认结果','开启人工确认后，可逐条查看、选择或忽略。'],
      ['/history','回顾进度','按日期和状态筛选记录，继续处理未完成的事项。'],
    ].map(([to,title,desc], i) => <Link key={to} to={to} onClick={close}><b>{i+1}</b><span><strong>{title}</strong>{desc}</span><ArrowRight size={16}/></Link>)}
  </dialog>
}

export default function Layout({ email }: { email: string }) {
  const { pathname } = useLocation()
  const { stats, available } = useStats()
  const phase = available === false ? '连接中断' : phaseLabels[stats.task_phase] || '准备就绪'
  const [modal, setModal] = useState<'jump'|'guide'|null>(null)
  const count = stats.pending_review_count
  useEffect(() => { window.scrollTo(0, 0) }, [pathname])
  useEffect(() => {
    const shortcut = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
        e.preventDefault()
        setModal('jump')
      }
    }
    document.addEventListener('keydown', shortcut)
    return () => document.removeEventListener('keydown', shortcut)
  }, [])
  return <div className="workspace">
    <header className="app-header"><div className="header-inner">
      <Link to="/dashboard" className="home-link" aria-label="MistFold 首页"><Brand subtitle/></Link>
      <button aria-label="快速前往" aria-keyshortcuts="Meta+k Control+k" className="jump-trigger" onClick={() => setModal('jump')}>
        <Search size={17}/><span>快速前往</span><kbd>{/Mac|iPhone|iPad/.test(navigator.platform) ? '⌘ K' : 'Ctrl K'}</kbd>
      </button>
      <button className="guide-trigger" onClick={() => setModal('guide')} aria-label="使用指南"><HelpCircle size={18}/><span>使用指南</span></button>
      <Logout email={email}/>
      <div className="phase-label" data-active={stats.task_running}><i/>{phase}</div>
    </div></header>
    <div className="workspace-content">
      <aside className="rail">
        <section className="rail-summary">
          <div>当前阶段</div>
          <strong>{phase}</strong>
          <dl>
            <div><dt>本轮成功</dt><dd>{stats.current_session_success_count}</dd></div>
            <div><dt>剩余待确认</dt><dd>{count}</dd></div>
          </dl>
        </section>
        <nav aria-label="主导航">
          {sections.map(({ path, label, icon: Icon }) => <NavLink key={path} to={path}>
            <Icon size={19}/>{label}
            {path === '/review' && count > 0 && <small>{count > 99 ? '99+' : count}</small>}
            {path === '/dashboard' && stats.task_running && <i aria-label="任务运行中"/>}
          </NavLink>)}
        </nav>
      </aside>
      <main className="page-area"><Outlet context={email}/></main>
    </div>
    {modal === 'jump' && <QuickJump close={() => setModal(null)}/>}
    {modal === 'guide' && <Guide close={() => setModal(null)}/>}
  </div>
}
