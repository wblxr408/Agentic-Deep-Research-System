import { useSyncExternalStore } from 'react'
import { systemMessages } from './locales/system'

export type Locale = 'zh' | 'en'

const key = 'deepintel.appearance.v2'
let language: Locale = (() => {
  try {
    const v2 = localStorage.getItem(key)
    if (v2) return JSON.parse(v2).language === 'en' ? 'en' : 'zh'
    return JSON.parse(localStorage.getItem('deepintel.appearance.v1') || '{}').language === 'en' ? 'en' : 'zh'
  } catch {
    return 'zh'
  }
})()

// PRF-26: Lazy-load the ~357 KB English dictionary modules ONLY when 'en' is active or requested.
// Default 'zh' renders directly from inline Chinese source keys with 0 KB English bundle cost.
let english: Record<string, string> = {}
let englishLoaded = false
let englishLoadPromise: Promise<void> | null = null
let reverse: Map<string, string> | undefined

interface LocaleSnapshot {
  language: Locale
  version: number
}

let snapshot: LocaleSnapshot = { language, version: 0 }
const listeners = new Set<() => void>()

function emitSnapshot() {
  snapshot = { language, version: snapshot.version + 1 }
  for (const notify of listeners) notify()
}

export function preloadEnglishLocale(): Promise<void> {
  if (englishLoaded) return Promise.resolve()
  if (englishLoadPromise) return englishLoadPromise
  englishLoadPromise = Promise.all([
    import('./locales/layout'),
    import('./locales/skillVersions'),
    import('./locales/skillStages'),
    import('./locales/questionQuality'),
    import('./locales/budgetAllocation'),
    import('./locales/accountRecovery'),
    import('./locales/collaboration'),
    import('./locales/sourceSync'),
    import('./locales/sourceCdc'),
    import('./locales/documentProcessing'),
    import('./locales/researchJudgments'),
    import('./locales/modelProfiles'),
    import('./locales/researchBudgets'),
    import('./locales/researchFlow'),
    import('./locales/adminAnalytics'),
    import('./locales/en'),
    import('./locales/workspaceV2'),
  ])
    .then(([
      { layoutEnglish },
      { skillVersionsEnglish },
      { skillStagesEnglish },
      { questionQualityEnglish },
      { budgetAllocationEnglish },
      { accountRecoveryEnglish },
      { collaborationEnglish },
      { sourceSyncEnglish },
      { sourceCdcEnglish },
      { documentProcessingEnglish },
      { researchJudgmentsEnglish },
      { modelProfilesEnglish },
      { researchBudgetsEnglish },
      { researchFlowEnglish },
      { adminAnalyticsEnglish },
      { english: baseEnglish },
      { workspaceV2English },
    ]) => {
      english = {
        ...layoutEnglish,
        ...skillVersionsEnglish,
        ...skillStagesEnglish,
        ...questionQualityEnglish,
        ...budgetAllocationEnglish,
        ...accountRecoveryEnglish,
        ...collaborationEnglish,
        ...sourceSyncEnglish,
        ...sourceCdcEnglish,
        ...documentProcessingEnglish,
        ...researchJudgmentsEnglish,
        ...modelProfilesEnglish,
        ...researchBudgetsEnglish,
        ...researchFlowEnglish,
        ...adminAnalyticsEnglish,
        ...baseEnglish,
        ...workspaceV2English,
      }
      englishLoaded = true
      reverse = undefined
      emitSnapshot()
    })
    .catch(() => {
      englishLoadPromise = null
    })
  return englishLoadPromise
}

if (language === 'en') {
  void preloadEnglishLocale()
}

export function setLocale(next: Locale) {
  const changed = next !== language
  language = next
  if (next === 'en' && !englishLoaded) {
    void preloadEnglishLocale()
  }
  if (changed) {
    emitSnapshot()
  }
}

function subscribe(notify: () => void) {
  listeners.add(notify)
  return () => {
    listeners.delete(notify)
  }
}

export function useLocale(): Locale {
  return useSyncExternalStore(subscribe, () => snapshot, () => snapshot).language
}

export const joinLabels = (values: readonly string[]) => values.join(language === 'en' ? ', ' : '、')
export const localeCode = () => (language === 'en' ? 'en-US' : 'zh-CN')

