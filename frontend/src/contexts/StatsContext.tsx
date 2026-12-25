import { createContext, useContext, useState, useEffect, ReactNode } from 'react'
import { Stats } from '../types'

interface StatsContextType {
  stats: Stats
  setStats: React.Dispatch<React.SetStateAction<Stats>>
  refreshStats: () => Promise<void>
}

const defaultStats: Stats = {
  total_applied: 0,
  today_applied: 0,
  success_count: 0,
  failed_count: 0,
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

  const refreshStats = async () => {
    try {
      const res = await fetch(import.meta.env.BASE_URL + 'api/stats')
      if (res.status === 401) return window.location.reload()
      if (!res.ok) return
      const data = await res.json()
      setStats(data)
    } catch (error) {
      console.error('Failed to fetch stats:', error)
    }
  }

  useEffect(() => {
    refreshStats()
    const interval = setInterval(refreshStats, 5000)
    return () => clearInterval(interval)
  }, [])

  return (
    <StatsContext.Provider value={{ stats, setStats, refreshStats }}>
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
