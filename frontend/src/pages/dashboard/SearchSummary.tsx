import { Link } from 'react-router-dom'
import { AlertCircle, ArrowRight, Check, ChevronDown, SlidersHorizontal } from 'lucide-react'
import { cloud, parseList, type AppConfig, type Limits, type Preset } from '../config/model'

export function settingsUrl(tab: 'apply' | 'filter', preset?: string) {
  const params = new URLSearchParams({ tab })
  if (preset) params.set('preset', preset)
  return '/config?' + params
}

function monthlySalary({ min, max }: Limits) {
  if (min && max) return `月薪 ${min}–${max}K`
  if (min) return `月薪 ≥ ${min}K`
  if (max) return `月薪 ≤ ${max}K`
  return '月薪不限'
}

export function SearchSummary({ config, plan }: { config: AppConfig; plan: Preset }) {
  const { filter, apply } = config
  const tooHigh = !cloud && !apply.resume_file && apply.min_score > 75
  const fields = [
    ['搜索关键词', parseList(plan.keywords)],
    ['核心关键词', filter.keywords.required],
    ['优先关键词', filter.keywords.preferred],
    ['排除关键词', filter.keywords.exclude],
    ['排除公司', filter.blacklist?.companies],
    ['排除职位', filter.blacklist?.titles],
  ] as const
  return <>
    {tooHigh && <div className="launch-warning" role="status">
      <AlertCircle size={16}/><span>未上传简历时初评最高 75 分，达不到当前的 {apply.min_score} 分。</span>
      <Link to={settingsUrl('apply', plan.id)}>上传简历或调低分数<ArrowRight size={14}/></Link>
    </div>}
    <details className="search-summary">
      <summary>
        <SlidersHorizontal size={15}/><strong>搜索条件</strong>
        <span>{monthlySalary(filter.salary_range)} · 最低 {apply.min_score} 分</span><ChevronDown size={16}/>
      </summary>
      <dl>
        <div><dt>搜索方案</dt><dd>{plan.name} · {plan.city_name}</dd></div>
        {fields.map(([label, values]) => values?.length > 0 &&
          <div key={label}><dt>{label}</dt><dd>{values.join('、')}</dd></div>)}
      </dl>
      <div className="summary-actions">
        <Link to={settingsUrl('filter', plan.id)}>调整筛选规则<ArrowRight size={14}/></Link>
        <Link to={settingsUrl('apply', plan.id)}>调整投递配置<ArrowRight size={14}/></Link>
      </div>
    </details>
  </>
}

export function FirstSteps({ ready, review, dry }: { ready: boolean; review: boolean; dry: boolean }) {
  const stages = [
    ['添加方案', ready ? '搜索方案已就绪，可在系统配置中修改。' : '填写职位和城市，关键词默认使用职位名称。'],
    ['开始搜索', review ? '核对方案和渠道。匹配结果会进入待确认。' : '核对方案和渠道，确认后开始搜索。'],
    [review ? '确认结果' : '查看结果', dry ? '模拟模式不会发送消息或简历。' :
      review ? '选择合适的职位，确认后才会联系对方。' : '匹配后将直接联系对方，可在历史记录查看结果。'],
  ]
  if (cloud) return null
  return <section className="card first-steps" aria-label="首次使用">
    <ol>{stages.map(([title, detail], i) =>
      <li key={title} aria-current={i === Number(ready) ? 'step' : undefined}>
        <span>{i === 0 && ready ? <Check size={15} aria-label="已完成"/> : i + 1}</span>
        <div><h2>{title}</h2><p>{detail}</p></div>
      </li>
    )}</ol>
  </section>
}
