import { useEffect, useState } from 'react'
import { TrendingUp, CheckCircle, XCircle, Send } from 'lucide-react'
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts'
import clsx from 'clsx'
import { useStats } from '../../contexts/StatsContext'
import { DailyChartItem, ApplyRecord, PaginatedResponse } from '../../types'

export default function AnalyticsDashboard() {
  const { stats } = useStats()
  const [dailyData, setDailyData] = useState<DailyChartItem[]>([])
  const [failedSamples, setFailedSamples] = useState<ApplyRecord[]>([])

  useEffect(() => {
    fetchDailyChart()
    fetchFailedSamples()
  }, [])

  const fetchDailyChart = async () => {
    try {
      const res = await fetch(import.meta.env.BASE_URL + 'api/charts/daily?days=7')
      const data = await res.json()
      setDailyData(data)
    } catch (error) {
      console.error('Failed to fetch daily chart:', error)
    }
  }

  const fetchFailedSamples = async () => {
    try {
      const res = await fetch(import.meta.env.BASE_URL + 'api/records?page=1&page_size=5&status=failed')
      const data: PaginatedResponse<ApplyRecord> = await res.json()
      setFailedSamples(data.records || [])
    } catch (error) {
      console.error('Failed to fetch failed records:', error)
    }
  }

  const statCards = [
    { label: '今日投递', value: stats.today_applied, icon: Send, tone: 'bg-sky-100 text-sky-700' },
    { label: '累计投递', value: stats.total_applied, icon: TrendingUp, tone: 'bg-teal-100 text-teal-700' },
    { label: '成功数', value: stats.success_count, icon: CheckCircle, tone: 'bg-emerald-100 text-emerald-700' },
    { label: '失败数', value: stats.failed_count, icon: XCircle, tone: 'bg-rose-100 text-rose-700' },
  ]

  const formatDateLabel = (dateStr: string) => {
    const [year, month, day] = dateStr.split('-')
    if (!year || !month || !day) return dateStr
    return `${month}/${day}`
  }

  return (
    <div className="space-y-6">
      <section className="rounded-2xl border border-slate-200 bg-gradient-to-br from-white via-slate-50 to-cyan-50 px-5 py-5 md:px-6">
        <h2 className="text-2xl font-bold text-slate-900">仪表盘</h2>
        <p className="mt-1 text-sm text-slate-600">查看近 7 天投递趋势和公司分布分析。</p>
      </section>

      <section className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {statCards.map((stat) => (
          <div key={stat.label} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
            <div className="flex items-center justify-between">
              <div>
                <p className="text-xs font-medium tracking-wide text-slate-500">{stat.label}</p>
                <p className="mt-1 text-2xl font-bold text-slate-900">{stat.value}</p>
              </div>
              <div className={clsx('rounded-lg p-2.5', stat.tone)}>
                <stat.icon className="h-5 w-5" />
              </div>
            </div>
          </div>
        ))}
      </section>

      <section className="grid grid-cols-1 gap-6 xl:grid-cols-2">
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <h3 className="mb-4 text-lg font-semibold text-slate-900">近7天投递趋势</h3>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={dailyData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="date" tick={{ fontSize: 12 }} tickFormatter={formatDateLabel} />
                <YAxis allowDecimals={false} tick={{ fontSize: 12 }} />
                <Tooltip />
                <Bar dataKey="count" fill="#06b6d4" radius={[6, 6, 0, 0]} barSize={24} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <h3 className="mb-4 text-lg font-semibold text-slate-900">最近失败样本（Top 5）</h3>
          <div className="space-y-3">
            {failedSamples.length === 0 ? (
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm text-slate-500">暂无失败记录</div>
            ) : (
              failedSamples.map((item) => (
                <div key={item.id} className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                  <div className="text-sm font-semibold text-slate-900">{item.job_title} · {item.company}</div>
                  <div className="mt-1 text-xs text-slate-600">
                    原因: {item.error_message || item.message || '无详细失败原因'}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </section>
    </div>
  )
}
