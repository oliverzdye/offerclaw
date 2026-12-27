import type { Stats, TaskProgress } from './types'
import { platforms } from './platforms'

const phaseLabels: Record<string, string> = {
  waiting_boss_login: '等待 BS 登录', waiting_boss_login_blank: '等待 BS 页面显示',
  waiting_boss_return: 'BS 登录已中断',
  waiting_boss_relogin: '等待重新登录', waiting_boss_blank: '等待检查页面',
  idle: '准备就绪', starting: '任务启动中', authenticating: '正在检查登录状态', waiting_login: '等待登录',
  searching: '正在搜索', review_pending: '等待人工确认', applying_approved: '处理已确认事项',
  applying: '正在投递', paused: '任务已暂停', stopped: '任务已停止', completed: '任务已完成',
  interrupted: '任务已中断', running: '任务执行中', waiting_verification: '等待安全验证',
}

export function taskPhase(stats: Stats, available: boolean | null) {
  if (available === null) return '正在更新'
  if (!available) return '连接中断'
  if (stats.boss_check_phase === 'verification') return '等待安全验证'
  if (stats.boss_check_phase === 'blank') return '等待打开 BS 页面'
  if (stats.boss_check_phase) return '等待登录'
  const delivery = deliveryResult(stats)
  if (delivery) return delivery.phase
  if (needsDeliveryCheck(stats)) return '有投递待核实'
  const progress = stats.task_progress
  if (stats.task_phase === 'applying_approved') {
    return progress?.dry_run ? '正在模拟投递' : '正在投递已确认岗位'
  }
  if (stats.task_phase === 'interrupted' && stats.interrupted_task_resumable
      && progress?.stage === 'search' && progress.mode === 'review') return '搜索进度已保留'
  return phaseLabels[stats.task_phase] || '准备就绪'
}

export function needsDeliveryCheck(stats: Stats) {
  return !stats.task_running && stats.unconfirmed_count > 0 && !!stats.delivery_check_id &&
    (stats.task_phase === 'interrupted' || stats.task_phase === 'stopped')
}

export function bossCheckHint(status: unknown) {
  switch (status) {
    case 'profile_busy': return '旧的 BS 专用 Chrome 仍在运行。请仅退出旧的专用窗口后重试，日常 Chrome 无需关闭。'
    case 'blocked': return 'BS 暂时限制访问。请在 BS 查看账号状态，恢复后再试。'
    case 'verification': return 'BS 需要安全验证。请在 BS 手动完成验证后再检查登录。'
    case 'blank': return 'BS 页面未能显示，暂时无法确认登录状态。请等原窗口显示登录结果后再确认。'
    case 'login_required': return '尚未登录 BS。请在原窗口中完成登录后再确认。'
    default: return '暂时无法确认 BS 登录状态，请检查网络和浏览器后重试。'
  }
}

export function bossPagePrompt(phase: string, message: string) {
  const rechecked = message.startsWith('仍未')
  if (phase === 'waiting_boss_relogin') return {
    title: rechecked ? '仍未确认 BS 登录状态' : '请在 BS 窗口确认登录',
    instruction: '请在本次任务的 Chrome 窗口完成登录或安全验证。',
  }
  if (phase === 'waiting_boss_blank') return {
    title: rechecked ? 'BS 页面仍未显示' : 'BS 页面未能显示',
    instruction: '请等待原标签页显示 BS 页面，再核对账号。',
  }
}

const bossReviewHint = '符合条件的岗位会自动加入待确认。勾选并确认后，工作台会逐个发起沟通，发出模板招呼语即算投递成功。'
const bossResumeHint = '将继续真实投递，逐个沟通并发送模板招呼语，不发送简历。待核实的记录不会重复发送。'

export function deliveryResult(stats: Stats) {
  const { last_delivery_counts: counts, current_platform: channel } = stats
  if (!counts || stats.task_running || !['completed', 'review_pending'].includes(stats.task_phase)) return
  const { success, dry_run, failed, skipped, unconfirmed } = counts
  const summary = [
    success && `投递成功 ${success} 个${channel === 'boss' ? '（招呼语已发出）' : ''}`, dry_run && `已模拟 ${dry_run} 个`,
    failed && `失败 ${failed} 个`, skipped && `已跳过 ${skipped} 个`, unconfirmed && `待核实 ${unconfirmed} 个`,
  ].filter(Boolean).join('，')
  if (!summary) return
  const [status, action] = unconfirmed ? ['unconfirmed', '核实投递记录']
    : failed ? ['failed', '查看失败原因'] : skipped ? ['skipped', '查看跳过原因']
    : dry_run ? ['dry_run', '查看模拟记录'] : ['success', '查看成功记录']
  const phase = unconfirmed ? '有投递待核实' : failed ? '有岗位投递失败' : '本轮投递已结束'
  return { phase, summary, action, href: '/history?platform=' + platforms[channel] + '&status=' + status }
}

export function bossProgress(progress: TaskProgress, resuming: boolean) {
  const { stage, mode, dry_run, keyword, page, total_pages, completed_pages, saved_count, remaining } = progress
  const label = dry_run ? '模拟运行' : mode === 'review' ? '人工确认' : mode === 'approved' ? '真实投递' : '直接投递'
  const effect = dry_run ? '本轮仅模拟，不会发送消息或简历。'
    : mode === 'review' ? resuming ? '符合条件的岗位会自动加入待确认，确认前不会自动投递。' : bossReviewHint
    : resuming ? bossResumeHint
    : '搜索结束后，将向匹配的岗位发送模板招呼语，不发送简历。'
  const currentPage = `「${keyword}」第 ${page} 页`
  const position = stage === 'delivery' ? `还有 ${remaining} 个岗位待处理`
    : completed_pages >= total_pages ? '搜索已完成'
    : resuming ? `从${currentPage}继续` : currentPage
  const countLabel = mode === 'review' && !resuming ? `本轮已加入待确认 ${saved_count} 个岗位` : `已保存 ${saved_count} 个岗位`
  const counts = stage === 'search' ? `已完成 ${completed_pages} / ${total_pages} 页，${countLabel}` : ''
  return {label, position, counts, effect}
}

// Only build links to a known city. An unknown city must never silently select Beijing.
const bossCities = new Map([
  ['北京','101010100'], ['上海','101020100'], ['天津','101030100'], ['重庆','101040100'],
  ['深圳','101280600'], ['广州','101280100'], ['杭州','101210100'], ['成都','101270100'],
  ['南京','101230100'], ['苏州','101230400'], ['武汉','101200100'], ['西安','101110100'],
  ['长沙','101250100'], ['郑州','101180100'],
])
export function bossListing(keyword: string | undefined, cityName: string | undefined, page: number) {
  const city = bossCities.get(cityName?.trim().replace(/市$/, '') ?? '')
  const query = keyword?.trim()
  if (!query || !city || !Number.isSafeInteger(page) || page < 1) return null
  const params = new URLSearchParams({query, city, page:String(page)})
  return 'https://www.zhipin.com/web/geek/jobs?' + params
}
