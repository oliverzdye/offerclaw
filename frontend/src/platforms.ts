import type { TaskConfig } from './types'

type Platform = TaskConfig['platform']

// Public labels are also used in shareable filter URLs. API keys stay unchanged.
export const platforms = { boss: 'BS', liepin: 'LP' } as const satisfies Record<Platform, string>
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
