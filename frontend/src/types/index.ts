export interface Stats {
  total_applied: number
  today_applied: number
  success_count: number
  failed_count: number
  unconfirmed_count: number
  task_running: boolean
  task_paused: boolean
  task_phase: string
  task_message: string
  manual_search_url?: string | null
  waiting_for_login: boolean
  current_platform: 'boss' | 'liepin'
  pending_review_count: number
  current_session_success_count: number
  resumable_approved_count: number
  interrupted_task_resumable: boolean
}

export interface ApplyRecord {
  id: number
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

export interface DailyChartItem {
  date: string
  count: number
}

export interface CompanyChartItem {
  company: string
  count: number
}

export interface PaginatedResponse<T> {
  records: T[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

export interface BrowserAction {
  action: string
  by?: string
  selector?: string
  url?: string
  text?: string
  timeout?: number
  state?: string
  distance?: number
  clear?: boolean
  submit?: boolean
  filename?: string
  output_dir?: string
  multiple?: boolean
}

export interface BrowserActionResult {
  ok: boolean
  action?: string
  error?: string
  elapsed_ms?: number
  [key: string]: unknown
}

export interface BrowserActionsResponse {
  success: boolean
  started_at: string
  finished_at: string
  summary: {
    total_actions: number
    ok: number
    failed: number
  }
  page: {
    url: string
    title: string
  }
  results: BrowserActionResult[]
}

export type ReviewRecord = ApplyRecord
