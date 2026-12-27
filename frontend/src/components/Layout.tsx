import { apiFetch } from '../apiFetch'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { AlertCircle, ArrowRight, CornerDownLeft, HelpCircle, History, LayoutDashboard, ListChecks, ListFilter, MapPin, Plus, Search, Settings, SlidersHorizontal, X } from 'lucide-react'
import { Logout } from './Account'
import { Brand } from './Brand'
import { taskPhase } from '../taskStatus'
import { useStats } from '../contexts/StatsContext'
import { cloud } from '../pages/config/model'
import type { JobPreset } from '../types'
import './layout.css'

const sections = [
  { path: '/dashboard', label: '工作台', icon: LayoutDashboard },
  { path: '/review', label: '待确认', icon: ListChecks },
  { path: '/history', label: '历史记录', icon: History },
  { path: '/config', label: '系统配置', icon: Settings },
]
const destinations = [
  ...sections, { path: '/config?add=1', label: '添加搜索方案', icon: Plus },
  { path: '/config?tab=filter', label: '筛选规则', icon: ListFilter },
  { path: '/config?tab=apply', label: '投递配置 · 简历与招呼语', icon: SlidersHorizontal },
  { path: '/history?status=unconfirmed', label: '待核实记录', icon: AlertCircle },
  { path: '/history?status=approved', label: '已确认待投递', icon: ListChecks },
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
    apiFetch(import.meta.env.BASE_URL + 'api/config', { signal: controller.signal })
      .then(res => res.ok ? res.json() : Promise.reject())
      .then(data => setPlans(data.search.job_presets || []))
      .catch(() => { if (!controller.signal.aborted) setOffline(true) })
    return () => controller.abort()
  }, [])
  const term = query.trim().toLowerCase()
  const matches = [
    ...destinations.filter(item => item.label.toLowerCase().includes(term)),
    ...plans.filter(plan => [plan.name, plan.city_name, plan.keywords].some(value => value.toLowerCase().includes(term)))
      .map(plan => ({path: '/dashboard?preset=' + encodeURIComponent(plan.id), label: plan.name + ' · ' + plan.city_name, icon: MapPin})),
  ]
  useEffect(() => { document.getElementById('jump-' + active)?.scrollIntoView({block:'nearest'}) }, [active, query])
  function go(index: number) {
    if (!matches[index]) return
    navigate(matches[index].path)
    close()
    window.scrollTo(0, 0)
  }
  return <dialog ref={dialog} className="df-dialog jump-dialog" aria-label="快速前往" onCancel={close}>
    <div className="jump-search"><Search size={19}/>
      <input role="combobox" aria-label="搜索页面或方案" aria-controls="jump-list" aria-autocomplete="list" aria-expanded
        aria-activedescendant={matches[active] ? 'jump-' + active : undefined} placeholder="搜索页面、方案、城市或关键词" value={query}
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
      ['/config?add=1','添加方案','填写职位名称和城市。搜索关键词留空时，使用职位名称。'],
      ['/config?tab=filter','调整筛选规则','设置月薪范围、偏好和排除条件，保存后生效。'],
      ...(cloud ? [] : [['/dashboard','开始搜索','核对方案、渠道和投递方式。人工确认模式下，搜索时不会联系对方。']]),
      ['/review',cloud ? '查看待确认' : '确认结果',cloud ? '在此查看匹配结果。请在本地工作台处理。' : '查看匹配依据，勾选同一平台的职位后再确认投递。'],
      ['/history','核对记录',cloud ? '按日期和状态查找记录。' : '结果不明确时，先核对平台记录，再将已发出的内容标记为已投递。'],
    ].map(([to,title,desc], i) => <Link key={to} to={to} onClick={close}><b>{i+1}</b><span><strong>{title}</strong>{desc}</span><ArrowRight size={16}/></Link>)}
  </dialog>
}

export default function Layout({ email, account }: { email: string; account?: number }) {
  const { pathname } = useLocation()
  const { stats, available } = useStats()
  const phase = taskPhase(stats, available)
  const [modal, setModal] = useState<'jump'|'guide'|null>(null)
  const count = available ? stats.pending_review_count : 0
  const needsAttention = !cloud && (stats.waiting_for_login || stats.boss_check_phase || stats.task_paused || stats.interrupted_task_resumable)
  const notice = pathname !== '/dashboard' && (available === false || (available && needsAttention))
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
      <Logout email={email} account={account}/>
      <Link className="phase-label" data-active={stats.task_running} data-attention={!!notice} to="/dashboard"><i/>{phase}</Link>
    </div></header>
    <div className="workspace-content">
      <aside className="rail">
        <section className="rail-summary">
          <div>当前阶段</div>
          <strong>{phase}</strong>
          <dl>
            <div><dt>本轮成功</dt><dd>{available ? stats.current_session_success_count : '—'}</dd></div>
            <div><dt>全部待确认</dt><dd>{available ? count : '—'}</dd></div>
            {available && stats.resumable_approved_count > 0 && <div><dt><Link to="/history?status=approved">已确认待投递</Link></dt><dd>{stats.resumable_approved_count}</dd></div>}
            {available && stats.unconfirmed_count > 0 && <div className="rail-warning"><dt><Link to="/history?status=unconfirmed">待核实</Link></dt><dd>{stats.unconfirmed_count}</dd></div>}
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
      <main className="page-area">
        {notice && <Link className="workspace-notice" to="/dashboard">
          <AlertCircle size={16}/>{phase}<span>返回工作台</span><ArrowRight size={15}/>
        </Link>}
        <Outlet context={email || (account ? 'account-' + account : '')}/>
      </main>
    </div>
    {modal === 'jump' && <QuickJump close={() => setModal(null)}/>}
    {modal === 'guide' && <Guide close={() => setModal(null)}/>}
  </div>
}
