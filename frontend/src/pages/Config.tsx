import { apiFetch } from '../apiFetch'
import { useEffect, useRef, useState } from 'react'
import { Link, useOutletContext, useSearchParams } from 'react-router-dom'
import { ArrowRight, CheckCircle2, ListFilter, Loader2, Search, Send, Save } from 'lucide-react'
import { useConfirm } from '../components/Confirm'
import { Jobs } from './config/Jobs'
import { Delivery, Filters } from './config/Options'
import {
  api, cloud, differs, emptyPreset, fromServer, invalidSettings, mergePlans, normalizeFilter, normalizeSearch, plans,
  readSettings, restoreEdits, settingsEdits, singleChannel, validPreset, type AppConfig, type Preset, type Tab,
} from './config/model'
import './config/config.css'

const tabs = [
  { id: 'search', label: '搜索设置', icon: Search },
  { id: 'filter', label: '筛选规则', icon: ListFilter },
  { id: 'apply', label: '投递配置', icon: Send },
] as const

// In-memory only. Login/logout reloads the document. Never restore a draft
// to another account, or replace a recently uploaded file with an old one.
type Draft = {
  owner: string
  search?: { current: AppConfig['search']; previous: AppConfig['search'] }
  settings: ReturnType<typeof settingsEdits>
  job: Preset | null
}
let pending: Draft | null = null

