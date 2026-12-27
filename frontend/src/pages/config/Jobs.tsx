import { useState, type FormEvent, type ReactNode } from 'react'
import { ArrowDown, ArrowUp, Check, GripVertical, MapPin, Plus, Star, Trash2 } from 'lucide-react'
import { useConfirm } from '../../components/Confirm'
import { cityError, cloud, emptyPreset, newPresetId, normalizePreset, parseList, type AppConfig, type Preset } from './model'

function NewJob({ draft, change, cancel, submit, focus }: {
  draft: Preset; change: (job: Preset) => void; cancel: () => void; submit: (job: Preset) => void; focus: boolean
}) {
  const words = parseList(draft.keywords)
  const name = draft.name.trim() || words[0] || ''
  const normalized = normalizePreset({ ...draft, name, keywords: draft.keywords.trim() || name })
  const error = !name ? '请填写职位名称或搜索关键词' : cityError(normalized.city_name)
    || (!normalized.keywords ? '请补全搜索关键词或留空' : '')
  const field = !name ? 'title' : cityError(normalized.city_name) ? 'city' : 'keywords'
  const [attempted, setAttempted] = useState(false)
  function validation(key: string) {
    const invalid = attempted && !!error && key === field
    return { name: key, 'aria-invalid': invalid, 'aria-describedby': invalid ? 'cfg-add-error' : undefined }
  }
  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (error) {
      setAttempted(true)
      const input = event.currentTarget.elements.namedItem(field)
      if (input instanceof HTMLElement) input.focus()
      return
    }
    submit({ ...normalized, id: newPresetId() })
  }

  return <form className="cfg-add" onSubmit={add} noValidate>
    <div className="cfg-pair">
      <label>
        <span className="label">职位名称</span>
        <input autoFocus={focus} className="input" aria-label="职位名称" value={draft.name} placeholder="如 前端开发"
          {...validation('title')} onChange={event => change({ ...draft, name: event.target.value })} />
      </label>
      <label>
        <span className="label">城市</span>
        <span className="relative block">
          <MapPin size={16} className="cfg-pin" />
          <input className="input !pl-9" aria-label="城市" value={draft.city_name} placeholder="如 北京"
            {...validation('city')} onChange={event => change({ ...draft, city_name: event.target.value })} />
        </span>
      </label>
    </div>
    <div>
      <label className="label" htmlFor="cfg-keywords">搜索关键词 <span className="cfg-hint font-normal">（可选）</span></label>
      <textarea className="input" id="cfg-keywords" aria-label="搜索关键词" value={draft.keywords} rows={3}
        placeholder="如 前端工程师，Web 开发" {...validation('keywords')}
        onChange={event => change({ ...draft, keywords: event.target.value })} />
      <p className="cfg-hint mt-1.5">留空时用职位名称搜索。多个词用顿号、逗号或换行分隔。</p>
      {attempted && error && <p id="cfg-add-error" className="cfg-error" role="alert">{error}</p>}
    </div>
    <div className="flex flex-wrap justify-end gap-2">
      <button type="button" className="btn btn-secondary" onClick={cancel}>取消</button>
      <button type="submit" className="btn btn-primary"><Check size={17} />确认添加</button>
    </div>
  </form>
}

type Props = {
  search: AppConfig['search']
  change: (value: AppConfig['search'], immediate?: boolean) => void
  draft: Preset | null
  changeDraft: (job: Preset | null) => void
  status: ReactNode
  focus: boolean
  requested: string | null
}

