import { useState, useEffect } from 'react'
import {
  Search,
  Filter,
  Eye,
  Calendar,
  Building2,
  RefreshCw,
  CheckCircle2,
  XCircle,
  AlertCircle,
  Loader2,
  FileText,
  ChevronLeft,
  ChevronRight,
  X,
} from 'lucide-react'
import { ApplyRecord, PaginatedResponse } from '../types'
import clsx from 'clsx'

export default function History() {
  const [records, setRecords] = useState<ApplyRecord[]>([])
  const [loading, setLoading] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [page, setPage] = useState(1)
  const [totalPages, setTotalPages] = useState(1)
  const [total, setTotal] = useState(0)
  const [statusFilter, setStatusFilter] = useState<string>('')
  const [dateFilter, setDateFilter] = useState<string>('')
  const [platformFilter, setPlatformFilter] = useState<string>('')
  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [actionMessage, setActionMessage] = useState('')
  const [actionError, setActionError] = useState('')
  const [selectedRecord, setSelectedRecord] = useState<ApplyRecord | null>(null)
  const [allRetryableTotal, setAllRetryableTotal] = useState(0)

  const RETRYABLE_STATUSES = ['failed'] as const
  const isRetryable = (status: string) => RETRYABLE_STATUSES.includes(status as (typeof RETRYABLE_STATUSES)[number])

  const getSelectableStatuses = (filter: string) => {
    if (!filter || filter === 'retriable') return new Set<string>(RETRYABLE_STATUSES)
    if (filter === 'approved') return new Set<string>(['approved'])
    if (isRetryable(filter)) return new Set<string>([filter])
    return new Set<string>()
  }

  const selectableStatuses = getSelectableStatuses(statusFilter)
  const isSelectableRecord = (record: ApplyRecord) => selectableStatuses.has(record.status)
  const selectableRecords = records.filter(isSelectableRecord)
  const allPageSelectableChecked =
    selectableRecords.length > 0 && selectableRecords.every((record) => selectedIds.includes(record.id))

  const getSelectionScopeText = () => {
    if (!statusFilter || statusFilter === 'retriable') return '可重投'
    if (statusFilter === 'approved') return '已确认待投递'
    if (statusFilter === 'skipped') return '已跳过'
    if (statusFilter === 'failed') return '投递失败'
    if (statusFilter === 'dry_run') return '模拟投递'
    if (statusFilter === 'rejected') return '已忽略'
    return '可选'
  }
  const selectionScopeText = getSelectionScopeText()
  const primaryActionText = statusFilter === 'approved' ? '开始投递' : '再次投递'
  const globalSelectText =
    statusFilter === 'approved'
      ? selectedIds.length >= allRetryableTotal && allRetryableTotal > 0
        ? '取消全选'
        : '全选待投递'
      : selectedIds.length >= allRetryableTotal && allRetryableTotal > 0
        ? '取消全选'
        : '全选可重投'

  const parseJsonSafe = (text: string) => {
    if (!text || !text.trim()) return null
    try {
      return JSON.parse(text) as Record<string, unknown>
    } catch {
      return null
    }
  }

  const getApiErrorText = (data: Record<string, unknown> | null, status: number, fallback: string) => {
    const detail = data?.detail
    if (typeof detail === 'string' && detail.trim()) return detail
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as Record<string, unknown>
      const msg = first?.msg
      if (typeof msg === 'string' && msg.trim()) return msg
    }
    const message = data?.message
    if (typeof message === 'string' && message.trim()) return message
    return `${fallback} (${status})`
  }

  const fetchRecords = async () => {
    setLoading(true)
    try {
      const params = new URLSearchParams()
      params.append('page', page.toString())
      params.append('page_size', '15')
      if (statusFilter) params.append('status', statusFilter)
      if (dateFilter) params.append('date', dateFilter)
      if (platformFilter) params.append('platform', platformFilter)

      const res = await fetch(`/api/records?${params}`)
      const data: PaginatedResponse<ApplyRecord> = await res.json()
      setRecords(data.records)
      setTotal(data.total)
      setTotalPages(data.total_pages)
    } catch (error) {
      console.error('Failed to fetch records:', error)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    fetchRecords()
  }, [page, statusFilter, dateFilter, platformFilter])

  const fetchAllRetryableIds = async () => {
    try {
      const params = new URLSearchParams()
      if (dateFilter) params.append('date', dateFilter)
      if (statusFilter) params.append('include_status', statusFilter)
      if (platformFilter) params.append('platform', platformFilter)
      const res = await fetch(`/api/records_retryable_ids?${params}`)
      const raw = await res.text()
      const data = parseJsonSafe(raw)
      if (!res.ok || !data) {
        throw new Error(getApiErrorText(data, res.status, '加载可重投列表失败'))
      }
      const ids = ((data.record_ids as number[]) || []) as number[]
      setAllRetryableTotal(Number(data.total || ids.length))
      return ids
    } catch (error) {
      setActionError(`加载可重投列表失败: ${(error as Error).message}`)
      return []
    }
  }

  useEffect(() => {
    fetchAllRetryableIds()
  }, [statusFilter, dateFilter, platformFilter])

  const toggleOne = (record: ApplyRecord) => {
    if (!isSelectableRecord(record)) return
    setSelectedIds((prev) =>
      prev.includes(record.id) ? prev.filter((id) => id !== record.id) : [...prev, record.id]
    )
  }

  const toggleAllCurrentPageSelectable = () => {
    if (allPageSelectableChecked) {
      setSelectedIds((prev) => prev.filter((id) => !selectableRecords.some((r) => r.id === id)))
      return
    }
    setSelectedIds((prev) => Array.from(new Set([...prev, ...selectableRecords.map((r) => r.id)])))
  }

  const toggleAllRetryableGlobal = async () => {
    if (selectedIds.length > 0 && allRetryableTotal > 0 && selectedIds.length >= allRetryableTotal) {
      setSelectedIds([])
      return
    }
    const ids = await fetchAllRetryableIds()
    setSelectedIds(ids)
  }

  const retryApply = async (ids?: number[]) => {
    const targetIds = ids && ids.length > 0 ? ids : selectedIds
    if (targetIds.length === 0) {
      setActionError(`请先选择"${selectionScopeText}"记录`)
      return
    }
    setSubmitting(true)
    setActionError('')
    setActionMessage('')
    try {
      const res = await fetch('/api/records/retry', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          record_ids: targetIds,
          platform: platformFilter || undefined,
        }),
      })
      const raw = await res.text()
      const data = parseJsonSafe(raw)
      if (!res.ok || !data || data.success !== true) {
        throw new Error(getApiErrorText(data, res.status, '再次投递请求失败'))
      }
      setActionMessage(String(data.message || `已处理 ${String(data.updated || 0)} 条`))
      if (!ids) setSelectedIds([])
      await fetchRecords()
    } catch (error) {
      setActionError(`再次投递失败: ${(error as Error).message}`)
    } finally {
      setSubmitting(false)
    }
  }

  const getStatusBadge = (status: string) => {
    const badges: Record<string, JSX.Element> = {
      success: (
        <span className="badge badge-success whitespace-nowrap">
          <CheckCircle2 className="w-3 h-3 flex-shrink-0" />
          成功
        </span>
      ),
      failed: (
        <span className="badge badge-danger whitespace-nowrap">
          <XCircle className="w-3 h-3 flex-shrink-0" />
          失败
        </span>
      ),
      pending: (
        <span className="badge badge-warning whitespace-nowrap">
          <Loader2 className="w-3 h-3 flex-shrink-0" />
          待处理
        </span>
      ),
      approved: (
        <span className="badge badge-info whitespace-nowrap">
          <Loader2 className="w-3 h-3 animate-pulse flex-shrink-0" />
          已确认待投递
        </span>
      ),
      rejected: (
        <span className="badge badge-neutral whitespace-nowrap">
          <XCircle className="w-3 h-3 flex-shrink-0" />
          已忽略
        </span>
      ),
      skipped: (
        <span className="badge badge-warning whitespace-nowrap">
          <AlertCircle className="w-3 h-3 flex-shrink-0" />
          已跳过
        </span>
      ),
      dry_run: (
        <span className="badge badge-info whitespace-nowrap">
          <FileText className="w-3 h-3 flex-shrink-0" />
          模拟
        </span>
      ),
    }
    return badges[status] || (
      <span className="badge badge-neutral whitespace-nowrap">
        {status}
      </span>
    )
  }

  const formatDate = (dateStr: string) => {
    const date = new Date(dateStr)
    return date.toLocaleString('zh-CN', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    })
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-[22px] font-semibold text-[var(--text-primary)]" style={{ fontFamily: 'var(--font-display)' }}>
            投递记录
          </h1>
        </div>
      </div>

      <div className="card">
        <div className="flex flex-col gap-3 mb-5 lg:flex-row lg:items-start lg:justify-between">
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-2">
              <Filter className="w-4 h-4 text-[var(--text-tertiary)]" />
              <select
                className="select"
                style={{ width: 'auto', minWidth: '120px' }}
                value={statusFilter}
                onChange={(e) => {
                  setStatusFilter(e.target.value)
                  setPage(1)
                  setSelectedIds([])
                }}
              >
                <option value="">全部状态</option>
                <option value="success">成功</option>
                <option value="failed">失败</option>
                <option value="pending">待处理</option>
                <option value="approved">已确认待投递</option>
                <option value="retriable">可重投</option>
                <option value="rejected">已忽略</option>
                <option value="skipped">已跳过</option>
                <option value="dry_run">模拟投递</option>
              </select>
            </div>

            <div className="flex items-center gap-2">
              <Calendar className="w-4 h-4 text-[var(--text-tertiary)]" />
              <input
                type="date"
                className="input"
                style={{ width: 'auto' }}
                value={dateFilter}
                onChange={(e) => {
                  setDateFilter(e.target.value)
                  setPage(1)
                  setSelectedIds([])
                }}
              />
            </div>

            <div className="flex items-center gap-2">
              <span className="text-[13px] text-[var(--text-tertiary)]">平台</span>
              <div className="flex rounded-lg overflow-hidden border border-[var(--border-default)]">
                {['', 'liepin', 'boss'].map((p) => (
                  <button
                    key={p}
                    onClick={() => {
                      setPlatformFilter(p)
                      setPage(1)
                      setSelectedIds([])
                    }}
                    className={clsx(
                      'px-3 py-2 text-[13px] font-medium transition-all',
                      platformFilter === p
                        ? 'bg-[var(--accent-primary)] text-[var(--text-inverse)]'
                        : 'bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)]'
                    )}
                  >
                    {p === '' ? '全部' : p === 'liepin' ? '猎聘' : 'BOSS'}
                  </button>
                ))}
              </div>
            </div>

            {(statusFilter || dateFilter || platformFilter) && (
              <button
                onClick={() => {
                  setStatusFilter('')
                  setDateFilter('')
                  setPlatformFilter('')
                  setPage(1)
                  setSelectedIds([])
                }}
                className="btn btn-ghost btn-sm"
              >
                清除筛选
              </button>
            )}
          </div>

          <div className="text-[13px] text-[var(--text-tertiary)] whitespace-nowrap lg:pt-2">
            第 {page} / {totalPages} 页，共 {total} 条
          </div>
        </div>

        <div className="flex items-center justify-between py-3 mb-4" style={{ borderBottom: '1px solid var(--border-default)' }}>
          <div className="flex items-center gap-3">
            <span className="text-[13px] px-2.5 py-1 rounded-md font-medium" style={{ color: 'var(--accent-primary)', background: 'var(--accent-primary-light)' }}>
              已选 {selectedIds.length} 条
            </span>
            <button
              onClick={() => retryApply()}
              disabled={submitting || selectedIds.length === 0}
              className="btn btn-primary btn-sm"
            >
              {submitting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
              {primaryActionText}
            </button>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={toggleAllCurrentPageSelectable}
              disabled={submitting || selectableRecords.length === 0}
              className="btn btn-secondary btn-sm"
            >
              {allPageSelectableChecked ? '取消全选本页' : '全选本页'}
            </button>
            <button
              onClick={toggleAllRetryableGlobal}
              disabled={submitting || allRetryableTotal === 0}
              className="btn btn-secondary btn-sm"
            >
              {globalSelectText}
            </button>
          </div>
        </div>

        {actionError && (
          <div className="flex items-center gap-2 p-3 mb-5 rounded-lg bg-[var(--accent-danger-light)] border border-[var(--accent-danger)]/20">
            <AlertCircle className="w-4 h-4 text-[var(--accent-danger)] flex-shrink-0" />
            <p className="text-[13px] text-[var(--accent-danger)]">{actionError}</p>
          </div>
        )}
        {actionMessage && (
          <div className="flex items-center gap-2 p-3 mb-5 rounded-lg bg-[var(--accent-success-light)] border border-[var(--accent-success)]/20">
            <CheckCircle2 className="w-4 h-4 text-[var(--accent-success)] flex-shrink-0" />
            <p className="text-[13px] text-[var(--accent-success)]">{actionMessage}</p>
          </div>
        )}

        {loading ? (
          <div className="flex flex-col items-center justify-center py-16">
            <Loader2 className="w-8 h-8 animate-spin text-[var(--accent-primary)]" />
            <p className="mt-3 text-[13px] text-[var(--text-tertiary)]">加载中...</p>
          </div>
        ) : records.length === 0 ? (
          <div className="empty-state">
            <Search className="empty-state-icon" />
            <p className="empty-state-title">暂无记录</p>
            <p className="empty-state-desc">投递记录将显示在这里</p>
          </div>
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="table">
                <thead>
                  <tr>
                    <th className="w-10">
                      <input
                        type="checkbox"
                        checked={allPageSelectableChecked}
                        onChange={toggleAllCurrentPageSelectable}
                        disabled={selectableRecords.length === 0}
                        className="checkbox"
                      />
                    </th>
                    <th>职位</th>
                    <th>公司</th>
                    <th>薪资</th>
                    <th>匹配分</th>
                    <th>状态</th>
                    <th>投递时间</th>
                    <th className="w-16">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {records.map((record) => (
                    <tr key={record.id}>
                      <td>
                        <input
                          type="checkbox"
                          checked={selectedIds.includes(record.id)}
                          disabled={!isSelectableRecord(record)}
                          onChange={() => toggleOne(record)}
                          className="checkbox"
                        />
                      </td>
                      <td className="font-medium">{record.job_title}</td>
                      <td>
                        <div className="flex items-center gap-2 text-[var(--text-secondary)]">
                          <Building2 className="w-3.5 h-3.5 text-[var(--text-tertiary)]" />
                          {record.company}
                        </div>
                      </td>
                      <td className="text-[var(--text-secondary)]">{record.salary || '-'}</td>
                      <td>
                        {record.score !== null ? (
                          <div className="flex items-center gap-2">
                            <div className="w-12 h-1.5 rounded-full overflow-hidden" style={{ background: 'var(--border-default)' }}>
                              <div
                                className={clsx(
                                  'h-full rounded-full',
                                  record.score >= 80 ? 'bg-[var(--accent-success)]' :
                                  record.score >= 60 ? 'bg-[var(--accent-primary)]' : 'bg-[var(--accent-danger)]'
                                )}
                                style={{ width: `${record.score}%` }}
                              />
                            </div>
                            <span className="text-[13px] text-[var(--text-secondary)]">{record.score}</span>
                          </div>
                        ) : '-'}
                      </td>
                      <td>{getStatusBadge(record.status)}</td>
                      <td className="text-[var(--text-tertiary)] text-[13px]">
                        {formatDate(record.applied_at)}
                      </td>
                      <td>
                        <button
                          onClick={() => setSelectedRecord(record)}
                          className="btn btn-ghost btn-sm"
                        >
                          <Eye className="w-4 h-4" />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="flex items-center justify-end mt-5 pt-4" style={{ borderTop: '1px solid var(--border-default)' }}>
              <div className="flex items-center gap-1">
                <button
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  disabled={page <= 1}
                  className="btn btn-secondary btn-sm"
                >
                  <ChevronLeft className="w-4 h-4" />
                </button>
                <button
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  disabled={page >= totalPages}
                  className="btn btn-secondary btn-sm"
                >
                  <ChevronRight className="w-4 h-4" />
                </button>
              </div>
            </div>
          </>
        )}
      </div>

      {selectedRecord && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50" onClick={() => setSelectedRecord(null)}>
          <div className="card w-full max-w-lg mx-4 animate-slide-up" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-[16px] font-semibold text-[var(--text-primary)]">投递详情</h3>
              <button onClick={() => setSelectedRecord(null)} className="btn btn-ghost btn-sm">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="space-y-3">
              <div>
                <p className="text-[12px] text-[var(--text-tertiary)]">职位名称</p>
                <p className="text-[14px] text-[var(--text-primary)]">{selectedRecord.job_title}</p>
              </div>
              <div>
                <p className="text-[12px] text-[var(--text-tertiary)]">公司名称</p>
                <p className="text-[14px] text-[var(--text-primary)]">{selectedRecord.company}</p>
              </div>
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <p className="text-[12px] text-[var(--text-tertiary)]">薪资范围</p>
                  <p className="text-[14px] text-[var(--text-primary)]">{selectedRecord.salary || '-'}</p>
                </div>
                <div>
                  <p className="text-[12px] text-[var(--text-tertiary)]">匹配分</p>
                  <p className="text-[14px] text-[var(--text-primary)]">{selectedRecord.score ?? '-'}</p>
                </div>
              </div>
              <div>
                <p className="text-[12px] text-[var(--text-tertiary)]">当前状态</p>
                <div className="mt-1">{getStatusBadge(selectedRecord.status)}</div>
              </div>
              <div>
                <p className="text-[12px] text-[var(--text-tertiary)]">投递时间</p>
                <p className="text-[14px] text-[var(--text-primary)]">{formatDate(selectedRecord.applied_at)}</p>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
