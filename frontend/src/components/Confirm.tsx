import { useLayoutEffect, useRef, useState } from 'react'

type Prompt = { title: string; detail: string; action: string; accept: () => void }

function ConfirmDialog({prompt, close}:{prompt:Prompt; close:()=>void}) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const node = ref.current!
    node.showModal()
    return () => node.close()
  }, [])
  return <dialog ref={ref} aria-label={prompt.title} onCancel={close} className="df-dialog">
    <h2 className="text-lg font-semibold">{prompt.title}</h2>
    <p className="my-4 break-words text-sm leading-6 text-[var(--text-secondary)]">{prompt.detail}</p>
    <div className="flex flex-wrap justify-end gap-2">
      <button className="btn btn-secondary" onClick={close}>取消</button>
      <button className="btn btn-primary" onClick={() => { close(); prompt.accept() }}>{prompt.action}</button>
    </div>
  </dialog>
}

export function useConfirm() {
  const [prompt, ask] = useState<Prompt | null>(null)
  const dialog = prompt && <ConfirmDialog prompt={prompt} close={() => ask(null)}/>
  return { ask, dialog }
}

export function useDeliveryConfirm() {
  const { ask, dialog } = useConfirm()
  const [checking, setChecking] = useState(false)
  async function confirmDelivery(ids: number[], submit: (ids: number[], dry: boolean) => void, fail: (message: string) => void, summary?: string) {
    if (!ids.length || checking) return
    setChecking(true)
    try {
      const response = await fetch(import.meta.env.BASE_URL + 'api/config')
      if (!response.ok) throw new Error()
      const dry = (await response.json()).apply.dry_run === true
      ask({
        title: `确认${dry ? '模拟' : ''}投递 ${ids.length} 个岗位？`,
        detail: (summary ? summary + '。' : '') + (dry ? '当前为模拟模式，不会发送消息或简历。' : '确认后将立即启动真实投递，可能向招聘方发送消息或简历。已发出的内容无法撤回。'),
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