export function Jobs({ search, change, draft, changeDraft, status, focus, requested }: Props) {
  const { ask, dialog } = useConfirm()
  const [dragging, setDragging] = useState('')
  const jobs = search.job_presets

  function update(job_presets: Preset[], immediate = true) {
    const current = job_presets.find(job => job.id === search.default_job_preset_id) || job_presets[0]
    change({ ...search, job_presets, default_job_preset_id: current?.id ?? '' }, immediate)
  }
  function move(from: number, to: number) {
    if (from === to || from < 0 || to < 0 || to >= jobs.length) return
    const ordered = jobs.slice()
    ordered.splice(to, 0, ordered.splice(from, 1)[0])
    update(ordered)
  }
  function remove(job: Preset) {
    ask({
      title: '删除这个搜索方案？',
      detail: `删除「${job.name || '未命名'}」后，历史记录仍会保留。`,
      action: '删除方案',
      accept: () => update(jobs.filter(item => item.id !== job.id)),
    })
  }

  return <section className="cfg-section">
    {dialog}
    <div className="cfg-job-heading">
      <div>
        <h2>{draft ? (jobs.length ? '添加搜索方案' : '创建第一个搜索方案') : <>搜索方案<span className="badge badge-primary">{jobs.length}</span></>}</h2>
        <p className="cfg-hint mt-1.5">{draft
          ? '每个方案对应一个城市。确认添加后只保存方案，不会启动任务。'
          : jobs.length ? '首次进入工作台时会选中默认方案。' : cloud ? '创建搜索方案，保存常用的职位与城市。' : '创建首个搜索方案，即可在工作台开始任务。'}</p>
      </div>
      {!draft && <button className={jobs.length ? 'btn btn-secondary' : 'btn btn-primary'} onClick={() => changeDraft(emptyPreset(search.city_name))}>
        <Plus size={17} />添加方案
      </button>}
    </div>
    {draft && <NewJob draft={draft} change={changeDraft} cancel={() => changeDraft(null)} focus={focus || !!jobs.length}
      submit={job => {
        update([...jobs, job])
        changeDraft(null)
      }} />}
    {jobs.map((job, index) => {
      const isDefault = job.id === search.default_job_preset_id
      const cityIssue = cityError(job.city_name)
      const missingKeywords = !parseList(job.keywords).length
      const error = !job.name.trim() ? '请填写职位名称' : cityIssue || (missingKeywords ? '请填写搜索关键词' : '')
      const errorId = error ? 'cfg-job-error-' + index : undefined
      const patch = (key: keyof Preset, raw: string) =>
        update(jobs.map(item => item.id === job.id ? { ...item, [key]: raw } : item), false)
      return <div key={job.id} className={`cfg-job${dragging === job.id ? ' cfg-dragging' : ''}`}
        data-requested={job.id === requested || undefined}
        onDragOver={event => { if (dragging) event.preventDefault() }}
        onDrop={event => {
          if (!dragging) return
          event.preventDefault()
          move(jobs.findIndex(item => item.id === dragging), index)
          setDragging('')
        }}>
        <div className="cfg-job-tools">
          {jobs.length > 1 && <span draggable title="拖动排序" className="cfg-grip" onDragEnd={() => setDragging('')}
            onDragStart={event => { event.dataTransfer.setData('text/plain', job.id); setDragging(job.id) }}>
            <GripVertical size={16} />
          </span>}
          <span className="cfg-hint tabular-nums">{job.id === requested ? '本轮方案' : `方案 ${index + 1}`}</span>
          <div className="ml-auto flex items-center gap-1">
            {isDefault ? <span className="badge badge-primary"><Star size={13} />默认方案</span>
              : <button className="btn btn-sm btn-ghost" onClick={() => change({ ...search, default_job_preset_id: job.id }, true)}>
                  设为默认
                </button>}
            {jobs.length > 1 && <>
              <button className="icon-button" disabled={!index} aria-label={`上移岗位 ${job.name}`} onClick={() => move(index, index - 1)}>
                <ArrowUp size={16} />
              </button>
              <button className="icon-button" disabled={index === jobs.length - 1} aria-label={`下移岗位 ${job.name}`} onClick={() => move(index, index + 1)}>
                <ArrowDown size={16} />
              </button>
            </>}
            <button className="icon-button cfg-remove" aria-label={`删除岗位 ${job.name}`} onClick={() => remove(job)}>
              <Trash2 size={16} />
            </button>
          </div>
        </div>
        <div className="cfg-job-fields">
          <label>
            <span className="label">职位名称</span>
            <input className="input" aria-label={`方案 ${index + 1} 的岗位名称`} placeholder="岗位名称" value={job.name} aria-invalid={!job.name.trim()} aria-describedby={errorId}
              onChange={event => patch('name', event.target.value)} />
          </label>
          <label>
            <span className="label">城市</span>
            <input className="input" aria-label={`方案 ${index + 1} 的城市`} placeholder="城市" value={job.city_name} aria-invalid={!!cityIssue} aria-describedby={errorId}
              onChange={event => patch('city_name', event.target.value)} />
          </label>
          <label>
            <span className="label">搜索关键词</span>
            <textarea aria-label={`方案 ${index + 1} 的关键词`} rows={Math.min(4, job.keywords.split('\n').length)} className="input" placeholder="用逗号或换行分隔"
              value={job.keywords} aria-invalid={missingKeywords} aria-describedby={errorId} onChange={event => patch('keywords', event.target.value)} />
          </label>
        </div>
        {error && <p id={errorId} className="cfg-error">{error}</p>}
      </div>
    })}
    {status}
  </section>
}
