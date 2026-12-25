import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, Eye, EyeOff, LockKeyhole, Mail, ShieldCheck, Loader2, LogOut } from 'lucide-react'
import { Brand, flightArt } from './Brand'
import './account.css'

const base = import.meta.env.BASE_URL + 'api/auth/'
const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('dayfold-account') : null
if (channel) channel.onmessage = () => window.location.reload()
window.addEventListener('pageshow', event => { if (event.persisted) window.location.reload() })

function refresh() {
  channel?.postMessage('changed')
  window.location.reload()
}

export function Logout({ email }: { email: string }) {
  const [status, setStatus] = useState<'idle'|'busy'|'error'>('idle')
  async function logout(e: FormEvent) {
    if (!email) return
    e.preventDefault()
    setStatus('busy')
    try {
      const response = await fetch(base + 'logout', { method: 'POST' })
      if (response.ok || response.status === 401) return refresh()
    } catch { /* allow another attempt */ }
    setStatus('error')
  }
  const label = status === 'error' ? '退出失败，请重试' : '退出登录'
  return <form className="account-id" onSubmit={logout} method="post" action={import.meta.env.BASE_URL + 'account/logout'}>
    <b aria-hidden>{email[0]?.toUpperCase() || 'D'}</b>
    <span title={email}>{email || '我的账号'}</span>
    <button className="icon-button" disabled={status === 'busy'} title={label} aria-label={label}>
      {status === 'busy' ? <Loader2 size={18} className="animate-spin"/> : <LogOut size={18}/>}
    </button>
    {status === 'error' && <small role="alert">{label}</small>}
  </form>
}

const accountErrors: Record<number, string> = {
  400: '请检查邮箱格式和密码长度',
  401: '邮箱或密码有误，请重新输入',
  409: '这个邮箱已经注册过了，请返回登录',
  429: '尝试次数过多，请一分钟后重试',
}

export function Account({ children }: { children: (email: string) => ReactNode }) {
  const [email, setEmail] = useState<string | null>()
  const [register, setRegister] = useState(false)
  const [visible, setVisible] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [invalid, setInvalid] = useState('')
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
        if (email === undefined) setError('')
        setEmail(next)
      } catch {
        if (active && email === undefined) setError('暂时无法连接，点击重试')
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
    const form = event.currentTarget
    const fields = new FormData(form)
    const address = String(fields.get('email')).trim()
    const password = String(fields.get('password'))
    const badEmail = !/^[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+$/.test(address)
    if (badEmail || password.length < 8) {
      const field = badEmail ? 'email' : 'password'
      setInvalid(field)
      setError(badEmail ? '请输入完整的邮箱地址' : '密码需要至少 8 个字符')
      form.querySelector<HTMLInputElement>('#' + field)?.focus()
      return
    }
    setBusy(true)
    setError('')
    try {
      const res = await fetch(base + (register ? 'register' : 'login'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: address, password }),
      })
      if (res.ok) return refresh()
      setError(accountErrors[res.status] || '暂时无法登录，请稍后重试')
    } catch {
      setError('连接失败，请检查网络后重试')
    }
    setBusy(false)
  }
  function clearError() { setError(''); setInvalid('') }
  if (typeof email === 'string') return children(email)
  if (email === undefined) return <main className="grid min-h-[100dvh] place-items-center">
    {error ? <button className="btn btn-secondary" onClick={() => window.location.reload()}>{error}</button> : <Loader2 aria-label="正在检查登录状态" className="animate-spin text-[var(--accent-primary)]"/>}
  </main>
  return <main className="welcome">
    <div className="welcome-art"><img alt="" src={flightArt}/></div>
    <section>
      <form onSubmit={submit} noValidate onInput={clearError}>
        <Brand/>
        <h1>{register ? '创建账号' : '登录工作台'}</h1>
        <p>{register ? '设置邮箱和密码即可使用，无需验证邮箱。' : '查看任务进度，处理待确认事项。'}</p>
        <label htmlFor="email" className="label">邮箱</label>
        <div className="login-field">
          <Mail size={18}/>
          <input className="input" id="email" name="email" autoComplete="username" type="email" maxLength={254}
            placeholder="name@example.com" required aria-invalid={invalid === 'email'} aria-describedby={invalid === 'email' ? 'account-error' : undefined}/>
        </div>
        <label htmlFor="password" className="label">密码</label>
        <div className="login-field">
          <LockKeyhole size={18}/>
          <input key={String(register)} className="input" id="password" name="password" type={visible ? 'text' : 'password'}
            autoComplete={register ? 'new-password' : 'current-password'} required minLength={8} maxLength={128} placeholder={register ? '至少 8 个字符' : '请输入密码'}
            aria-invalid={invalid === 'password'} aria-describedby={invalid === 'password' ? 'account-error' : undefined}/>
          <button type="button" onClick={() => setVisible(!visible)} className="icon-button" aria-label={visible ? '隐藏密码' : '显示密码'}>
            {visible ? <EyeOff size={18}/> : <Eye size={18}/>}
          </button>
        </div>
        {error && <div role="alert" id="account-error">{error}</div>}
        <button type="submit" disabled={busy} className="btn btn-primary">
          {busy ? <Loader2 className="animate-spin" size={18}/> : <>{register ? '注册并登录' : '登录'}<ArrowRight size={18}/></>}
        </button>
        <div className="switch-login">{register ? '已有账号？' : '还没有账号？'}
          <button type="button" disabled={busy} onClick={() => { setRegister(!register); setVisible(false); clearError() }}>{register ? '返回登录' : '注册账号'}</button>
        </div>
        <small><ShieldCheck size={15}/>每个账号独立保存设置和历史记录</small>
      </form>
    </section>
  </main>
}
