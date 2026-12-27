import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown } from 'lucide-react'

type Props = {
  label: string
  value: string
  options: { value: string; label: string }[]
  triggerLabel?: string
  disabled?: boolean
  onChange: (value: string) => void
}

export default function Choice({ label, value, options, disabled, triggerLabel, onChange }: Props) {
  const [active, setActive] = useState(-1)
  const [position, setPosition] = useState<CSSProperties>({})
  const id = useId()
  const button = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const selected = options.findIndex(option => option.value === value)
  const open = active >= 0 && !disabled && options.length > 0
  useLayoutEffect(() => {
    if (!open) return
    function place() {
      const box = button.current!.getBoundingClientRect()
      const available = window.innerHeight - 10 - (window.innerWidth <= 800 ? document.querySelector('nav')?.offsetHeight || 0 : 0)
      const below = available - box.bottom
      const above = box.top - (window.innerWidth <= 800 ? 74 : 10)
      const up = below < Math.min(254, options.length * 46 + 14) && above > below
      const width = Math.min(Math.max(174, box.width), window.innerWidth - 20)
      setPosition({ width, left: Math.max(10, Math.min(box.left, window.innerWidth - width - 10)),
        top: up ? undefined : box.bottom + 5, bottom: up ? window.innerHeight - box.top + 5 : undefined,
        maxHeight: Math.min(254, (up ? above : below) - 6) })
    }
    function outside(e: PointerEvent) {
      if (!button.current?.contains(e.target as Node) && !list.current?.contains(e.target as Node)) setActive(-1)
    }
    place()
    document.addEventListener('pointerdown', outside)
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
    return () => {
      document.removeEventListener('pointerdown', outside)
      window.removeEventListener('resize', place)
      window.removeEventListener('scroll', place, true)
    }
  }, [open, options.length])
  useEffect(() => {
    if (open) document.getElementById(id + active)?.scrollIntoView({ block: 'nearest' })
  }, [active, open, id])
  function choose(index: number) {
    if (options[index]) onChange(options[index].value)
    setActive(-1)
    button.current?.focus({ preventScroll: true })
  }
  return <>
    <button ref={button} type="button" role="combobox" aria-label={label} aria-expanded={open} aria-controls={open ? id : undefined}
      aria-activedescendant={open ? id + active : undefined} disabled={disabled || !options.length}
      className="btn btn-secondary df-choice" onBlur={e => { if (!list.current?.contains(e.relatedTarget)) setActive(-1) }}
      onClick={() => setActive(open ? -1 : Math.max(selected, 0))}
      onKeyDown={e => {
        if (open && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setActive(-1) }
        if (['ArrowDown','ArrowUp','Home','End'].includes(e.key)) {
          e.preventDefault()
          if (e.key === 'Home') setActive(0)
          else if (e.key === 'End') setActive(options.length - 1)
          else setActive(!open ? Math.max(selected, 0) : (active + (e.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length)
        }
        if (open && ['Enter',' '].includes(e.key)) { e.preventDefault(); choose(active) }
      }}>
      <span className="truncate">{triggerLabel || options[selected]?.label || '请选择'}</span><ChevronDown size={16}/>
    </button>
    {open && createPortal(<ul ref={list} role="listbox" aria-label={label} id={id} style={position} className="df-options">
      {options.map((opt, i) => <li role="option" id={id + i} aria-selected={i === selected} key={opt.value}
        onMouseDown={e => e.preventDefault()} onMouseMove={() => setActive(i)} onClick={() => choose(i)}
        className={active === i ? 'focused' : ''}>
        {opt.label}{i === selected && <Check size={16}/>}
      </li>)}
    </ul>, button.current?.closest('dialog, [data-account-view]') || document.body)}
  </>
}
