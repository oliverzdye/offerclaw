import { apiFetch, workspaceProtocols } from '../apiFetch'
import { useEffect, useState } from 'react'
import { useStats } from '../contexts/StatsContext'
import type { LogEntry } from '../types'

// Keep a single live feed only while the dashboard is mounted. On reconnect
// restore the server's snapshot, including events missed while offline.
export function useWebSocket() {
  const { receive, refreshStats } = useStats()
  const [logs, setLogs] = useState<LogEntry[]>([])
  const [connected, setConnected] = useState(false)
  useEffect(() => {
    let socket: WebSocket
    let retry: number
    let backoff = 1500
    const controller = new AbortController()
    let revision = 0
    let starting = false
    async function restore() {
      const snapshot = ++revision
      try {
        const response = await apiFetch(import.meta.env.BASE_URL + 'api/task/status', {signal: controller.signal})
        if (!response.ok) return
        const data = await response.json()
        if (snapshot === revision && Array.isArray(data.logs)) setLogs(data.logs)
      } catch { /* Try again when reconnected. */ }
    }
    function connect() {
      const url = new URL(import.meta.env.BASE_URL + 'ws/logs', location.href)
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
      socket = new WebSocket(url, workspaceProtocols())
      socket.onopen = () => {
        backoff = 1500
        setConnected(true)
        void restore()
        void refreshStats()
      }
      socket.onclose = event => {
        setConnected(false)
        if (event.code === 4401) return window.location.reload()
        void restore()
        retry = window.setTimeout(connect, backoff)
        backoff = Math.min(30000, backoff * 2)
      }
      socket.onmessage = event => {
        if (event.data === 'pong') return
        try {
          const {type, data} = JSON.parse(event.data)
          if (type === 'log' && data) {
            revision++
            setLogs(prev => [...prev.slice(-99), data])
          }
          if (type === 'stats_update' && data) {
            // queue_task clears the server log on each start. Drop the old
            // task's stop message here too, including any in-flight restore.
            const nextStarting = data.task_running && data.task_phase === 'starting'
            if (nextStarting && !starting) {
              revision++
              setLogs([])
            }
            starting = nextStarting
            receive(data)
          }
          if (type === 'login_required' || type === 'login_resolved') void refreshStats()
        } catch { /* Ignore incomplete messages. */ }
      }
    }
    const start = window.setTimeout(connect, 0)
    const heartbeat = window.setInterval(() => {
      if (socket?.readyState === WebSocket.OPEN) socket.send('ping')
    }, 25000)
    return () => {
      controller.abort()
      clearTimeout(start)
      clearTimeout(retry)
      clearInterval(heartbeat)
      if (socket) {
        socket.onclose = socket.onopen = socket.onmessage = null
        socket.close()
      }
    }
  }, [receive, refreshStats])
  return { logs, connected }
}
