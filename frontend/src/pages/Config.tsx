import { useState, useEffect, useRef } from 'react'
import {
  Save,
  RefreshCw,
  Search,
  Filter,
  Bot,
  Globe,
  Upload,
  CheckCircle2,
  AlertCircle,
  Loader2,
  Settings,
  GripVertical,
  Plus,
  X,
} from 'lucide-react'
import clsx from 'clsx'

interface AppConfig {
  search: {
    keywords: string
    city: string
    city_name: string
    default_job_preset_id?: string
    job_presets: {
      id: string
      name: string
      keywords: string
    }[]
  }
  filter: {
    keywords: {
      required: string[]
      preferred: string[]
      exclude: string[]
    }
    salary_range: {
      min: number
      max: number
    }
    experience: {
      min: number
      max: number
    }
    education: string[]
    blacklist: {
      companies: string[]
      titles: string[]
    }
  }
  apply: {
    daily_limit: number
    dry_run: boolean
    require_confirmation: boolean
    min_score: number
    delay_between: {
      min: number
      max: number
    }
    greeting: string
    resume_file?: string
    auto_greet: boolean
    ai: {
      enabled: boolean
      model: string
      max_message_length: number
      temperature: number
    }
  }
}

export default function Config() {
  const [config, setConfig] = useState<AppConfig | null>(null)
  const [activeTab, setActiveTab] = useState<'search' | 'filter' | 'apply'>('search')
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  const [messageTone, setMessageTone] = useState<'success' | 'error'>('success')
  const [uploadingResume, setUploadingResume] = useState(false)
  const [jobDraftName, setJobDraftName] = useState('')
  const [jobDraftKeywords, setJobDraftKeywords] = useState('')
  const [draggingPresetId, setDraggingPresetId] = useState<string | null>(null)
  const resumeInputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    fetchConfig()
  }, [])

  const parseJsonSafe = (text: string) => {
    if (!text || !text.trim()) return null
    try {
      return JSON.parse(text) as Record<string, unknown>
    } catch {
      return null
    }
  }

  const parseNumberInput = (raw: string): number => {
    if (raw.trim() === '') return Number.NaN
    const n = Number(raw)
    return Number.isFinite(n) ? n : Number.NaN
  }

  const numberFieldValue = (value: number): number | '' => {
    return Number.isFinite(value) ? value : ''
  }

  const normalizeInt = (value: number, fallback: number, min?: number, max?: number): number => {
    let n = Number.isFinite(value) ? Math.trunc(value) : fallback
    if (typeof min === 'number') n = Math.max(min, n)
    if (typeof max === 'number') n = Math.min(max, n)
    return n
  }

  const parseKeywordList = (raw: string) => {
    return raw
      .split(/[\n,，;；]+/)
      .map((item) => item.trim())
      .filter((item, index, arr) => item.length > 0 && arr.indexOf(item) === index)
  }

  const createPresetId = () => `job_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`

  const normalizePresetKeywords = (raw: string) => parseKeywordList(raw).join('\n')

  const updateJobPresets = (
    updater: (presets: AppConfig['search']['job_presets']) => AppConfig['search']['job_presets']
  ) => {
    if (!config) return
    const nextPresets = updater(config.search.job_presets || [])
    const safePresets = nextPresets.filter((preset) => preset.name.trim() || preset.keywords.trim())
    const defaultPresetId =
      safePresets.find((preset) => preset.id === config.search.default_job_preset_id)?.id ||
      safePresets[0]?.id ||
      ''
    setConfig({
      ...config,
      search: {
        ...config.search,
        job_presets: safePresets,
        default_job_preset_id: defaultPresetId,
        keywords: safePresets.find((preset) => preset.id === defaultPresetId)?.keywords || '',
      },
    })
  }

  const addJobPreset = () => {
    if (!config) return
    const normalizedKeywords = normalizePresetKeywords(jobDraftKeywords)
    const normalizedName = jobDraftName.trim() || parseKeywordList(jobDraftKeywords)[0] || ''
    if (!normalizedName || !normalizedKeywords) return
    updateJobPresets((presets) => [
      ...presets,
      {
        id: createPresetId(),
        name: normalizedName,
        keywords: normalizedKeywords,
      },
    ])
    setJobDraftName('')
    setJobDraftKeywords('')
  }

  const updateJobPreset = (presetId: string, patch: Partial<AppConfig['search']['job_presets'][number]>) => {
    updateJobPresets((presets) =>
      presets.map((preset) =>
        preset.id === presetId
          ? {
              ...preset,
              ...patch,
            }
          : preset
      )
    )
  }

  const removeJobPreset = (presetId: string) => {
    updateJobPresets((presets) => presets.filter((preset) => preset.id !== presetId))
  }

  const moveJobPreset = (fromPresetId: string, toPresetId: string) => {
    if (!config || fromPresetId === toPresetId) return
    const presets = [...config.search.job_presets]
    const fromIndex = presets.findIndex((preset) => preset.id === fromPresetId)
    const toIndex = presets.findIndex((preset) => preset.id === toPresetId)
    if (fromIndex < 0 || toIndex < 0) return
    const [moved] = presets.splice(fromIndex, 1)
    presets.splice(toIndex, 0, moved)
    updateJobPresets(() => presets)
  }

  const showMessage = (text: string, tone: 'success' | 'error') => {
    setMessage(text)
    setMessageTone(tone)
    window.setTimeout(() => setMessage(''), 3500)
  }

  const fetchConfig = async () => {
    try {
      const res = await fetch('/api/config')
      const raw = await res.text()
      const data = parseJsonSafe(raw)
      if (!res.ok || !data) {
        throw new Error((data?.detail as string) || `加载配置失败 (${res.status})`)
      }
      const cfg = data as unknown as AppConfig
      cfg.apply.resume_file = String((cfg.apply as { resume_file?: string }).resume_file || '')
      cfg.search.job_presets = Array.isArray(cfg.search.job_presets) ? cfg.search.job_presets : []
      cfg.search.default_job_preset_id = String(cfg.search.default_job_preset_id || '')
      setConfig(cfg)
    } catch (error) {
      console.error('Failed to fetch config:', error)
      showMessage(`加载配置失败: ${(error as Error).message}`, 'error')
    }
  }

  const saveConfigToServer = async () => {
    if (!config) return
    setSaving(true)
    try {
      const normalizedJobPresets = (config.search.job_presets || [])
        .map((preset) => ({
          id: String(preset.id || createPresetId()),
          name: String(preset.name || '').trim(),
          keywords: normalizePresetKeywords(String(preset.keywords || '')),
        }))
        .filter((preset) => preset.name && preset.keywords)
      const normalizedDefaultPresetId =
        normalizedJobPresets.find((preset) => preset.id === config.search.default_job_preset_id)?.id ||
        normalizedJobPresets[0]?.id ||
        ''
      const normalizedConfig: AppConfig = {
        ...config,
        search: {
          ...config.search,
          job_presets: normalizedJobPresets,
          default_job_preset_id: normalizedDefaultPresetId,
          keywords: normalizedJobPresets.find((preset) => preset.id === normalizedDefaultPresetId)?.keywords || '',
        },
        filter: {
          ...config.filter,
          salary_range: {
            min: normalizeInt(config.filter.salary_range.min, 0, 0),
            max: normalizeInt(config.filter.salary_range.max, 0, 0),
          },
          experience: {
            min: normalizeInt(config.filter.experience.min, 0, 0),
            max: normalizeInt(config.filter.experience.max, 0, 0),
          },
        },
        apply: {
          ...config.apply,
          daily_limit: normalizeInt(config.apply.daily_limit, 0, 0),
          min_score: normalizeInt(config.apply.min_score, 55, 0, 100),
          delay_between: {
            min: normalizeInt(config.apply.delay_between.min, 30, 0),
            max: normalizeInt(config.apply.delay_between.max, 60, 0),
          },
          ai: {
            ...config.apply.ai,
            max_message_length: normalizeInt(config.apply.ai.max_message_length, 180, 1),
          },
        },
      }
      if (normalizedConfig.apply.delay_between.max < normalizedConfig.apply.delay_between.min) {
        normalizedConfig.apply.delay_between.max = normalizedConfig.apply.delay_between.min
      }

      const res = await fetch('/api/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ config: normalizedConfig }),
      })
      const raw = await res.text()
      const data = parseJsonSafe(raw)
      if (!res.ok || !data || data.success !== true) {
        throw new Error((data?.detail as string) || (data?.message as string) || `保存失败 (${res.status})`)
      }
      setConfig(normalizedConfig)
      showMessage(String(data.message || '配置已保存'), 'success')
      await fetchConfig()
    } catch (error) {
      console.error('Failed to save config:', error)
      showMessage(`保存失败: ${(error as Error).message}`, 'error')
    } finally {
      setSaving(false)
    }
  }

  const uploadResume = async (file: File) => {
    if (!config || !file) return
    setUploadingResume(true)
    try {
      const formData = new FormData()
      formData.append('file', file)
      const res = await fetch('/api/resume/upload', {
        method: 'POST',
        body: formData,
      })
      const raw = await res.text()
      const data = parseJsonSafe(raw)
      if (!res.ok || data?.success !== true) {
        const detail = (data?.detail as string) || (data?.message as string) || `上传失败 (${res.status})`
        throw new Error(detail)
      }
      await fetchConfig()
      showMessage(`简历上传成功：${String(data?.filename || file.name)}`, 'success')
    } catch (error) {
      console.error('Failed to upload resume:', error)
      showMessage(`简历上传失败: ${(error as Error).message}`, 'error')
    } finally {
      setUploadingResume(false)
      if (resumeInputRef.current) resumeInputRef.current.value = ''
    }
  }

  const tabs = [
    { id: 'search', label: '搜索设置', icon: Search },
    { id: 'filter', label: '筛选规则', icon: Filter },
    { id: 'apply', label: '投递配置', icon: Bot },
  ]

  if (!config) {
    return (
      <div className="flex h-64 items-center justify-center">
        <Loader2 className="w-8 h-8 animate-spin text-[var(--accent-primary)]" />
      </div>
    )
  }

  const jobPresets = config.search.job_presets || []

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-[22px] font-semibold text-[var(--text-primary)]" style={{ fontFamily: 'var(--font-display)' }}>
            系统配置
          </h1>
          <p className="text-[13px] text-[var(--text-tertiary)] mt-0.5">管理搜索、筛选和投递参数</p>
        </div>
        <div className="flex items-center gap-3">
          {message && (
            <div className={clsx(
              'flex items-center gap-2 text-[13px]',
              messageTone === 'error' ? 'text-[var(--accent-danger)]' : 'text-[var(--accent-success)]'
            )}>
              {messageTone === 'error' ? (
                <AlertCircle className="w-4 h-4" />
              ) : (
                <CheckCircle2 className="w-4 h-4" />
              )}
              {message}
            </div>
          )}
          <button onClick={saveConfigToServer} disabled={saving} className="btn btn-primary">
            {saving ? <RefreshCw className="w-4 h-4 animate-spin" /> : <Save className="w-4 h-4" />}
            保存配置
          </button>
        </div>
      </div>

      <div className="flex gap-1 p-1 rounded-lg" style={{ background: 'var(--bg-base)', border: '1px solid var(--border-default)' }}>
        {tabs.map((tab) => (
          <button
            key={tab.id}
            onClick={() => setActiveTab(tab.id as typeof activeTab)}
            className={clsx(
              'flex items-center gap-2 px-4 py-2.5 rounded-md text-[14px] font-medium transition-all flex-1 justify-center',
              activeTab === tab.id
                ? 'bg-[var(--accent-primary)] text-[var(--text-inverse)]'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-secondary)]'
            )}
          >
            <tab.icon className="w-4 h-4" />
            {tab.label}
          </button>
        ))}
      </div>

      {activeTab === 'search' && (
        <div className="card">
          <div className="flex items-center gap-3 mb-5">
            <div className="w-9 h-9 rounded-lg bg-[var(--accent-primary)] flex items-center justify-center">
              <Globe className="w-5 h-5 text-[var(--text-inverse)]" />
            </div>
            <div>
              <h2 className="text-[15px] font-semibold text-[var(--text-primary)]">搜索设置</h2>
              <p className="text-[12px] text-[var(--text-tertiary)]">配置职位搜索关键词和城市</p>
            </div>
          </div>

          <div className="space-y-4">
            <div>
              <label className="label">岗位列表</label>
              <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] p-4">
                <div className="flex flex-col gap-3">
                  <div className="grid gap-3 lg:grid-cols-[0.8fr_1.2fr_auto]">
                    <div>
                      <input
                        type="text"
                        className="input"
                        value={jobDraftName}
                        placeholder="岗位名称，例如 AI产品总监"
                        onChange={(e) => setJobDraftName(e.target.value)}
                      />
                    </div>
                    <div className="relative">
                      <input
                        type="text"
                        className="input pr-24"
                        value={jobDraftKeywords}
                        placeholder="搜索词，例如 AI产品总监，或多关键词"
                        onChange={(e) => setJobDraftKeywords(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ',' || e.key === '，') {
                            e.preventDefault()
                            addJobPreset()
                          }
                        }}
                      />
                      <div className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-[11px] text-[var(--text-tertiary)]">
                        回车添加
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-primary shrink-0"
                      onClick={addJobPreset}
                      disabled={!jobDraftKeywords.trim()}
                    >
                      <Plus className="h-4 w-4" />
                      添加岗位
                    </button>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <span className="badge badge-info">{jobPresets.length} 个岗位配置</span>
                    <span className="text-[12px] text-[var(--text-tertiary)]">拖动卡片可调整显示顺序；工作台会让你单独选择其中一个岗位启动</span>
                  </div>

                  <div className="min-h-[72px] rounded-2xl border border-dashed border-[var(--border-default)] bg-[rgba(255,255,255,0.01)] p-3">
                    {jobPresets.length === 0 ? (
                      <div className="flex h-full min-h-[48px] items-center justify-center text-[12px] text-[var(--text-tertiary)]">
                        还没有添加岗位配置，先添加一个岗位名称和对应搜索词
                      </div>
                    ) : (
                      <div className="space-y-3">
                        {jobPresets.map((preset, index) => (
                          <div
                            key={preset.id}
                            draggable
                            onDragStart={() => setDraggingPresetId(preset.id)}
                            onDragOver={(e) => e.preventDefault()}
                            onDrop={(e) => {
                              e.preventDefault()
                              if (draggingPresetId) moveJobPreset(draggingPresetId, preset.id)
                              setDraggingPresetId(null)
                            }}
                            onDragEnd={() => setDraggingPresetId(null)}
                            className={clsx(
                              'rounded-2xl border p-4 transition-all',
                              draggingPresetId === preset.id
                                ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-light)] text-[var(--accent-primary)]'
                                : 'border-[var(--border-default)] bg-[var(--bg-surface)] text-[var(--text-primary)] hover:border-[var(--border-strong)]'
                            )}
                          >
                            <div className="flex items-start gap-3">
                              <div className="inline-flex h-7 min-w-[28px] items-center justify-center rounded-full bg-[rgba(255,255,255,0.06)] px-2 text-[11px] text-[var(--text-tertiary)]">
                                {index + 1}
                              </div>
                              <GripVertical className="mt-1 h-4 w-4 text-[var(--text-tertiary)]" />
                              <div className="grid flex-1 gap-3 lg:grid-cols-[0.8fr_1.2fr_auto]">
                                <input
                                  type="text"
                                  className="input"
                                  value={preset.name}
                                  placeholder="岗位名称"
                                  onChange={(e) => updateJobPreset(preset.id, { name: e.target.value })}
                                />
                                <textarea
                                  className="input min-h-[84px]"
                                  value={preset.keywords}
                                  placeholder="输入该岗位的搜索词，可按换行或逗号拆分多个关键词"
                                  onChange={(e) => updateJobPreset(preset.id, { keywords: e.target.value })}
                                />
                                <div className="flex items-start justify-end">
                                  <button
                                    type="button"
                                    className="btn btn-ghost btn-sm"
                                    onClick={() =>
                                      setConfig({
                                        ...config,
                                        search: {
                                          ...config.search,
                                          default_job_preset_id: preset.id,
                                          keywords: preset.keywords,
                                        },
                                      })
                                    }
                                  >
                                    {config.search.default_job_preset_id === preset.id ? '默认岗位' : '设为默认'}
                                  </button>
                                  <button
                                    type="button"
                                    className="rounded-full p-2 text-[var(--text-tertiary)] transition-colors hover:bg-[rgba(255,255,255,0.08)] hover:text-[var(--text-primary)]"
                                    onClick={() => removeJobPreset(preset.id)}
                                    aria-label={`删除岗位 ${preset.name}`}
                                  >
                                    <X className="h-4 w-4" />
                                  </button>
                                </div>
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

                  <div>
                    <p className="text-[12px] text-[var(--text-tertiary)]">
                      每个岗位都会单独保存。工作台启动任务时，你可以明确选择其中一个岗位去投递，而不是把所有岗位关键词混在一起搜索。
                    </p>
                    <details className="mt-2 rounded-xl border border-[var(--border-default)] bg-[rgba(255,255,255,0.01)] px-3 py-2">
                      <summary className="cursor-pointer text-[12px] text-[var(--text-secondary)]">查看兼容字段（旧版关键词）</summary>
                      <textarea
                        className="input mt-3 min-h-[88px]"
                        value={config.search.keywords}
                        onChange={(e) =>
                          setConfig({
                            ...config,
                            search: { ...config.search, keywords: e.target.value },
                          })
                        }
                      />
                    </details>
                  </div>
                </div>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="label">城市代码</label>
                <input
                  type="text"
                  className="input"
                  value={config.search.city}
                  onChange={(e) =>
                    setConfig({
                      ...config,
                      search: { ...config.search, city: e.target.value },
                    })
                  }
                />
              </div>

              <div>
                <label className="label">城市名称</label>
                <input
                  type="text"
                  className="input"
                  value={config.search.city_name}
                  onChange={(e) =>
                    setConfig({
                      ...config,
                      search: { ...config.search, city_name: e.target.value },
                    })
                  }
                />
              </div>
            </div>
          </div>
        </div>
      )}

      {activeTab === 'filter' && (
        <div className="card">
          <div className="flex items-center gap-3 mb-5">
            <div className="w-9 h-9 rounded-lg bg-[var(--accent-info)] flex items-center justify-center">
              <Filter className="w-5 h-5 text-white" />
            </div>
            <div>
              <h2 className="text-[15px] font-semibold text-[var(--text-primary)]">筛选规则</h2>
              <p className="text-[12px] text-[var(--text-tertiary)]">设置职位过滤条件和黑名单</p>
            </div>
          </div>

          <div className="space-y-4">
            <div>
              <label className="label">必须包含关键词 (逗号分隔)</label>
              <input
                type="text"
                className="input"
                value={config.filter.keywords.required.join(', ')}
                onChange={(e) =>
                  setConfig({
                    ...config,
                    filter: {
                      ...config.filter,
                      keywords: {
                        ...config.filter.keywords,
                        required: e.target.value.split(',').map((s) => s.trim()).filter(Boolean),
                      },
                    },
                  })
                }
              />
            </div>

            <div>
              <label className="label">优先关键词 (逗号分隔)</label>
              <input
                type="text"
                className="input"
                value={config.filter.keywords.preferred.join(', ')}
                onChange={(e) =>
                  setConfig({
                    ...config,
                    filter: {
                      ...config.filter,
                      keywords: {
                        ...config.filter.keywords,
                        preferred: e.target.value.split(',').map((s) => s.trim()).filter(Boolean),
                      },
                    },
                  })
                }
              />
            </div>

            <div>
              <label className="label">排除关键词 (逗号分隔)</label>
              <input
                type="text"
                className="input"
                value={config.filter.keywords.exclude.join(', ')}
                onChange={(e) =>
                  setConfig({
                    ...config,
                    filter: {
                      ...config.filter,
                      keywords: {
                        ...config.filter.keywords,
                        exclude: e.target.value.split(',').map((s) => s.trim()).filter(Boolean),
                      },
                    },
                  })
                }
              />
            </div>

            <div>
              <label className="label">学历要求 (逗号分隔)</label>
              <input
                type="text"
                className="input"
                value={config.filter.education.join(', ')}
                onChange={(e) =>
                  setConfig({
                    ...config,
                    filter: {
                      ...config.filter,
                      education: e.target.value.split(',').map((s) => s.trim()).filter(Boolean),
                    },
                  })
                }
              />
            </div>

            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="label">薪资范围 (K)</label>
                <div className="flex items-center gap-2">
                  <input
                    type="number"
                    className="input"
                    value={numberFieldValue(config.filter.salary_range.min)}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        filter: {
                          ...config.filter,
                          salary_range: { ...config.filter.salary_range, min: parseNumberInput(e.target.value) },
                        },
                      })
                    }
                  />
                  <span className="text-[var(--text-tertiary)]">-</span>
                  <input
                    type="number"
                    className="input"
                    value={numberFieldValue(config.filter.salary_range.max)}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        filter: {
                          ...config.filter,
                          salary_range: { ...config.filter.salary_range, max: parseNumberInput(e.target.value) },
                        },
                      })
                    }
                  />
                </div>
              </div>

              <div>
                <label className="label">经验要求 (年)</label>
                <div className="flex items-center gap-2">
                  <input
                    type="number"
                    className="input"
                    value={numberFieldValue(config.filter.experience.min)}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        filter: {
                          ...config.filter,
                          experience: { ...config.filter.experience, min: parseNumberInput(e.target.value) },
                        },
                      })
                    }
                  />
                  <span className="text-[var(--text-tertiary)]">-</span>
                  <input
                    type="number"
                    className="input"
                    value={numberFieldValue(config.filter.experience.max)}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        filter: {
                          ...config.filter,
                          experience: { ...config.filter.experience, max: parseNumberInput(e.target.value) },
                        },
                      })
                    }
                  />
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {activeTab === 'apply' && (
        <div className="card">
          <div className="flex items-center gap-3 mb-5">
            <div className="w-9 h-9 rounded-lg bg-[var(--accent-success)] flex items-center justify-center">
              <Bot className="w-5 h-5 text-white" />
            </div>
            <div>
              <h2 className="text-[15px] font-semibold text-[var(--text-primary)]">投递配置</h2>
              <p className="text-[12px] text-[var(--text-tertiary)]">设置投递限制、问候语和AI参数</p>
            </div>
          </div>

          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="label">每日投递上限（0=不限）</label>
                <input
                  type="number"
                  className="input"
                  value={numberFieldValue(config.apply.daily_limit)}
                  onChange={(e) =>
                    setConfig({
                      ...config,
                      apply: {
                        ...config.apply,
                        daily_limit: parseNumberInput(e.target.value),
                      },
                    })
                  }
                />
              </div>

              <div>
                <label className="label">最低匹配分数</label>
                <input
                  type="number"
                  className="input"
                  value={numberFieldValue(config.apply.min_score)}
                  onChange={(e) =>
                    setConfig({
                      ...config,
                      apply: { ...config.apply, min_score: parseNumberInput(e.target.value) },
                    })
                  }
                />
              </div>

              <div>
                <label className="label">投递间隔 (秒)</label>
                <div className="flex items-center gap-2">
                  <input
                    type="number"
                    className="input"
                    value={numberFieldValue(config.apply.delay_between.min)}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        apply: {
                          ...config.apply,
                          delay_between: { ...config.apply.delay_between, min: parseNumberInput(e.target.value) },
                        },
                      })
                    }
                  />
                  <span className="text-[var(--text-tertiary)]">-</span>
                  <input
                    type="number"
                    className="input"
                    value={numberFieldValue(config.apply.delay_between.max)}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        apply: {
                          ...config.apply,
                          delay_between: { ...config.apply.delay_between, max: parseNumberInput(e.target.value) },
                        },
                      })
                    }
                  />
                </div>
              </div>

              <div>
                <label className="label">简历文件</label>
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    className="input flex-1"
                    value={config.apply.resume_file || ''}
                    readOnly
                    placeholder="未上传简历"
                  />
                  <input
                    ref={resumeInputRef}
                    type="file"
                    accept=".pdf,.doc,.docx"
                    className="hidden"
                    onChange={(e) => {
                      const file = e.target.files?.[0]
                      if (file) uploadResume(file)
                    }}
                  />
                  <button
                    onClick={() => resumeInputRef.current?.click()}
                    disabled={uploadingResume}
                    className="btn btn-secondary"
                  >
                    {uploadingResume ? (
                      <RefreshCw className="w-4 h-4 animate-spin" />
                    ) : (
                      <Upload className="w-4 h-4" />
                    )}
                    上传
                  </button>
                </div>
              </div>
            </div>

            <div>
              <label className="label">招呼语</label>
              <textarea
                className="input min-h-[80px]"
                value={config.apply.greeting}
                onChange={(e) =>
                  setConfig({
                    ...config,
                    apply: { ...config.apply, greeting: e.target.value },
                  })
                }
              />
            </div>

            <div className="flex items-center gap-3">
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={config.apply.require_confirmation}
                  onChange={(e) =>
                    setConfig({
                      ...config,
                      apply: { ...config.apply, require_confirmation: e.target.checked },
                    })
                  }
                />
                <span className="text-[14px] text-[var(--text-primary)]">投递前需确认</span>
              </label>
            </div>

            <div className="flex items-center gap-3">
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={config.apply.auto_greet}
                  onChange={(e) =>
                    setConfig({
                      ...config,
                      apply: { ...config.apply, auto_greet: e.target.checked },
                    })
                  }
                />
                <span className="text-[14px] text-[var(--text-primary)]">自动发送招呼</span>
              </label>
            </div>

            <div className="pt-4" style={{ borderTop: '1px solid var(--border-default)' }}>
              <div className="flex items-center gap-3 mb-4">
                <Settings className="w-4 h-4 text-[var(--text-tertiary)]" />
                <span className="text-[14px] font-medium text-[var(--text-primary)]">AI 配置</span>
              </div>

              <div className="space-y-4">
                <div className="flex items-center gap-3">
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={config.apply.ai.enabled}
                      onChange={(e) =>
                        setConfig({
                          ...config,
                          apply: { ...config.apply, ai: { ...config.apply.ai, enabled: e.target.checked } },
                        })
                      }
                    />
                    <span className="text-[14px] text-[var(--text-primary)]">启用AI优化</span>
                  </label>
                </div>

                {config.apply.ai.enabled && (
                  <div className="grid grid-cols-3 gap-4">
                    <div>
                      <label className="label">模型</label>
                      <input
                        type="text"
                        className="input"
                        value={config.apply.ai.model}
                        onChange={(e) =>
                          setConfig({
                            ...config,
                            apply: { ...config.apply, ai: { ...config.apply.ai, model: e.target.value } },
                          })
                        }
                      />
                    </div>
                    <div>
                      <label className="label">最大消息长度</label>
                      <input
                        type="number"
                        className="input"
                        value={numberFieldValue(config.apply.ai.max_message_length)}
                        onChange={(e) =>
                          setConfig({
                            ...config,
                            apply: {
                              ...config.apply,
                              ai: { ...config.apply.ai, max_message_length: parseNumberInput(e.target.value) },
                            },
                          })
                        }
                      />
                    </div>
                    <div>
                      <label className="label">温度参数</label>
                      <input
                        type="number"
                        className="input"
                        value={numberFieldValue(config.apply.ai.temperature)}
                        onChange={(e) =>
                          setConfig({
                            ...config,
                            apply: {
                              ...config.apply,
                              ai: { ...config.apply.ai, temperature: parseNumberInput(e.target.value) },
                            },
                          })
                        }
                      />
                    </div>
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
