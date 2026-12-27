import { apiFetch } from '../../apiFetch'
export type { JobPreset as Preset } from '../../types'
import type { JobPreset as Preset } from '../../types'

export type Limits = { min: number; max: number }
export type Tab = 'search' | 'filter' | 'apply'

export interface AppConfig {
  search: {
    keywords: string
    city: string
    city_name: string
    default_job_preset_id: string
    job_presets: Preset[]
    boss_review_first?: boolean
    platform?: string
    max_pages?: number
  }
  filter: {
    keywords: { required: string[]; preferred: string[]; exclude: string[] }
    salary_range: Limits
    experience: Limits
    education: string[]
    blacklist: { companies: string[]; titles: string[] }
  }
  apply: {
    daily_limit: number
    dry_run: boolean
    require_confirmation: boolean
    min_score: number
    delay_between: Limits
    greeting: string
    boss_saved_greeting?: string
    resume_file: string
    auto_greet: boolean
    ai: { enabled: boolean; max_message_length: number }
  }
}

export const api = import.meta.env.BASE_URL + 'api/'
export const cloud = import.meta.env.VITE_CLOUD_APPLY_UNAVAILABLE === 'true'
export const singleChannel = import.meta.env.VITE_LIEPIN_ONLY === 'true'

export function parseList(raw: string) {
  return [...new Set(raw.split(/[\n,，、;；]+/).map(word => word.trim()).filter(Boolean))]
}

export function emptyPreset(city?: string): Preset {
  return { id: '', name: '', keywords: '', city_name: city || '北京' }
}

export const newPresetId = () => `job_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`

export function normalizePreset(job: Preset): Preset {
  return {
    id: job.id,
    name: job.name.trim(),
    city_name: job.city_name.trim(),
    keywords: parseList(job.keywords).join('\n'),
  }
}

export function cityError(city: string) {
  if (!city.trim()) return '请填写城市'
  if (/[,，、;；/|｜]/.test(city)) return '每个方案只能填写一个城市。其他城市请另建方案。'
  return ''
}

export function validPreset(job: Preset) {
  return Boolean(job.name.trim() && !cityError(job.city_name) && parseList(job.keywords).length)
}

export function normalizeSearch(search: AppConfig['search']) {
  const job_presets = search.job_presets.map(normalizePreset)
  const current = job_presets.find(job => job.id === search.default_job_preset_id) ?? job_presets[0]
  const city = current?.city_name || search.city_name || '北京'
  return {
    ...search, job_presets, default_job_preset_id: current?.id || '',
    keywords: current?.keywords || '', city_name: city, city,
  }
}

// Only compare fields accepted by /config/jobs. Links and launch settings can
// change independently without changing any plan.
export function plans(search: AppConfig['search']) {
  const { job_presets, default_job_preset_id } = normalizeSearch(search)
  return { job_presets, default_job_preset_id }
}

export function mergePlans(previous: ReturnType<typeof plans>, edited: AppConfig['search'], latest: AppConfig['search']) {
  const original = new Map(previous.job_presets.map(job => [job.id, job]))
  const merged = new Map(latest.job_presets.map(job => [job.id, job]))
  let copyId = ''
  for (const job of plans(edited).job_presets) {
    const before = original.get(job.id)
    const remote = merged.get(job.id)
    if (!differs(job, before) || !differs(job, remote)) continue
    if (!differs(before, remote)) {
      merged.set(job.id, job)
    } else {
      // The other editor changed or deleted this plan. Keep their version
      // intact and make our copy identifiable in the workbench selector.
      copyId = newPresetId()
      merged.set(copyId, { ...job, id: copyId, name: job.name + '（副本）' })
    }
  }
  return { search: normalizeSearch({ ...latest, job_presets: [...merged.values()] }), copyId }
}

export function normalizeFilter(filter: AppConfig['filter']) {
  const { keywords, blacklist } = filter
  const words = (list: string[]) => parseList(list.join('，'))
  return {
    ...filter,
    keywords: {
      required: words(keywords.required),
      preferred: words(keywords.preferred),
      exclude: words(keywords.exclude),
    },
    blacklist: { companies: words(blacklist.companies), titles: words(blacklist.titles) },
    education: words(filter.education),
  }
}

export function fromServer(config: AppConfig): AppConfig {
  const { apply, filter, search } = config
  return {
    search: normalizeSearch(search),
    filter: normalizeFilter({ ...filter, blacklist: filter.blacklist ?? { companies: [], titles: [] } }),
    apply: {
      ...apply,
      // Only user-facing choices belong in this editor or its requests.
      ai: { enabled: Boolean(apply.ai.enabled), max_message_length: apply.ai.max_message_length ?? 180 },
    },
  }
}

export async function readSettings(signal?: AbortSignal) {
  const response = await apiFetch(api + 'config', { signal, cache: 'no-store' })
  if (!response.ok) throw new Error()
  return fromServer(await response.json())
}

export function rangeError(pair: Limits, allowNoMaximum = false) {
  if ([pair.min, pair.max].some(value => !isWhole(value))) return '请填写非负整数'
  if ((!allowNoMaximum || pair.max > 0) && pair.min > pair.max) return '下限不能高于上限'
  return ''
}

export const isWhole = (n: number) => Number.isSafeInteger(n) && n >= 0

export function invalidSettings({ filter, apply }: AppConfig): 'filter' | 'apply' | null {
  if (rangeError(filter.salary_range, true) || rangeError(filter.experience, true)) return 'filter'
  if (!isWhole(apply.daily_limit) || !isWhole(apply.min_score) || apply.min_score > 100 ||
      rangeError(apply.delay_between) || !isWhole(apply.ai.max_message_length) || apply.ai.max_message_length < 1) {
    return 'apply'
  }
  return null
}

export const differs = (a: unknown, b: unknown) => JSON.stringify(a) !== JSON.stringify(b)

type Fields = Record<string, unknown>
const group = (value: unknown): value is Fields =>
  !!value && typeof value === 'object' && !Array.isArray(value)

// Diff individual fields, including range bounds and keyword lists. Lists
// replace one another as units. Search and resume uploads save independently.
function changedFields(current: Fields, saved: Fields): Fields {
  const changes: Fields = {}
  for (const [key, value] of Object.entries(current)) {
    const previous = saved[key]
    if (group(value) && group(previous)) {
      const nested = changedFields(value, previous)
      if (Object.keys(nested).length) changes[key] = nested
    } else if (differs(value, previous)) changes[key] = value
  }
  return changes
}

export function settingsEdits(current: AppConfig, saved: AppConfig) {
  const { resume_file: _resume, boss_saved_greeting: _preview, ...apply } = current.apply
  return changedFields({ filter: current.filter, apply }, { filter: saved.filter, apply: saved.apply })
}

export function restoreEdits<T extends object>(base: T, changes?: Fields): T {
  const merged = { ...base }
  for (const key of Object.keys(base) as (keyof T & string)[]) {
    if (!changes || !Object.hasOwnProperty.call(changes, key)) continue
    const value = changes[key]
    const original = base[key]
    merged[key] = (group(original) && group(value) ? restoreEdits(original, value) : value) as T[typeof key]
  }
  return merged
}
