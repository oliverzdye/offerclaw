import type { TaskConfig } from './types'

type Platform = TaskConfig['platform']

// Public labels are also used in shareable filter URLs. API keys stay unchanged.
export const platforms = { boss: 'BS', liepin: 'LP' } as const satisfies Record<Platform, string>
export const bossLoginRequired = '请先在专用 Chrome 完成 BS 登录并确认，再继续任务。'
export const bossFallbackGreeting = '您好，我对这个职位很感兴趣。'
export const bossGreetingRule = '有自定义模板时，按已确认的内容发送。否则优先发送 BS「常用语」第一条，弹窗无常用语时使用备用模板。'

export function usesBossCommonGreeting(message?: string | null) {
  const value = message?.trim()
  return !value || value === bossFallbackGreeting || value === '您好，我对这个职位很感兴趣，欢迎查看我的附件简历。'
}

export const platformOptions: { value: Platform; label: string }[] = [
  { value: 'liepin', label: platforms.liepin },
  { value: 'boss', label: platforms.boss },
]

export function platformKey(value: string | null): Platform | '' {
  return platformOptions.find(option =>
    option.value === value?.toLowerCase() || option.label === value?.toUpperCase()
  )?.value ?? ''
}

// Older sessions may still return full names in task notices and log snapshots.
export function platformText(text: string) {
  return text.replace(/猎聘|\bliepin\b/gi, platforms.liepin)
    .replace(/\bboss\b(?:\s*直聘)?/gi, platforms.boss)
    .replace(/([\u3400-\u9fff])(LP|BS)\b/g, '$1 $2')
    .replace(/\b(LP|BS)(?=[\u3400-\u9fff])/g, '$1 ')
}
