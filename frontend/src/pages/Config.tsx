import { useEffect, useRef, useState } from 'react'
import { Link, useOutletContext, useSearchParams } from 'react-router-dom'
import { ArrowRight, CheckCircle2, ListFilter, Loader2, Search, Send, Save } from 'lucide-react'
import { useConfirm } from '../components/Confirm'
import { Jobs } from './config/Jobs'
import { Delivery, Filters } from './config/Options'
import { api, cloud, singleChannel, emptyPreset, fromServer, invalidTab, normalizeFilter, normalizeSearch, type AppConfig, type Preset, type Tab } from './config/model'
import './config/config.css'

const tabs = [
  { id: 'search', label: '搜索设置', icon: Search },
  { id: 'filter', label: '筛选规则', icon: ListFilter },
  { id: 'apply', label: '投递配置', icon: Send },
] as const

// In-memory only. Login/logout reloads the document. Never restore a draft
// to another account, or replace a recently uploaded file with an old one.
let pending: { owner: string; edits: Partial<AppConfig>; job: Preset | null } | null = null

export default function Config() {
  const owner = useOutletContext<string>()
  const [loaded, setLoaded] = useState<AppConfig>()
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const abort = new AbortController()
    setFailed(false)
    fetch(api + 'config', { signal: abort.signal, cache: 'no-store' })
      .then(async result => {
        if (!result.ok) throw new Error()
        const data = fromServer(await result.json())
        if (!abort.signal.aborted) setLoaded(data)
      })
      .catch(() => { if (!abort.signal.aborted) setFailed(true) })
    return () => abort.abort()
  }, [attempt])

  if (failed) return <div role="alert" className="card text-center">
    <p className="mb-4">配置加载失败，请检查网络后重试。</p>
    <button className="btn btn-secondary" onClick={() => setAttempt(n => n + 1)}>重新加载</button>
  </div>
  if (!loaded) return <div className="cfg-hint flex items-center justify-center gap-2 p-16" role="status">
    <Loader2 size={18} className="animate-spin" />正在加载配置…
  </div>
  return <Editor key={owner} owner={owner} initial={loaded} />
}

const differs = (a: unknown, b: unknown) => JSON.stringify(a) !== JSON.stringify(b)

