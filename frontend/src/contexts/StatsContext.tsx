import { createContext, useContext, useCallback, useRef, useState, useEffect, ReactNode } from 'react'
import { Stats } from '../types'

interface StatsContextType {
  stats: Stats
  available: boolean | null
  receive: (next: Stats) => void
  refreshStats: () => Promise<void>
}

const defaultStats: Stats = {
  total_applied: 0,
  today_applied: 0,
  success_count: 0,
  failed_count: 0,
  unconfirmed_count: 0,
  task_running: false,
  task_paused: false,
  task_phase: 'idle',
  task_message: '准备就绪',
  waiting_for_login: false,
  current_platform: 'liepin',
  pending_review_count: 0,
  current_session_success_count: 0,
  resumable_approved_count: 0,
  interrupted_task_resumable: false,
}

const StatsContext = createContext<StatsContextType | undefined>(undefined)

export function StatsProvider({ children }: { children: ReactNode }) {
  const [stats, setStats] = useState<Stats>(defaultStats)

  const [available, setAvailable] = useState<boolean | null>(null)
  const revision = useRef(0)
  const receive = useCallback((next: Stats) => {
    revision.current++
    setAvailable(true)
    setStats(next)
  }, [])

  const refreshStats = useCallback(async () => {
    const request = ++revision.current
    try {
      const res = await fetch(import.meta.env.BASE_URL + 'api/stats', { cache: 'no-store' })
      if (res.status === 401) return window.location.reload()
      if (!res.ok) throw new Error()
      const next = await res.json()
      if (request === revision.current) receive(next)
    } catch {
      if (request === revision.current) setAvailable(false)
    }
  }, [receive])

  useEffect(() => {
    function poll() { if (!document.hidden) void refreshStats() }
    void refreshStats()
    const timer = setInterval(poll, 5000)
    document.addEventListener('visibilitychange', poll)
    return () => {
      revision.current++
      clearInterval(timer)
      document.removeEventListener('visibilitychange', poll)
    }
  }, [refreshStats])

  return (
    <StatsContext.Provider value={{ stats, available, receive, refreshStats }}>
      {children}
    </StatsContext.Provider>
  )
}

export function useStats() {
  const context = useContext(StatsContext)
  if (context === undefined) {
    throw new Error('useStats must be used within a StatsProvider')
  }
  return context
}
