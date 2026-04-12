import { useEffect, useMemo, useState } from 'react'
import { CheckCircle2, XCircle, RefreshCw, ExternalLink, ChevronLeft, ChevronRight, AlertCircle, Loader2 } from 'lucide-react'
import { ReviewRecord } from '../types'

interface ReviewQueuePanelProps {
  onPendingChange?: (pendingCount: number) => void
}

export default function ReviewQueuePanel({ onPendingChange }: ReviewQueuePanelProps) {
  const [records, setRecords] = useState<ReviewRecord[]>([])
  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [loading, setLoading] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [page, setPage] = useState(1)
  const pageSize = 15

  const totalPages = Math.max(1, Math.ceil(records.length / pageSize))
  const pageRecords = useMemo(
    () => records.slice((page - 1) * pageSize, page * pageSize),
    [records, page]
  )

  const allChecked = useMemo(
    () => pageRecords.length > 0 && pageRecords.every((r) => selectedIds.includes(r.id)),
    [pageRecords, selectedIds]
  )
  const allGlobalChecked = useMemo(
    () => records.length > 0 && selectedIds.length === records.length,
    [records.length, selectedIds.length]
  )

  const parseJsonSafe = (text: string) => {
    if (!text || !text.trim()) return null
    try {
      return JSON.parse(text) as Record<string, unknown>
    } catch {
      return null
    }
  }

  const fetchPending = async (silent = false) => {
    if (!silent) setLoading(true)
    setError('')
    try {
      const res = await fetch('/api/review/pending')
      const raw = await res.text()
      const data = parseJsonSafe(raw)
      if (!res.ok) {
        const detail = (data?.detail as string) || `请求失败 (${res.status})`
        throw new Error(detail)
      }
      if (!data) {
        throw new Error('后端响应为空，请确认后端服务已启动')
      }
      const rows = ((data.records as ReviewRecord[]) || []) as ReviewRecord[]
      setRecords(rows)
      setSelectedIds((prev) => prev.filter((id) => rows.some((r) => r.id === id)))
      setPage((prev) => {
        const nextTotalPages = Math.max(1, Math.ceil(rows.length / pageSize))
        return Math.min(prev, nextTotalPages)
      })
      onPendingChange?.(rows.length)
    } catch (e) {
      setError(`加载失败: ${(e as Error).message}`)
    } finally {
      if (!silent) setLoading(false)
    }
  }

  useEffect(() => {
    fetchPending(false)
    const timer = window.setInterval(() => fetchPending(true), 5000)
    return () => window.clearInterval(timer)
  }, [onPendingChange])

  const toggleCurrentPage = () => {
    if (allChecked) {
      const currentPageIds = new Set(pageRecords.map((r) => r.id))
      setSelectedIds((prev) => prev.filter((id) => !currentPageIds.has(id)))
      return
    }
    const currentPageIds = pageRecords.map((r) => r.id)
    setSelectedIds((prev) => Array.from(new Set([...prev, ...currentPageIds])))
  }

  const toggleAllGlobal = () => {
    if (allGlobalChecked) {
      setSelectedIds([])
      return
    }
    setSelectedIds(records.map((r) => r.id))
  }

  const toggleOne = (id: number) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    )
  }

  const submitDecision = async (decision: 'approved' | 'rejected', ids?: number[]) => {
    const targetIds = ids && ids.length > 0 ? ids : selectedIds
    if (targetIds.length === 0) {
      setError('请先选择至少 1 条记录')
      return
    }

    setSubmitting(true)
    setError('')
    setMessage('')
    try {
      const res = await fetch('/api/review/decision', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          decision,
          record_ids: targetIds,
        }),
      })
      const raw = await res.text()
      const data = parseJsonSafe(raw)
      if (!res.ok) {
        const detail = (data?.detail as string) || `请求失败 (${res.status})`
        setError(detail)
        return
      }
      if (!data) {
        setError('后端响应为空，请确认后端服务已启动')
        return
      }
      if (data.success !== true) {
        const detail = (data.detail as string) || (data.message as string) || `提交失败 (${res.status})`
        setError(detail)
        return
      }
      const updated = String(data.updated ?? 0)
      if (decision === 'approved') {
        const autoStarted = data.auto_apply_started === true
        const tail = autoStarted ? '，系统已自动启动投递流程' : ''
        setMessage(`已通过 ${updated} 条${tail}`)
      } else {
        setMessage(`已忽略 ${updated} 条`)
      }
      if (!ids) setSelectedIds([])
      await fetchPending(false)
    } catch (e) {
      setError(`提交失败: ${(e as Error).message}`)
    } finally {
      setSubmitting(false)
    }
  }

  const panel = (
    <div className="card space-y-4">
      <div className="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
        <div>
          <h3 className="text-[15px] font-semibold text-[var(--text-primary)]">待确认列表</h3>
          <p className="mt-1 text-[13px] text-[var(--text-tertiary)]">
            先完成人工筛选，通过后系统会自动续跑投递，不需要再次回工作台手动启动。
          </p>
        </div>
        <button
          className="btn btn-secondary btn-sm self-start"
          onClick={() => fetchPending(false)}
          disabled={loading}
        >
          {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
          刷新
        </button>
      </div>

      <div className="flex flex-col gap-4 rounded-2xl p-4 lg:flex-row lg:items-center lg:gap-6" style={{ background: 'var(--bg-base)', border: '1px solid var(--border-default)' }}>
        <div className="flex items-center gap-3 min-w-[180px]">
          <div className="w-10 h-10 rounded-lg flex items-center justify-center" style={{ background: 'var(--bg-elevated)' }}>
            <span className="text-[18px] font-semibold" style={{ color: 'var(--text-primary)' }}>{records.length}</span>
          </div>
          <div>
            <p className="text-[12px]" style={{ color: 'var(--text-tertiary)' }}>待确认</p>
            <p className="text-[13px] font-medium" style={{ color: 'var(--text-secondary)' }}>岗位数量</p>
          </div>
        </div>
        
        <div className="hidden h-8 w-px lg:block" style={{ background: 'var(--border-default)' }} />
        
        <div className="flex items-center gap-3 min-w-[150px]">
          <div className="w-10 h-10 rounded-lg flex items-center justify-center" style={{ background: 'var(--accent-primary-light)' }}>
            <span className="text-[18px] font-semibold" style={{ color: 'var(--accent-primary)' }}>{selectedIds.length}</span>
          </div>
          <div>
            <p className="text-[12px]" style={{ color: 'var(--text-tertiary)' }}>已勾选</p>
            <p className="text-[13px] font-medium" style={{ color: 'var(--accent-primary)' }}>待处理</p>
          </div>
        </div>
        
        <div className="hidden h-8 w-px lg:block" style={{ background: 'var(--border-default)' }} />
        
        <div className="flex flex-1 items-start gap-2 lg:items-center">
          <AlertCircle className="w-4 h-4 flex-shrink-0" style={{ color: records.length > 0 ? 'var(--accent-primary)' : 'var(--text-tertiary)' }} />
          <p className="text-[13px] leading-6" style={{ color: 'var(--text-secondary)' }}>
            {records.length > 0 ? '当前批次还在等待你的判断，处理完后系统会自动切到投递阶段' : '当前没有待确认岗位，可以回工作台继续发起新一轮搜索'}
          </p>
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 p-3 rounded-lg bg-[var(--accent-danger-light)] border border-[var(--accent-danger)]/20">
          <AlertCircle className="w-4 h-4 text-[var(--accent-danger)] flex-shrink-0" />
          <p className="text-[13px] text-[var(--accent-danger)]">{error}</p>
        </div>
      )}
      {message && (
        <div className="flex items-center gap-2 p-3 rounded-lg bg-[var(--accent-success-light)] border border-[var(--accent-success)]/20">
          <CheckCircle2 className="w-4 h-4 text-[var(--accent-success)] flex-shrink-0" />
          <p className="text-[13px] text-[var(--accent-success)]">{message}</p>
        </div>
      )}

      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex flex-wrap items-center gap-2">
          <button
            className="btn btn-success btn-sm"
            onClick={() => submitDecision('approved')}
            disabled={submitting || selectedIds.length === 0}
          >
            {submitting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CheckCircle2 className="w-3.5 h-3.5" />}
            批量通过
          </button>
          <button
            className="btn btn-danger btn-sm"
            onClick={() => submitDecision('rejected')}
            disabled={submitting || selectedIds.length === 0}
          >
            <XCircle className="w-3.5 h-3.5" />
            批量忽略
          </button>
          <button className="btn btn-secondary btn-sm" onClick={toggleCurrentPage} disabled={pageRecords.length === 0}>
            {allChecked ? '取消当前页' : '当前页全选'}
          </button>
          <button className="btn btn-secondary btn-sm" onClick={toggleAllGlobal} disabled={records.length === 0}>
            {allGlobalChecked ? '取消全部' : '全部全选'}
          </button>
        </div>
        <span className="text-[13px] text-[var(--text-tertiary)] lg:text-right">
          已选 {selectedIds.length} / {records.length}
        </span>
      </div>

      {loading ? (
        <div className="flex flex-col items-center justify-center py-12">
          <Loader2 className="w-8 h-8 animate-spin text-[var(--accent-primary)]" />
          <p className="mt-3 text-[13px] text-[var(--text-tertiary)]">加载中...</p>
        </div>
      ) : records.length === 0 ? (
        <div className="empty-state">
          <CheckCircle2 className="empty-state-icon" />
          <p className="empty-state-title">暂无待确认</p>
          <p className="empty-state-desc">所有候选岗位已处理完毕</p>
        </div>
      ) : (
        <>
          <div className="overflow-x-auto rounded-lg" style={{ border: '1px solid var(--border-default)' }}>
            <table className="table">
              <thead>
                <tr>
                  <th className="w-10">
                    <input
                      type="checkbox"
                      checked={allChecked}
                      onChange={toggleCurrentPage}
                      className="checkbox"
                    />
                  </th>
                  <th>职位</th>
                  <th>公司</th>
                  <th>薪资</th>
                  <th>分数</th>
                  <th className="w-20">链接</th>
                  <th className="w-28">快捷处理</th>
                </tr>
              </thead>
              <tbody>
                {pageRecords.map((record) => (
                  <tr key={record.id}>
                    <td>
                      <input
                        type="checkbox"
                        checked={selectedIds.includes(record.id)}
                        onChange={() => toggleOne(record.id)}
                        className="checkbox"
                      />
                    </td>
                    <td>
                      <div className="font-medium text-[var(--text-primary)]">{record.job_title}</div>
                      {record.message && (
                        <div className="text-[12px] text-[var(--text-tertiary)] mt-1 line-clamp-2">{record.message}</div>
                      )}
                    </td>
                    <td className="text-[var(--text-secondary)]">{record.company}</td>
                    <td className="text-[var(--text-secondary)]">{record.salary || '-'}</td>
                    <td className="text-[var(--text-secondary)]">{record.score ?? '-'}</td>
                    <td>
                      {record.job_url ? (
                        <a
                          href={record.job_url}
                          target="_blank"
                          rel="noreferrer"
                          className="text-[var(--accent-info)] hover:text-[var(--accent-info)]/80 inline-flex items-center gap-1 text-[13px]"
                        >
                          打开
                          <ExternalLink className="w-3 h-3" />
                        </a>
                      ) : '-'}
                    </td>
                    <td>
                      <div className="flex items-center gap-1">
                        <button
                          className="btn btn-success btn-sm !px-2 !py-1"
                          disabled={submitting}
                          onClick={() => submitDecision('approved', [record.id])}
                        >
                          通过
                        </button>
                        <button
                          className="btn btn-danger btn-sm !px-2 !py-1"
                          disabled={submitting}
                          onClick={() => submitDecision('rejected', [record.id])}
                        >
                          忽略
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {records.length > pageSize && (
            <div className="flex items-center justify-between pt-3" style={{ borderTop: '1px solid var(--border-default)' }}>
              <p className="text-[13px] text-[var(--text-tertiary)]">
                第 {page} / {totalPages} 页（每页 {pageSize} 条）
              </p>
              <div className="flex items-center gap-1">
                <button
                  className="btn btn-secondary btn-sm"
                  disabled={page <= 1}
                  onClick={() => setPage((prev) => Math.max(1, prev - 1))}
                >
                  <ChevronLeft className="w-4 h-4" />
                </button>
                <button
                  className="btn btn-secondary btn-sm"
                  disabled={page >= totalPages}
                  onClick={() => setPage((prev) => Math.min(totalPages, prev + 1))}
                >
                  <ChevronRight className="w-4 h-4" />
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  )

  return panel
}