export default function Config() {
  const owner = useOutletContext<string>()
  const [loaded, setLoaded] = useState<AppConfig>()
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const abort = new AbortController()
    setFailed(false)
    readSettings(abort.signal)
      .then(data => { if (!abort.signal.aborted) setLoaded(data) })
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

function Editor({ owner, initial }: { owner: string; initial: AppConfig }) {
  const { ask, dialog } = useConfirm()
  const [params, setParams] = useSearchParams()
  const add = params.get('add') === '1'
  const requested = params.get('preset')
  const routeTab = add ? 'search' : tabs.find(tab => tab.id === params.get('tab'))?.id || 'search'
  const [active, setActive] = useState<Tab>(routeTab)
  useEffect(() => setActive(routeTab), [routeTab])
  const [restored, setRestored] = useState(() => {
    if (pending?.owner !== owner) return null
    // An in-flight save may already have succeeded while we were away.
    if (pending.search && !differs(plans(pending.search.current), plans(initial.search))) {
      return { ...pending, search: undefined }
    }
    return pending
  })
  const [saved, setSaved] = useState(() => ({ ...initial, search: restored?.search?.previous ?? initial.search }))
  const [conflict, setConflict] = useState(() => differs(plans(saved.search), plans(initial.search)) ? initial.search : null)
  const [config, setConfig] = useState<AppConfig>(() => ({
    ...restoreEdits(initial, restored?.settings),
    search: restored?.search?.current ?? initial.search,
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
    } else if (active === 'search' && requested && !add) {
      document.querySelector('.cfg-job[data-requested]')?.scrollIntoView({ block: 'nearest' })
    } else {
      window.scrollTo(0, 0)
    }
  }, [active, requested, add])

  const invalid = invalidSettings(config)
  const invalidSearch = !config.search.job_presets.every(validPreset)
  const dirty = {
    search: differs(plans(config.search), plans(saved.search)),
    filter: differs(config.filter, saved.filter),
    apply: differs(config.apply, saved.apply),
  }
  const dirtySettings = dirty.filter || dirty.apply
  const dirtyJob = !!draft && !!(draft.name || draft.keywords || draft.city_name !== (config.search.city_name || '北京'))
  const hasDraft = dirtySettings || dirty.search || dirtyJob
  const returnId = config.search.job_presets.find(job => job.id === (addedId || requested))?.id
  const dashboard = returnId ? '/dashboard?preset=' + encodeURIComponent(returnId) : '/dashboard'

  useEffect(() => {
    pending = hasDraft ? {
      owner, job: dirtyJob ? draft : null,
      ...(dirty.search && { search: { current: config.search, previous: saved.search } }),
      settings: settingsEdits(config, saved),
    } : null
  }, [owner, config, saved, draft, dirtyJob, dirty.search, dirty.filter, dirty.apply, hasDraft])

  function openTab(tab: Tab) {
    // Switch controls before the router's deferred query string update.
    setActive(tab)
    setParams({
      ...(tab !== 'search' && { tab }),
      ...(requested && { preset: requested }),
    }, { replace: true, preventScrollReset: true })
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
      const body = JSON.stringify({ ...plans(snapshot), previous: plans(saved.search) })
      const result = await apiFetch(api + 'config/jobs', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body, keepalive: new Blob([body]).size < 65536,
      })
      if (result.status === 409) {
        setConflict((await readSettings()).search)
        return
      }
      if (!result.ok || !(await result.json()).success) throw new Error()
      setSaved(current => ({ ...current, search: snapshot }))
      // New plans inherit the saved default city. Keep the raw fields while
      // editing so a debounced save cannot remove a just-typed separator.
      setConfig(current => current.search === search
        ? { ...current, search: { ...snapshot, job_presets: search.job_presets } }
        : current)
      setSavedJobs(true)
    } catch {
      setJobError(true)
    } finally {
      setBusy(null)
    }
  }

  useEffect(() => {
    if (busy || jobError || conflict || !dirty.search || invalidSearch) return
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
  }, [config.search, dirty.search, invalidSearch, busy, jobError, conflict])

  function reconcile(latest: AppConfig['search']) {
    ask({
      title: '合并搜索方案？',
      detail: '保留其他页面的列表、顺序和默认方案，合入本页新增和修改的方案。双方都改过的方案会另存副本。本页的删除、排序和默认选择需重新设置。',
      action: '确认合并',
      accept: () => {
        const merged = mergePlans(plans(saved.search), config.search, latest)
        setSaved(current => ({ ...current, search: latest }))
        setConfig(current => ({ ...current, search: merged.search }))
        if (merged.copyId) setAddedId(merged.copyId)
        setConflict(null)
        setSavedJobs(true)
        immediate.current = true
      },
    })
  }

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
    setBusy('config')
    setFeedback(null)
    try {
      const changes = settingsEdits({ ...config, filter: normalizeFilter(config.filter) }, saved)
      const result = await apiFetch(api + 'config', {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ config: changes }),
      })
      if (!result.ok) throw new Error()
      const data = await result.json()
      if (!data.success || !data.config) throw new Error()
      const latest = fromServer(data.config)
      setSaved(current => ({ ...latest, search: dirty.search ? current.search : latest.search }))
      // A slow response must not replace newer changes.
      setConfig(current => ({
        ...restoreEdits(latest, settingsEdits(current, config)),
        search: dirty.search || current.search !== config.search ? current.search : latest.search,
      }))
      setRestored(null)
      setFeedback('saved')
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
      const result = await apiFetch(api + 'resume/upload', { method: 'POST', body: form })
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
    {invalidSearch ? <span className="cfg-error">请检查搜索方案，修改尚未保存。</span>
      : conflict ? <>
          <span className="cfg-error">其他页面已更新搜索方案。本页修改已保留，尚未保存。</span>
          <button className="btn btn-secondary btn-sm" disabled={!!busy} onClick={() => reconcile(conflict)}>合并方案</button>
        </>
      : jobError ? <>
          <span className="cfg-error">暂时无法保存，修改已保留。</span>
          <button className="btn btn-secondary btn-sm" disabled={!!busy} onClick={() => saveJobs(config.search)}>重试保存</button>
        </>
      : dirty.search || busy === 'jobs' ? <span className="cfg-hint">正在保存搜索方案…</span>
      : savedJobs && !draft ? (config.search.job_presets.length
        ? dirtySettings ? <span className="cfg-success">搜索方案已保存</span>
          : <Link to={dashboard} className="btn btn-primary"><CheckCircle2 size={16} />方案已保存，返回工作台<ArrowRight size={16} /></Link>
        : <span className="cfg-success">搜索方案已删除</span>)
      : returnId && !draft && !dirtySettings && <Link to={dashboard} className="btn btn-secondary">返回工作台<ArrowRight size={16} /></Link>}
  </div>

  return <div className="cfg">
    {dialog}
    <div className="cfg-heading">
      <h1>系统配置</h1>
      <p>{cloud ? '这里可管理当前账号的设置。启动任务请前往本地工作台。' : '方案自动保存，筛选和投递设置需点击「保存配置」。'}</p>
    </div>
    <div className="card cfg-main">
      <div role="group" aria-label="配置分类" className="cfg-tabs">
        {tabs.map(({ id, label, icon: Icon }) => <button key={id} aria-pressed={active === id}
          onClick={() => openTab(id)}>
          <Icon size={17} />{label}{(dirty[id] || (id === 'search' && dirtyJob)) && <span aria-hidden="true" className="cfg-dot" />}
        </button>)}
      </div>
      {active === 'search' && <Jobs search={config.search} change={changeSearch} draft={draft} requested={requested}
        focus={add} status={status} changeDraft={next => {
          setDraft(next)
          if (!next && add) openTab('search')
        }} />}
      {active === 'filter' && <Filters value={config.filter}
        change={filter => { setFeedback(null); setConfig(current => ({ ...current, filter })) }} />}
      {active === 'apply' && <Delivery value={config.apply} saved={saved.apply} bossReview={!singleChannel && config.search.boss_review_first !== false}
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
        {(feedback === 'saved' || returnId || uploaded) && !hasDraft && !busy
          ? <Link to={dashboard} className="btn btn-primary">返回工作台<ArrowRight size={16} /></Link>
          : <button className="btn btn-primary" disabled={!!busy || (!dirtySettings && !invalid)} onClick={save}>
              {busy === 'config' ? <Loader2 size={17} className="animate-spin" /> : <Save size={17} />}
              {busy === 'config' ? '正在保存' : '保存配置'}
            </button>}
      </footer>}
    </div>
  </div>
}
