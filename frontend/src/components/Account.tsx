import { apiFetch, resetWorkspace, sessionEnded } from '../apiFetch'
import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, Eye, EyeOff, LockKeyhole, Mail, ShieldCheck, Loader2, LogOut } from 'lucide-react'
import { Brand } from './Brand'
import './account.css'

const base = import.meta.env.BASE_URL + 'api/auth/'
const cloud = import.meta.env.VITE_CLOUD_APPLY_UNAVAILABLE === 'true'
const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('mistfold-account') : null
if (channel) channel.onmessage = event => {
  if (event.data === 'changed') resetWorkspace(true)
}
window.addEventListener('pageshow', event => { if (event.persisted) resetWorkspace(true) })

function notifyGatewayChange() {
  // The gateway sets a short-lived notification after a successful sign-in.
  // Consume it before broadcasting so receiving tabs never echo the event.
  const changed = () => document.cookie.split(';').some(pair => pair.trim() === 'mistfold_account_changed=1')
  if (!changed()) return
  document.cookie = 'mistfold_account_changed=; Max-Age=0; Path=' + import.meta.env.BASE_URL + '; Secure; SameSite=Strict'
  if (!changed()) channel?.postMessage('changed')
}

function refresh() {
  channel?.postMessage('changed')
  window.location.reload()
}

