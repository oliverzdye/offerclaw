import { useEffect, useId, useRef, useState } from 'react'
import { Check, ChevronDown } from 'lucide-react'

type Props = {
  label: string
  value: string
  options: { value: string; label: string }[]
  disabled?: boolean
  onChange: (value: string) => void
}

export default function Choice({ label, value, options, disabled, onChange }: Props) {
  const [active, setActive] = useState(-1)
  const id = useId()
  const root = useRef<HTMLDivElement>(null)
  const selected = options.findIndex(option => option.value === value)
  const open = active >= 0 && !disabled && options.length > 0
  useEffect(() => {
    if (open) document.getElementById(id + active)?.scrollIntoView({ block: 'nearest' })
  }, [active, open, id])
  useEffect(() => {
    const outside = (e: PointerEvent) => {
      if (!root.current?.contains(e.target as Node)) setActive(-1)
    }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [])
  function choose(index: number) {
    if (options[index]) onChange(options[index].value)
    setActive(-1)
  }
  return (
    <div ref={root} className="relative min-w-0">
      <button type="button" role="combobox" aria-label={label} aria-expanded={open} aria-controls={id}
        aria-activedescendant={open ? id + active : undefined} disabled={disabled || !options.length}
        className="btn btn-secondary w-full !justify-between gap-3" onBlur={() => setActive(-1)}
        onClick={() => setActive(open ? -1 : Math.max(selected, 0))}
        onKeyDown={e => {
          if (e.key === 'Escape') setActive(-1)
          if (['ArrowDown','ArrowUp','Home','End'].includes(e.key)) {
            e.preventDefault()
            if (e.key === 'Home') setActive(0)
            else if (e.key === 'End') setActive(options.length - 1)
            else setActive(!open ? Math.max(selected, 0) : (active + (e.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length)
          }
          if (open && ['Enter',' '].includes(e.key)) { e.preventDefault(); choose(active) }
        }}>
        <span className="truncate">{options[selected]?.label || '请选择'}</span><ChevronDown size={16} />
      </button>
      {open && <ul role="listbox" aria-label={label} id={id} className="absolute left-0 z-40 mt-1 max-h-60 w-full min-w-40 overflow-auto rounded-xl border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-1 shadow-2xl">
        {options.map((opt, i) => <li role="option" id={id + i} aria-selected={i === selected} key={opt.value}
          onMouseDown={e => e.preventDefault()} onMouseEnter={() => setActive(i)} onClick={() => choose(i)}
          className={`flex cursor-pointer items-center justify-between gap-2 break-all rounded-lg p-3 text-sm aria-selected:text-teal-300 ${active === i ? 'bg-white/10' : ''}`}>
          {opt.label}{i === selected && <Check size={16} className="shrink-0"/>}
        </li>)}
      </ul>}
    </div>
  )
}
