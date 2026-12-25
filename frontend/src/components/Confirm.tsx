import { useEffect, useRef, useState } from 'react'

type Prompt = { title: string; detail: string; action: string; accept: () => void }

export function useConfirm() {
  const [prompt, ask] = useState<Prompt | null>(null)
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    if (prompt) ref.current?.showModal()
  }, [prompt])
  const dialog = prompt && (
    <dialog ref={ref} aria-label={prompt.title} onCancel={() => ask(null)}
      className="m-auto w-[calc(100%-2rem)] max-w-sm rounded-2xl border border-[var(--border-strong)] bg-[var(--bg-base)] p-6 text-[var(--text-primary)] shadow-2xl backdrop:bg-black/70">
      <h2 className="text-lg font-semibold">{prompt.title}</h2>
      <p className="my-4 break-words text-sm leading-6 text-slate-300">{prompt.detail}</p>
      <div className="flex flex-wrap justify-end gap-2">
        <button className="btn btn-secondary" onClick={() => ask(null)}>取消</button>
        <button className="btn btn-primary" onClick={() => { ask(null); prompt.accept() }}>{prompt.action}</button>
      </div>
    </dialog>
  )
  return { ask, dialog }
}

export function useDeliveryConfirm() {
  const { ask, dialog } = useConfirm()
  const [checking, setChecking] = useState(false)
  async function confirmDelivery(ids: number[], submit: (ids: number[], dry: boolean) => void, fail: (message: string) => void) {
    if (!ids.length || checking) return
    setChecking(true)
    try {
      const response = await fetch(import.meta.env.BASE_URL + 'api/config')
      if (!response.ok) throw new Error()
      const dry = (await response.json()).apply.dry_run === true
      ask({
        title: `确认${dry ? '模拟' : ''}投递 ${ids.length} 个岗位？`,
        detail: dry ? '当前为模拟模式，不会发送消息或简历。' : '确认后将立即启动真实投递，可能向招聘方发送消息或简历。已发出的内容无法撤回。',
        action: dry ? '开始模拟' : '确认投递',
        accept: () => submit(ids, dry),
      })
    } catch {
      fail('暂时无法确认投递模式，请刷新后重试。')
    } finally {
      setChecking(false)
    }
  }
  return { confirmDelivery, checking, dialog }
}
