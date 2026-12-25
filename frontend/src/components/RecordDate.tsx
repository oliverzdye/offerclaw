import { useEffect, useId, useRef, useState } from 'react'
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react'

// Dates are Shanghai calendar days, independent of the browser's local zone.
const iso = (day: Date) => day.toISOString().slice(0, 10)
const days = ['一', '二', '三', '四', '五', '六', '日']

export function validDate(raw: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) return ''
  const day = new Date(raw)
  return Number.isFinite(day.getTime()) && day.getUTCFullYear() >= 1000 && iso(day) === raw ? raw : ''
}

export default function RecordDate({ value, onChange, disabled }: {
  value: string
  onChange: (value: string) => void
  disabled: boolean
}) {
  const id = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const today = new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
  const [cursor, setCursor] = useState(() => new Date(value || today))
  const year = cursor.getUTCFullYear()
  const month = cursor.getUTCMonth()
  const offset = (new Date(Date.UTC(year, month, 1)).getUTCDay() + 6) % 7
  const count = new Date(Date.UTC(year, month + 1, 0)).getUTCDate()

  useEffect(() => {
    if (dialog.current?.open) dialog.current.querySelector<HTMLButtonElement>('[data-cursor=true]')?.focus()
  }, [cursor])

  function shift(by: number, unit: 'day' | 'month') {
    const next = new Date(cursor)
    if (unit === 'day') next.setUTCDate(next.getUTCDate() + by)
    else {
      next.setUTCMonth(month + by, 1)
      next.setUTCDate(Math.min(cursor.getUTCDate(), new Date(Date.UTC(year, month + by + 1, 0)).getUTCDate()))
    }
    if (next.getUTCFullYear() <= 9999 && next.getUTCFullYear() >= 1000) setCursor(next)
  }

  function choose(day: string) {
    dialog.current?.close()
    onChange(day)
  }

  return (
    <div className="record-date-picker">
      <button type="button" className="btn btn-secondary" aria-label="投递日期" aria-haspopup="dialog" aria-controls={id}
        disabled={disabled} onClick={() => { setCursor(new Date(value || today)); dialog.current?.showModal() }}>
        <CalendarDays size={16} /> {value || '全部日期'}
      </button>
      <dialog id={id} ref={dialog} className="df-dialog record-calendar" aria-label="选择日期"
        onClick={event => { if (event.target === event.currentTarget) dialog.current?.close() }}>
        <div>
          <div className="record-calendar-month">
            <button className="icon-button" aria-label="上个月" onClick={() => shift(-1, 'month')}><ChevronLeft size={17} /></button>
            <h3 aria-live="polite">{year} 年 {month + 1} 月</h3>
            <button className="icon-button" aria-label="下个月" onClick={() => shift(1, 'month')}><ChevronRight size={17} /></button>
          </div>
          <div className="record-calendar-grid" onKeyDown={e => {
            if (e.key === 'PageUp' || e.key === 'PageDown') {
              e.preventDefault()
              shift((e.key === 'PageUp' ? -1 : 1) * (e.shiftKey ? 12 : 1), 'month')
            }
            const delta = { ArrowUp: -7, ArrowDown: 7, ArrowLeft: -1, ArrowRight: 1 }[e.key]
            if (delta) { e.preventDefault(); shift(delta, 'day') }
          }}>
            {days.map(day => <span key={day}>{day}</span>)}
            {Array.from({ length: count }, (_, i) => {
              const day = iso(new Date(Date.UTC(year, month, i + 1)))
              const focused = i + 1 === cursor.getUTCDate()
              return (
                <button key={day} aria-label={day} aria-pressed={day === value} aria-current={day === today ? 'date' : undefined}
                  data-cursor={focused} tabIndex={focused ? 0 : -1} style={{ gridColumnStart: !i ? offset + 1 : undefined }}
                  onClick={() => choose(day)}>{i + 1}</button>
              )
            })}
          </div>
          <div className="record-detail-actions">
            <button className="btn btn-ghost btn-sm" onClick={() => dialog.current?.close()}>取消</button>
            <button className="btn btn-secondary btn-sm" onClick={() => choose('')}>全部日期</button>
            <button className="btn btn-primary btn-sm" onClick={() => choose(today)}>今天</button>
          </div>
        </div>
      </dialog>
    </div>
  )
}
