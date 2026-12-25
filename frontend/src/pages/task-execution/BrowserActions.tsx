import { useMemo, useState } from 'react'
import {
  Bot,
  Play,
  AlertCircle,
  CheckCircle2,
  XCircle,
  Globe,
  ClipboardList,
} from 'lucide-react'
import { BrowserAction, BrowserActionsResponse } from '../../types'

const DEFAULT_ACTIONS = JSON.stringify(
  [
    { action: 'wait', by: 'css', selector: 'body', timeout: 10, state: 'presence' },
    { action: 'snapshot', filename: 'manual_actions.png', output_dir: 'logs' },
  ],
  null,
  2
)

type ParsedActionsResult =
  | { ok: true; actions: BrowserAction[] }
  | { ok: false; message: string }

export default function BrowserActions() {
  const [startUrl, setStartUrl] = useState('https://www.zhipin.com/web/geek/job')
  const [stopOnError, setStopOnError] = useState(true)
  const [keepBrowserOpen, setKeepBrowserOpen] = useState(false)
  const [actionsText, setActionsText] = useState(DEFAULT_ACTIONS)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<BrowserActionsResponse | null>(null)

  const parsedActions = useMemo<ParsedActionsResult>(() => {
    try {
      const value = JSON.parse(actionsText) as unknown
      if (!Array.isArray(value)) {
        return { ok: false, message: 'actions 必须是 JSON 数组' }
      }
      return { ok: true, actions: value as BrowserAction[] }
    } catch (e) {
      return { ok: false, message: `JSON 解析失败: ${(e as Error).message}` }
    }
  }, [actionsText])

  const handleRun = async () => {
    setError('')
    setResult(null)

    if (!parsedActions.ok) {
      setError(parsedActions.message)
      return
    }

    setRunning(true)
    try {
      const res = await fetch(import.meta.env.BASE_URL + 'api/browser/actions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          start_url: startUrl.trim() || undefined,
          stop_on_error: stopOnError,
          keep_browser_open: keepBrowserOpen,
          actions: parsedActions.actions,
        }),
      })

      if (!res.ok) {
        const data = await res.json().catch(() => ({}))
        setError(data.detail || `请求失败 (${res.status})`)
        return
      }

      const data: BrowserActionsResponse = await res.json()
      setResult(data)
    } catch (e) {
      setError(`请求异常: ${(e as Error).message}`)
    } finally {
      setRunning(false)
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold text-gray-900">浏览器动作</h2>
        <span className="text-sm text-gray-500">OpenClaw 风格动作执行器</span>
      </div>

      <div className="card space-y-5">
        <h3 className="text-lg font-semibold flex items-center gap-2">
          <Bot className="w-5 h-5 text-blue-600" />
          动作配置
        </h3>

        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">
            <Globe className="w-4 h-4 inline mr-1" />
            起始 URL
          </label>
          <input
            className="input"
            value={startUrl}
            onChange={(e) => setStartUrl(e.target.value)}
            placeholder="https://www.zhipin.com/web/geek/job"
          />
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <label className="flex items-center gap-2 p-3 bg-gray-50 rounded-lg border border-gray-200 cursor-pointer">
            <input
              type="checkbox"
              checked={stopOnError}
              onChange={(e) => setStopOnError(e.target.checked)}
              className="rounded"
            />
            <span className="text-sm text-gray-700">遇到错误即停止</span>
          </label>

          <label className="flex items-center gap-2 p-3 bg-gray-50 rounded-lg border border-gray-200 cursor-pointer">
            <input
              type="checkbox"
              checked={keepBrowserOpen}
              onChange={(e) => setKeepBrowserOpen(e.target.checked)}
              className="rounded"
            />
            <span className="text-sm text-gray-700">执行完成后保持浏览器打开</span>
          </label>
        </div>

        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">
            <ClipboardList className="w-4 h-4 inline mr-1" />
            actions(JSON 数组)
          </label>
          <textarea
            className="input font-mono text-sm min-h-[260px]"
            value={actionsText}
            onChange={(e) => setActionsText(e.target.value)}
          />
          {!parsedActions.ok && (
            <p className="text-sm text-red-600 mt-2">{parsedActions.message}</p>
          )}
        </div>

        {error && (
          <div className="p-3 rounded-lg border border-red-200 bg-red-50 text-red-700 text-sm flex items-center gap-2">
            <AlertCircle className="w-4 h-4" />
            {error}
          </div>
        )}

        <div className="flex items-center gap-3">
          <button
            onClick={handleRun}
            disabled={running}
            className="btn btn-primary flex items-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
          >
            <Play className="w-4 h-4" />
            {running ? '执行中...' : '执行动作'}
          </button>
        </div>
      </div>

      {result && (
        <div className="card space-y-5">
          <h3 className="text-lg font-semibold">执行结果</h3>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="p-4 rounded-lg bg-blue-50 border border-blue-100">
              <p className="text-sm text-blue-700">总动作数</p>
              <p className="text-2xl font-bold text-blue-900">{result.summary.total_actions}</p>
            </div>
            <div className="p-4 rounded-lg bg-green-50 border border-green-100">
              <p className="text-sm text-green-700">成功</p>
              <p className="text-2xl font-bold text-green-900">{result.summary.ok}</p>
            </div>
            <div className="p-4 rounded-lg bg-red-50 border border-red-100">
              <p className="text-sm text-red-700">失败</p>
              <p className="text-2xl font-bold text-red-900">{result.summary.failed}</p>
            </div>
          </div>

          <div className="text-sm text-gray-600 space-y-1">
            <p>开始时间: {result.started_at}</p>
            <p>结束时间: {result.finished_at}</p>
            <p>当前页面: {result.page.title || '-'} ({result.page.url || '-'})</p>
          </div>

          <div className="overflow-x-auto border border-gray-100 rounded-lg">
            <table className="w-full">
              <thead>
                <tr className="border-b border-gray-200 bg-gray-50">
                  <th className="text-left py-2 px-3 text-sm font-medium text-gray-600">#</th>
                  <th className="text-left py-2 px-3 text-sm font-medium text-gray-600">动作</th>
                  <th className="text-left py-2 px-3 text-sm font-medium text-gray-600">状态</th>
                  <th className="text-left py-2 px-3 text-sm font-medium text-gray-600">耗时(ms)</th>
                  <th className="text-left py-2 px-3 text-sm font-medium text-gray-600">详情</th>
                </tr>
              </thead>
              <tbody>
                {result.results.map((item, index) => (
                  <tr key={`${index}_${item.action || 'unknown'}`} className="border-b border-gray-100">
                    <td className="py-2 px-3 text-sm text-gray-600">{index + 1}</td>
                    <td className="py-2 px-3 text-sm font-medium text-gray-900">{item.action || '-'}</td>
                    <td className="py-2 px-3">
                      {item.ok ? (
                        <span className="badge badge-success inline-flex items-center gap-1">
                          <CheckCircle2 className="w-3 h-3" />
                          成功
                        </span>
                      ) : (
                        <span className="badge badge-error inline-flex items-center gap-1">
                          <XCircle className="w-3 h-3" />
                          失败
                        </span>
                      )}
                    </td>
                    <td className="py-2 px-3 text-sm text-gray-600">{item.elapsed_ms ?? '-'}</td>
                    <td className="py-2 px-3 text-xs text-gray-600 font-mono whitespace-pre-wrap break-all">
                      {item.error || JSON.stringify(item)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}
