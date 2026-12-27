export interface TaskProgress {
  stage: 'search' | 'delivery'
  mode: 'review' | 'direct' | 'approved'
  dry_run: boolean
  keyword: string
  city?: string
  preset_id?: string
  page: number
  max_pages: number
  completed_pages: number
  total_pages: number
  saved_count: number
  remaining: number
  resume_key?: string
}

export interface Stats {
  total_applied: number
  today_applied: number
  success_count: number
  failed_count: number
  unconfirmed_count: number
  task_running: boolean
  task_paused: boolean
  task_key?: string
  task_phase: string
  task_message: string
  delivery_check_id?: number | null
  task_progress?: TaskProgress | null
  last_delivery_counts?: Record<'success' | 'dry_run' | 'unconfirmed' | 'failed' | 'skipped', number> | null
  manual_search_url?: string | null
  waiting_for_login: boolean
  boss_check_phase?: 'login_required' | 'verification' | 'blank' | null
  boss_session_open?: boolean
  boss_login_page_lost?: boolean
  boss_entry_returned?: boolean
  current_platform: 'boss' | 'liepin'
  pending_review_count: number
  latest_pending_review_count?: number | null
  current_session_success_count: number
  resumable_approved_count: number
  interrupted_task_resumable: boolean
}

export interface ApplyRecord {
  id: number
  manual_only?: boolean
  job_title: string
  company: string
  salary: string | null
  location: string | null
  score: number | null
  status: string
  message: string | null
  job_url: string | null
  applied_at: string
  failure_hint?: string
  match?: {
    ceiling: number
    threshold: number
    has_resume: boolean
    has_jd: boolean
    parts: {label:string; reason:string; points:number; limit:number}[]
    gaps: string[]
  }
}

export interface LogEntry {
  time: string
  source: string
  message: string
  level: 'info' | 'success' | 'warning' | 'error'
}

export interface TaskConfig {
  keywords: string
  job_preset_id?: string
  city: string
  daily_limit: number
  dry_run: boolean
  min_score: number
  salary_min: number
  salary_max: number
  platform: 'boss' | 'liepin'
  run_approved_only: boolean
  max_pages: number
}

export interface JobPreset {
  liepin_links?: string[]
  id: string
  name: string
  keywords: string
  city_name: string
}

export interface PaginatedResponse<T> {
  records: T[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

export type ReviewRecord = ApplyRecord