const renderedMessages = new Map<string, { source: string; values: unknown[] }>()
const singular: Record<string, string> = {
  sources: 'source',
  actions: 'action',
  subjects: 'subject',
  methods: 'method',
  skills: 'skill',
  items: 'item',
  records: 'record',
  versions: 'version',
  steps: 'step',
  pages: 'page',
  users: 'user',
  documents: 'document',
  columns: 'column',
  sections: 'section',
  components: 'component',
}

export function t(source: string, ...values: unknown[]): string {
  let message = language === 'en' ? (english[source] ?? source) : source
  if (language === 'en' && Number(values[0]) === 1) {
    message = message.replace(
      /^((?:[A-Za-z]+\s+){0,4}\{0\}\s+)(sources|actions|subjects|methods|skills|items|records|versions|steps|pages|users|documents|columns|sections|components)\b/,
      (_all, prefix, noun) => prefix + singular[noun]
    )
  }
  const result = message.replace(/\{(\d+)\}/g, (_, index: string) => String(values[Number(index)] ?? ''))
  // Remember message arguments, never reinterpret source names or report content.
  if (values.length && source !== result) {
    if (renderedMessages.size >= 1500) renderedMessages.delete(renderedMessages.keys().next().value!)
    renderedMessages.set(result, { source, values })
  }
  return result
}

const proxyCache = new WeakMap<object, object>()
/** Only source-owned UI definitions enter this function; API records never do. */
export function uiDefinition<T>(definition: T): T {
  if (!definition || typeof definition !== 'object') return definition
  const old = proxyCache.get(definition as object)
  if (old) return old as T
  const proxy = new Proxy(definition as object, {
    get(target, property, receiver) {
      const value = Reflect.get(target, property, receiver)
      return typeof value === 'string' ? t(value) : value && typeof value === 'object' ? uiDefinition(value) : value
    },
  })
  proxyCache.set(definition as object, proxy)
  return proxy as T
}

const transportMessages: Record<string, string> = {
  'Failed to fetch': '网络连接失败，请重试。',
  'NetworkError when attempting to fetch resource.': '网络连接失败，请重试。',
  'Network request failed': '网络连接失败，请重试。',
}

function getReverseMap(): Map<string, string> {
  if (!reverse) {
    reverse = new Map(Object.entries(english).map(([source, target]) => [target, source]))
  }
  return reverse
}

/** Re-render system feedback created before a language switch. Not for API/user content. */
export function uiMessage<T>(message: T): T {
  if (typeof message !== 'string') return message
  if (transportMessages[message]) return t(transportMessages[message]) as T
  const saved = renderedMessages.get(message)
  if (saved) return t(saved.source, ...saved.values) as T
  if (Object.prototype.hasOwnProperty.call(english, message)) return t(message) as T
  const source = getReverseMap().get(message)
  return (source ? t(source) : message) as T
}

/** Stable source wording for legacy error classification; never display it directly. */
export function messageSource(message: string): string {
  const saved = renderedMessages.get(message)
  if (saved) return saved.source.replace(/\{(\d+)\}/g, (_, index: string) => String(saved.values[Number(index)] ?? ''))
  return getReverseMap().get(message) ?? message
}

const systemSet = new Set(systemMessages)
const systemPatterns = systemMessages
  .filter((source) => source.includes('{0}'))
  .map((source) => ({
    source,
    pattern: new RegExp(
      '^' +
        source
          .split(/(\{\d+\})/)
          .map((part) => (/^\{\d+\}$/.test(part) ? '(.*?)' : part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
          .join('') +
        '$',
      's'
    ),
  }))

/** Only trusted diagnostic wording is localized; arbitrary report/error text is retained. */
export function systemMessage(message: string, blockers: string[] = []): string {
  if (blockers.length) {
    const suffix = ' ' + blockers.join('；') + '，需要你决定新的范围或额度。'
    if (message.endsWith(suffix)) {
      return (
        systemMessage(message.slice(0, -suffix.length)) +
        ' ' +
        t('{0}，需要你决定新的范围或额度。', blockers.map((value) => systemMessage(value)).join(language === 'en' ? '; ' : '；'))
      )
    }
  }
  if (systemSet.has(message)) return t(message)
  if (message.length <= 512) {
    for (const { source, pattern } of systemPatterns) {
      const match = pattern.exec(message)
      if (match) return t(source, ...match.slice(1).map((value) => (systemSet.has(value) ? t(value) : value)))
    }
  }
  return message
}
