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

export function normalizePreset(job: Preset): Preset {
  return {
    ...job,
    name: job.name.trim(),
    city_name: job.city_name.trim(),
    keywords: parseList(job.keywords).join('\n'),
  }
}

export function validPreset(job: Preset) {
  return Boolean(job.name.trim() && job.city_name.trim() && parseList(job.keywords).length)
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

export function rangeError(pair: Limits, allowNoMaximum = false) {
  if ([pair.min, pair.max].some(value => !isWhole(value))) return '请填写非负整数'
  if ((!allowNoMaximum || pair.max > 0) && pair.min > pair.max) return '下限不能高于上限'
  return ''
}

export const isWhole = (n: number) => Number.isSafeInteger(n) && n >= 0

export function invalidTab({ search, filter, apply }: AppConfig): Tab | null {
  if (!search.job_presets.every(validPreset)) return 'search'
  if (rangeError(filter.salary_range, true) || rangeError(filter.experience)) return 'filter'
  if (!isWhole(apply.daily_limit) || !isWhole(apply.min_score) || apply.min_score > 100 ||
      rangeError(apply.delay_between) || !isWhole(apply.ai.max_message_length) || apply.ai.max_message_length < 1) {
    return 'apply'
  }
  return null
}