export function Logout({ email, account }: { email: string; account?: number }) {
  const [status, setStatus] = useState<'idle'|'busy'|'error'>('idle')
  async function logout(e: FormEvent) {
    if (!email) return
    e.preventDefault()
    setStatus('busy')
    try {
      const response = await apiFetch(base + 'logout', { method: 'POST' })
      if (response.ok || response.status === 401) return refresh()
    } catch { /* allow another attempt */ }
    setStatus('error')
  }
  const label = status === 'error' ? '退出失败，请重试' : '退出登录'
  const identity = account ? '账号 ' + account : email || '我的账号'
  return <form className="account-id" onSubmit={logout} method="post" action={import.meta.env.BASE_URL + 'account/logout'}>
    <span title={identity}>{identity}</span>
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

export function Account({ children }: { children: (email: string, account?: number) => ReactNode }) {
  const [email, setEmail] = useState<string | null>()
  const [account, setAccount] = useState<number>()
  const [ended, setEnded] = useState(false)
  const [verifying, setVerifying] = useState(false)
  const [register, setRegister] = useState(false)
  const [visible, setVisible] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [invalid, setInvalid] = useState('')
  useEffect(() => {
    let active = true
    let pending = false
    let repeat = false
    async function check() {
      if (!active || ended) return
      if (pending) {
        repeat = true
        return
      }
      pending = true
      try {
        const res = await apiFetch(base + 'me', { cache: 'no-store', signal: AbortSignal.timeout(12000) })
        if (!res.ok) throw new Error()
        const data = await res.json()
        if (!active || repeat) return
        const next = data.external ? '' : data.email
        const slot = cloud && data.external && [1, 2, 3].includes(data.account) ? data.account : undefined
        if (email !== undefined && (email !== next || slot !== account)) return resetWorkspace(true)
        if (cloud && data.external && email === undefined) notifyGatewayChange()
        if (email === undefined || cloud) setError('')
        if (cloud) setVerifying(document.hidden)
        setAccount(slot)
        setEmail(next)
      } catch {
        if (active && (email === undefined || cloud)) setError('暂时无法连接，点击重试')
      } finally {
        pending = false
        if (repeat) {
          repeat = false
          void check()
        }
      }
    }
    function visibility() {
      if (document.hidden) setVerifying(true)
      else void check()
    }
    function signOut() { setEnded(true) }
    if (email === undefined) queueMicrotask(check)
    const timer = window.setInterval(check, 30000)
    window.addEventListener('focus', check)
    window.addEventListener(sessionEnded, signOut)
    if (cloud) document.addEventListener('visibilitychange', visibility)
    return () => {
      active = false
      clearInterval(timer)
      window.removeEventListener('focus', check)
      window.removeEventListener(sessionEnded, signOut)
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [email, account, ended])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = event.currentTarget
    const fields = new FormData(form)
    const address = String(fields.get('email')).trim()
    const password = String(fields.get('password'))
    const badEmail = !/^[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+$/.test(address)
    if (badEmail || Array.from(password).length < 8) {
      const field = badEmail ? 'email' : 'password'
      setInvalid(field)
      setError(badEmail ? '请输入完整的邮箱地址' : '密码需要至少 8 个字符')
      form.querySelector<HTMLInputElement>('#' + field)?.focus()
      return
    }
    setBusy(true)
    setError('')
    try {
      const res = await apiFetch(base + (register ? 'register' : 'login'), {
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
  if (ended) return <main className="grid min-h-[100dvh] place-items-center">
    <a className="btn btn-secondary" href={import.meta.env.BASE_URL}>登录状态已变化，重新进入工作台</a>
  </main>
  const checking = <main className="grid min-h-[100dvh] place-items-center">
    {error ? <button className="btn btn-secondary" onClick={() => window.location.reload()}>{error}</button> : <Loader2 aria-label="正在检查登录状态" className="animate-spin text-[var(--accent-primary)]"/>}
  </main>
  if (typeof email === 'string') return cloud ? <>
    <div data-account-view="" hidden={verifying}>{children(email, account)}</div>
    {verifying && checking}
  </> : children(email)
  if (email === undefined) return checking
  return <main className="welcome">
    <section>
      <Brand/>
      <form onSubmit={submit} noValidate onInput={clearError} aria-busy={busy}>
        <h1>{register ? '创建账号' : '登录工作台'}</h1>
        <p>{register ? '使用邮箱和至少 8 个字符的密码注册。' : '查看任务进度，处理待确认事项。'}</p>
        <label htmlFor="email" className="label">邮箱</label>
        <div className="login-field">
          <Mail size={18} aria-hidden="true"/>
          <input className="input" id="email" name="email" autoComplete="username" type="email" maxLength={254}
            autoCapitalize="none" spellCheck={false} enterKeyHint="next" disabled={busy}
            placeholder="name@example.com" required aria-invalid={invalid === 'email'} aria-describedby={invalid === 'email' ? 'account-error' : undefined}/>
        </div>
        <label htmlFor="password" className="label">密码</label>
        <div className="login-field">
          <LockKeyhole size={18} aria-hidden="true"/>
          <input key={String(register)} className="input" id="password" name="password" type={visible ? 'text' : 'password'}
            autoCapitalize="none" spellCheck={false} enterKeyHint="go" disabled={busy}
            autoComplete={register ? 'new-password' : 'current-password'} required minLength={8} maxLength={128} placeholder={register ? '至少 8 个字符' : '请输入密码'}
            aria-invalid={invalid === 'password'} aria-describedby={invalid === 'password' ? 'account-error' : undefined}/>
          <button type="button" onClick={() => setVisible(!visible)} className="icon-button" disabled={busy}
            aria-controls="password" aria-label={visible ? '隐藏密码' : '显示密码'}>
            {visible ? <EyeOff size={18} aria-hidden="true"/> : <Eye size={18} aria-hidden="true"/>}
          </button>
        </div>
        <div role="alert" id="account-error" aria-atomic="true">{error}</div>
        <button type="submit" disabled={busy} aria-busy={busy} className="btn btn-primary">
          {register ? '注册并登录' : '登录'}
          {busy ? <Loader2 className="animate-spin" size={18} aria-hidden="true"/> : <ArrowRight size={18} aria-hidden="true"/>}
        </button>
        <div className="switch-login">{register ? '已有账号？' : '还没有账号？'}
          <button type="button" disabled={busy} onClick={() => { setRegister(!register); setVisible(false); clearError() }}>{register ? '返回登录' : '注册账号'}</button>
        </div>
      </form>
      <small><ShieldCheck size={15}/>每个账号独立保存设置和历史记录</small>
    </section>
  </main>
}