function Editor({ owner, initial }: { owner: string; initial: AppConfig }) {
  const { ask, dialog } = useConfirm()
  const [params, setParams] = useSearchParams()
  const add = params.get('add') === '1'
  const routeTab = add ? 'search' : tabs.find(tab => tab.id === params.get('tab'))?.id || 'search'
  const [active, setActive] = useState<Tab>(routeTab)
  useEffect(() => setActive(routeTab), [routeTab])
  const [restored, setRestored] = useState(() => pending?.owner === owner ? pending : null)
  const [saved, setSaved] = useState(initial)
  const [config, setConfig] = useState<AppConfig>(() => ({
    ...initial, ...restored?.edits,
    apply: { ...initial.apply, ...restored?.edits.apply, resume_file: initial.apply.resume_file },
  }))
  const [draft, setDraft] = useState<Preset | null>(() => restored?.job ||
    (add || !config.search.job_presets.length ? emptyPreset(config.search.city_name) : null))
  const [busy, setBusy] = useState<'jobs' | 'config' | 'upload' | null>(null)
  const [jobError, setJobError] = useState(false)
  const [savedJobs, setSavedJobs] = useState(false)
  const [addedId, setAddedId] = useState('')
  const [feedback, setFeedback] = useState<'saved' | 'failed' | null>(null)
  const [uploadError, setUploadError] = useState('')
  const [uploaded, setUploaded] = useState(false)
  const immediate = useRef(false)
  const focusInvalid = useRef(false)
  const lastAdd = useRef(add)
  useEffect(() => {
    if (add && !lastAdd.current) setDraft(current => current || emptyPreset(config.search.city_name))
    lastAdd.current = add
  }, [add, config.search.city_name])
  useEffect(() => {
    if (focusInvalid.current) {
      focusInvalid.current = false
      document.querySelector<HTMLElement>('.cfg [aria-invalid=true]')?.focus()
    } else {
      window.scrollTo(0, 0)
    }
  }, [active])

  const invalid = invalidTab(config)
  const dirty = {
    search: differs(normalizeSearch(config.search), saved.search),
    filter: differs(config.filter, saved.filter),
    apply: differs(config.apply, saved.apply),
  }
  const dirtySettings = dirty.filter || dirty.apply
  const dirtyJob = !!draft && !!(draft.name || draft.keywords || draft.city_name !== (config.search.city_name || '北京'))
  const hasDraft = dirtySettings || dirty.search || dirtyJob

  useEffect(() => {
    pending = hasDraft ? {
      owner, job: dirtyJob ? draft : null,
      edits: {
        ...(dirty.search && { search: config.search }),
        ...(dirty.filter && { filter: config.filter }),
        ...(dirty.apply && { apply: config.apply }),
      },
    } : null
  }, [owner, config, draft, dirtyJob, dirty.search, dirty.filter, dirty.apply, hasDraft])

  function openTab(tab: Tab) {
    // Switch controls before the router's deferred query string update.
    setActive(tab)
    setParams(tab === 'search' ? {} : { tab }, { replace: true, preventScrollReset: true })
  }

  function changeSearch(search: AppConfig['search'], now = false) {
    immediate.current = now
    const jobs = search.job_presets
    if (jobs.length > config.search.job_presets.length) setAddedId(jobs[jobs.length - 1].id)
    else if (!jobs.some(job => job.id === addedId) || search.default_job_preset_id !== config.search.default_job_preset_id) setAddedId('')
    setJobError(false)
    setSavedJobs(false)
    setConfig(current => ({ ...current, search }))
  }

  async function saveJobs(search: AppConfig['search']) {
    const snapshot = normalizeSearch(search)
    setBusy('jobs')
    setJobError(false)
    try {
      const { job_presets, default_job_preset_id } = snapshot
      const result = await fetch(api + 'config/jobs', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ job_presets, default_job_preset_id }), keepalive: true,
      })
      if (!result.ok || !(await result.json()).success) throw new Error()
      setSaved(current => ({ ...current, search: snapshot }))
      setSavedJobs(true)
    } catch {
      setJobError(true)
    } finally {
      setBusy(null)
    }
  }

  useEffect(() => {
    if (busy || jobError || !dirty.search || invalid === 'search') return
    if (immediate.current) {
      immediate.current = false
      void saveJobs(config.search)
      return
    }
    // Flush valid inline edits before leaving for the dashboard.
    let waiting = true
    function flush() {
      if (!waiting) return
      waiting = false
      void saveJobs(config.search)
    }
    function beforeLink(event: MouseEvent) {
      if (event.target instanceof Element && event.target.closest('a[href]')) flush()
    }
    function leaveFields(event: FocusEvent) {
      if (!(event.target instanceof Element)) return
      const fields = event.target.closest('.cfg-job-fields')
      if (fields && event.relatedTarget instanceof Node && !fields.contains(event.relatedTarget)) flush()
    }
    const timer = window.setTimeout(flush, 550)
    document.addEventListener('click', beforeLink, true)
    window.addEventListener('popstate', flush)
    document.addEventListener('focusout', leaveFields)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('click', beforeLink, true)
      window.removeEventListener('popstate', flush)
      document.removeEventListener('focusout', leaveFields)
    }
  }, [config.search, dirty.search, invalid, busy, jobError])

  function discard() {
    ask({
      title: '放弃未保存的修改？',
      detail: '将恢复上次保存的筛选规则和投递配置。搜索方案和已上传的简历会保留。',
      action: '放弃修改',
      accept: () => {
        setConfig(current => ({ ...current, apply: saved.apply, filter: saved.filter }))
        setRestored(null)
        setFeedback(null)
      },
    })
  }

  async function save() {
    if (busy) return
    if (invalid) {
      if (active === invalid) document.querySelector<HTMLElement>('.cfg [aria-invalid=true]')?.focus()
      else {
        focusInvalid.current = true
        openTab(invalid)
      }
      return
    }
    const snapshot = { ...config, search: normalizeSearch(config.search), filter: normalizeFilter(config.filter) }
    setBusy('config')
    setFeedback(null)
    try {
      const result = await fetch(api + 'config', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ config: snapshot }),
      })
      if (!result.ok || !(await result.json()).success) throw new Error()
      setSaved(snapshot)
      // A slow response must not replace newer changes.
      setConfig(current => current.filter === config.filter ? { ...current, filter: snapshot.filter } : current)
      setRestored(null)
      setFeedback('saved')
      setJobError(false)
    } catch {
      setFeedback('failed')
    } finally {
      setBusy(null)
    }
  }

  async function upload(file: File) {
    if (busy) return
    setUploaded(false)
    if (!/\.(pdf|docx?)$/i.test(file.name)) return setUploadError('请选择 PDF 或 Word 文件。')
    if (!file.size || file.size > 10 * 1024 * 1024) return setUploadError('请选择有内容且不超过 10 MB 的文件。')
    setUploadError('')
    setBusy('upload')
    try {
      const form = new FormData()
      form.append('file', file)
      const result = await fetch(api + 'resume/upload', { method: 'POST', body: form })
      const data = await result.json()
      if (!result.ok || !data.success || !data.resume_file) throw new Error()
      const withResume = (current: AppConfig) => ({ ...current, apply: { ...current.apply, resume_file: data.resume_file } })
      setConfig(withResume)
      setSaved(withResume)
      setUploaded(true)
    } catch {
      setUploadError('简历上传失败，请检查网络后重新选择文件。')
    } finally {
      setBusy(null)
    }
  }

  const status = <div className={dirtySettings ? 'cfg-job-status' : 'cfg-job-status cfg-sticky'} role="status">
    {invalid === 'search' ? <span className="cfg-error">请补全搜索方案，修改尚未保存。</span>
      : jobError ? <>
          <span className="cfg-error">暂时无法保存，修改已保留。</span>
          <button className="btn btn-secondary btn-sm" disabled={!!busy} onClick={() => saveJobs(config.search)}>重试保存</button>
        </>
      : dirty.search || busy === 'jobs' ? <span className="cfg-hint">正在保存搜索方案…</span>
      : savedJobs && (config.search.job_presets.length
        ? <Link to={addedId ? '/dashboard?preset=' + encodeURIComponent(addedId) : '/dashboard'} className="btn btn-primary"><CheckCircle2 size={16} />岗位已保存，返回工作台<ArrowRight size={16} /></Link>
        : <span className="cfg-success">搜索方案已删除</span>)}
  </div>

  return <div className="cfg">
    {dialog}
    <div className="cfg-heading">
      <h1>系统配置</h1>
      <p>{cloud ? '可在这里管理当前账号的设置。启动任务请前往本地工作台。' : '设置仅用于当前账号。保存后，下一次任务将使用新设置。'}</p>
    </div>
    <div className="card cfg-main">
      <div role="group" aria-label="配置分类" className="cfg-tabs">
        {tabs.map(({ id, label, icon: Icon }) => <button key={id} aria-pressed={active === id}
          onClick={() => openTab(id)}>
          <Icon size={17} />{label}{dirty[id] && <span aria-hidden="true" className="cfg-dot" />}
        </button>)}
      </div>
      {active === 'search' && <Jobs search={config.search} change={changeSearch} draft={draft}
        focus={add} status={status} changeDraft={next => {
          setDraft(next)
          if (!next && add) openTab('search')
        }} />}
      {active === 'filter' && <Filters value={config.filter}
        change={filter => { setFeedback(null); setConfig(current => ({ ...current, filter })) }} />}
      {active === 'apply' && <Delivery value={config.apply} bossReview={!singleChannel && config.search.boss_review_first !== false}
        change={apply => {
          setFeedback(null)
          setConfig(current => ({ ...current, apply: { ...apply, resume_file: current.apply.resume_file } }))
        }}
        upload={upload} uploading={busy === 'upload'} disabled={!!busy} uploadError={uploadError} uploaded={uploaded} />}
      {(active !== 'search' || dirtySettings || busy === 'config') && <footer className="cfg-actions">
        <div role="status">
          {invalid ? <span className="cfg-error">请检查{tabs.find(tab => tab.id === invalid)?.label}</span>
            : feedback === 'failed' ? <span className="cfg-error">保存失败，请检查网络后重试。</span>
            : dirtySettings ? <span className="cfg-hint">{restored ? '已恢复草稿' : '尚未保存'}</span>
            : feedback === 'saved' ? <span className="cfg-success">配置已更新</span>
            : <span className="cfg-hint">暂无修改</span>}
        </div>
        {dirtySettings && <button className="btn btn-ghost btn-sm" disabled={!!busy} onClick={discard}>放弃修改</button>}
        <button className="btn btn-primary" disabled={!!busy || (!dirtySettings && !jobError && !invalid)} onClick={save}>
          {busy === 'config' ? <Loader2 size={17} className="animate-spin" /> : <Save size={17} />}
          {busy === 'config' ? '正在保存' : '保存配置'}
        </button>
      </footer>}
    </div>
  </div>
}
