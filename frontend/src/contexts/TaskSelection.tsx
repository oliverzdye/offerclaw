import { createContext, useContext, useState, type ReactNode } from 'react'
import type { TaskConfig } from '../types'

type Channel = TaskConfig['platform']
type Selection = {
  preset?: string
  channel?: Channel
  setPreset: (id?: string) => void
  setChannel: (platform: Channel) => void
}

const TaskSelection = createContext<Selection | undefined>(undefined)

// Keep explicit choices across workspace routes. A new session starts fresh,
// and choosing a preset never changes the account's saved default.
export function TaskSelectionProvider({ children }: { children: ReactNode }) {
  const [preset, setPreset] = useState<string>()
  const [channel, setChannel] = useState<Channel>()
  return <TaskSelection.Provider value={{ preset, setPreset, channel, setChannel }}>
    {children}
  </TaskSelection.Provider>
}

export function useTaskSelection() {
  const selection = useContext(TaskSelection)
  if (!selection) throw new Error('TaskSelectionProvider missing')
  return selection
}
