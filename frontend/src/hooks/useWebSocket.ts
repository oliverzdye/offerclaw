import { useState, useEffect, useCallback } from 'react'
import { LogEntry, Stats } from '../types'

let globalWs: WebSocket | null = null
let globalListeners: Set<(data: { type: string; data?: unknown }) => void> = new Set()
let globalConnected = false
let globalLogs: LogEntry[] = []
let reconnectTimeout: number | null = null
let shouldReconnect = true

function connectGlobal() {
  if (globalWs && (globalWs.readyState === WebSocket.OPEN || globalWs.readyState === WebSocket.CONNECTING)) {
    return
  }

  if (reconnectTimeout !== null) {
    window.clearTimeout(reconnectTimeout)
    reconnectTimeout = null
  }

  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const wsUrl = `${protocol}//${window.location.host}${import.meta.env.BASE_URL}ws/logs`
  
  const ws = new WebSocket(wsUrl)
  globalWs = ws

  ws.onopen = () => {
    globalConnected = true
    if (reconnectTimeout !== null) {
      window.clearTimeout(reconnectTimeout)
      reconnectTimeout = null
    }
    globalListeners.forEach(listener => listener({ type: 'connected' }))
    console.log('WebSocket connected')
  }

  ws.onclose = () => {
    globalConnected = false
    globalListeners.forEach(listener => listener({ type: 'disconnected' }))
    console.log('WebSocket disconnected')
    if (shouldReconnect && reconnectTimeout === null) {
      reconnectTimeout = window.setTimeout(() => {
        reconnectTimeout = null
        connectGlobal()
      }, 3000)
    }
  }

  ws.onerror = (error) => {
    console.error('WebSocket error:', error)
  }

  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data)
      if (data.type === 'log') {
        globalLogs = [...globalLogs.slice(-200), data.data]
      }
      globalListeners.forEach(listener => listener(data))
    } catch (e) {
      console.error('Failed to parse WebSocket message:', e)
    }
  }
}

export function useWebSocket(onStatsUpdate?: (stats: Stats) => void) {
  const [logs, setLogs] = useState<LogEntry[]>(globalLogs)
  const [connected, setConnected] = useState(globalConnected)
  const [waitingForLogin, setWaitingForLogin] = useState(false)

  useEffect(() => {
    const listener = (data: { type: string; data?: unknown }) => {
      if (data.type === 'connected') {
        setConnected(true)
      } else if (data.type === 'disconnected') {
        setConnected(false)
      } else if (data.type === 'log') {
        setLogs(prev => [...prev.slice(-200), data.data as LogEntry])
      } else if (data.type === 'login_required') {
        setWaitingForLogin(true)
      } else if (data.type === 'login_resolved') {
        setWaitingForLogin(false)
      } else if (data.type === 'stats_update') {
        if (onStatsUpdate && data.data) {
          const stats = data.data as Stats
          if (!stats.waiting_for_login) {
            setWaitingForLogin(false)
          }
          onStatsUpdate(stats)
        }
      }
    }

    globalListeners.add(listener)
    
    if (!globalWs || globalWs.readyState === WebSocket.CLOSED) {
      shouldReconnect = true
      connectGlobal()
    }

    setConnected(globalConnected)
    setLogs(globalLogs)

    return () => {
      globalListeners.delete(listener)
    }
  }, [onStatsUpdate])

  const clearLogs = useCallback(() => {
    globalLogs = []
    setLogs([])
  }, [])

  const setWaitingForLoginExternal = useCallback((value: boolean) => {
    setWaitingForLogin(value)
  }, [])

  return { logs, connected, clearLogs, waitingForLogin, setWaitingForLogin: setWaitingForLoginExternal }
}
