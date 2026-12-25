import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, Eye, EyeOff, LockKeyhole, Mail, ShieldCheck } from 'lucide-react'

const base = import.meta.env.BASE_URL + 'api/auth/'
const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('dayfold-account') : null
if (channel) channel.onmessage = () => window.location.reload()
window.addEventListener('pageshow', event => { if (event.persisted) window.location.reload() })

function refresh() {
  channel?.postMessage('changed')
  window.location.reload()
}

export function Logout({ email }: { email: string }) {
  const [failed, setFailed] = useState(false)
  if (!email) return (
    <form className="ml-auto" method="post" action={import.meta.env.BASE_URL + 'account/logout'}>
      <button className="btn btn-secondary btn-sm">退出登录</button>
    </form>
  )
  async function logout() {
    try {
      const response = await fetch(base + 'logout', { method: 'POST' })
      if (response.ok || response.status === 401) return refresh()
    } catch { /* offer a retry */ }
    setFailed(true)
  }
  return <div className="ml-auto flex flex-col items-end gap-1 sm:flex-row sm:items-center sm:gap-3">
    <span title={email} className="max-w-[35vw] truncate text-xs text-slate-300 sm:max-w-48">{email}</span>
    <button className="btn btn-secondary btn-sm whitespace-nowrap" onClick={logout}>{failed ? '重试退出' : '退出登录'}</button>
  </div>
}

export function Account({ children }: { children: (email: string) => ReactNode }) {
  const [email, setEmail] = useState<string | null>()
  const [register, setRegister] = useState(false)
  const [visible, setVisible] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    async function check() {
      try {
        const res = await fetch(base + 'me', { cache: 'no-store' })
        if (!res.ok) throw new Error()
        const data = await res.json()
        if (!active) return
        const next = data.external ? '' : data.email
        if (email !== undefined && email !== next) return window.location.reload()
        setEmail(next)
      } catch {
        if (active && email === undefined) setError('暂时无法连接，请刷新重试')
      }
    }
    void check()
    const timer = window.setInterval(check, 30000)
    window.addEventListener('focus', check)
    return () => { active = false; clearInterval(timer); window.removeEventListener('focus', check) }
  }, [email])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const fields = new FormData(event.currentTarget)
    setBusy(true)
    setError('')
    try {
      const res = await fetch(base + (register ? 'register' : 'login'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(Object.fromEntries(fields)),
      })
      if (res.ok) return refresh()
      const result = await res.json()
      setError(typeof result.detail === 'string' ? result.detail : '请检查邮箱和密码')
    } catch {
      setError('连接失败，请稍后重试')
    }
    setBusy(false)
  }

  if (typeof email === 'string') return children(email)
  if (email === undefined) return <main className="grid min-h-screen place-items-center">
    {error ? <button className="btn btn-secondary" onClick={() => window.location.reload()}>{error}</button> : '正在检查登录状态…'}
  </main>
  return (
    <main className="grid min-h-[100dvh] place-items-center px-5 py-10" style={{background: 'radial-gradient(ellipse at 50% 12%, #10333588, transparent 58%)'}}>
      <section className="w-full max-w-[400px]">
        <div className="mb-7 flex items-center justify-center gap-3 text-2xl font-semibold">
          <img src={import.meta.env.BASE_URL + 'favicon.svg'} alt="" width="42" height="42" />Dayfold
        </div>
        <form onSubmit={submit} className="rounded-3xl border border-[var(--border-default)] bg-[var(--bg-base)] p-6 shadow-2xl sm:p-8">
          <h1 className="text-[23px] font-semibold">{register ? '创建账号' : '登录工作台'}</h1>
          <p className="mt-2 mb-6 text-sm text-slate-400">{register ? '使用邮箱和密码注册，无需验证邮箱。' : '查看任务进度，处理待确认事项。'}</p>
          <label htmlFor="email" className="label">邮箱</label>
          <div className="relative mb-5">
            <Mail size={17} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input className="input !pl-10 !h-12 !text-base" id="email" name="email" autoComplete="username" type="email" maxLength={254} placeholder="name@example.com" required />
          </div>
          <label htmlFor="password" className="label">密码</label>
          <div className="relative">
            <LockKeyhole size={17} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input key={String(register)} className="input !px-10 !h-12 !text-base" id="password" name="password" type={visible ? 'text' : 'password'} autoComplete={register ? 'new-password' : 'current-password'} required minLength={8} maxLength={128} placeholder={register ? '至少 8 个字符' : '请输入密码'} />
            <button type="button" onClick={() => setVisible(!visible)} className="absolute right-0 top-0 grid h-12 w-11 place-items-center rounded-lg text-slate-400 hover:text-white focus-visible:ring-2 focus-visible:ring-teal-300" aria-label={visible ? '隐藏密码' : '显示密码'}>
              {visible ? <EyeOff size={18} /> : <Eye size={18} />}
            </button>
          </div>
          {error && <p role="alert" className="mt-3 text-sm text-rose-300">{error}</p>}
          <button type="submit" disabled={busy} className="btn btn-primary mt-6 h-12 w-full">{busy ? '请稍候…' : register ? '注册并登录' : '登录'}<ArrowRight size={17}/></button>
          <div className="mt-5 text-center text-sm text-slate-400">{register ? '已有账号？' : '还没有账号？'}
            <button type="button" disabled={busy} className="rounded px-1 py-1 text-[var(--accent-primary)] hover:underline focus-visible:ring-2 focus-visible:ring-teal-300" onClick={() => { setRegister(!register); setVisible(false); setError('') }}>{register ? '返回登录' : '注册账号'}</button>
          </div>
        </form>
        <p className="mt-6 flex items-center justify-center gap-2 text-xs text-slate-400"><ShieldCheck size={15}/>每个账号独立保存设置和历史记录</p>
      </section>
    </main>
  )
}
