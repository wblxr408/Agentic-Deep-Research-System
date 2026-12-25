import { uiDefinition, useLocale, t, setLocale } from '../i18n'
import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'

export const palettes = uiDefinition([
  { id: 'paper-moss', name: '纸白 · 墨石', color: '#1c1e24' },
  { id: 'ink-teal', name: '夜曜 · 暖玉', color: '#d8d0c2' },
  { id: 'warm-ochre', name: '暖石 · 赭陶', color: '#9c5527' },
  { id: 'mist-indigo', name: '雾白 · 靛蓝', color: '#4353c9' },
] as const)

export type Theme = (typeof palettes)[number]['id']
type Language = 'zh' | 'en'
export type FontScale = 'compact' | 'normal' | 'large'

interface Preference {
  theme: Theme
  language: Language
  developerMode: boolean
  fontScale: FontScale
}

const STORAGE_KEY = 'deepintel.appearance.v2'

function readPreference(): Preference {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    const value = raw ? JSON.parse(raw) : null
    const legacy = !raw ? JSON.parse(localStorage.getItem('deepintel.appearance.v1') || '{}') : null
    const language: Language = (value?.language ?? legacy?.language) === 'en' ? 'en' : 'zh'
    // Migrate retired finmain-cobalt cleanly onto paper-moss
    const rawTheme = value?.theme
    const theme: Theme = palettes.some((p) => p.id === rawTheme) ? rawTheme : 'paper-moss'
    const developerMode = Boolean(value?.developerMode === true)
    const fontScale: FontScale =
      value?.fontScale === 'compact' || value?.fontScale === 'large' ? value.fontScale : 'normal'
    return { theme, language, developerMode, fontScale }
  } catch {
    return { theme: 'paper-moss', language: 'zh', developerMode: false, fontScale: 'normal' }
  }
}

const AppearanceContext = createContext({
  ...readPreference(),
  setTheme: (_theme: Theme) => {},
  setLanguage: (_language: Language) => {},
  setDeveloperMode: (_enabled: boolean) => {},
  setFontScale: (_scale: FontScale) => {},
})

export function AppearanceProvider({ children }: { children: ReactNode }) {
  useLocale()
  const [preference, setPreference] = useState<Preference>(readPreference)

  useLayoutEffect(() => setLocale(preference.language), [preference.language])

  useEffect(() => {
    const root = document.documentElement
    const themeChanged = root.dataset.theme && root.dataset.theme !== preference.theme
    if (themeChanged) root.classList.add('theme-switching')
    root.dataset.theme = preference.theme
    root.dataset.fontScale = preference.fontScale
    root.lang = preference.language === 'zh' ? 'zh-CN' : 'en'
    if (themeChanged) {
      void window.getComputedStyle(root).backgroundColor
      window.requestAnimationFrame(() => root.classList.remove('theme-switching'))
    }
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(preference))
    } catch {
      /* Theme remains usable without storage. */
    }
  }, [preference])

  useEffect(() => {
    const synchronize = (event: StorageEvent) => {
      if (event.key === STORAGE_KEY) setPreference(readPreference())
    }
    window.addEventListener('storage', synchronize)
    return () => window.removeEventListener('storage', synchronize)
  }, [])

  return (
    <AppearanceContext.Provider
      value={{
        ...preference,
        setTheme: (theme) => setPreference((current) => ({ ...current, theme })),
        setLanguage: (language) => setPreference((current) => ({ ...current, language })),
        setDeveloperMode: (developerMode) => setPreference((current) => ({ ...current, developerMode })),
        setFontScale: (fontScale) => setPreference((current) => ({ ...current, fontScale })),
      }}
    >
      {children}
    </AppearanceContext.Provider>
  )
}

export const useAppearance = () => useContext(AppearanceContext)

export function AppearanceControls() {
  useLocale()
  const {
    theme,
    language,
    developerMode,
    fontScale,
    setTheme,
    setLanguage,
    setDeveloperMode,
    setFontScale,
  } = useAppearance()
  const [open, setOpen] = useState(false)
  const wrapRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  const activePalette = palettes.find((item) => item.id === theme) || palettes[0]

  return (
    <div className="appearance-controls">
      <div className="palette-menu" ref={wrapRef}>
        <button
          type="button"
          className="palette-trigger"
          aria-label={t('切换配色与显示选项')}
          aria-expanded={open}
          aria-haspopup="menu"
          onClick={() => setOpen((current) => !current)}
        >
          <span className="palette-glyph" style={{ background: activePalette.color }} />
          <span className="palette-label">{t('外观')}</span>
        </button>
        {open && (
          <div
            className="palette-options"
            role="menu"
            aria-label={t('外观与检视设置')}
            onMouseDown={(event) => event.stopPropagation()}
          >
            <div className="palette-section-title">{t('界面配色')}</div>
            {palettes.map((item) => (
              <button
                type="button"
                key={item.id}
                className="palette-choice"
                aria-label={item.name}
                aria-pressed={theme === item.id}
                onClick={() => {
                  setTheme(item.id)
                  setOpen(false)
                }}
              >
                <span className="palette-swatch" style={{ background: item.color }} />
                <span>{item.name}</span>
                <span>{theme === item.id ? '✓' : ''}</span>
              </button>
            ))}
            <div className="palette-divider" />
            <div className="palette-section-title">{t('字号大小')}</div>
            <div className="palette-font-scale" role="group" aria-label={t('字号大小')}>
              {(
                [
                  ['compact', t('紧凑')],
                  ['normal', t('标准')],
                  ['large', t('偏大')],
                ] as const
              ).map(([scaleId, label]) => (
                <button
                  key={scaleId}
                  type="button"
                  aria-pressed={fontScale === scaleId}
                  onClick={() => setFontScale(scaleId)}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="palette-divider" />
            <div className="palette-section-title">{t('高级视图')}</div>
            <button
              type="button"
              className="palette-dev-row"
              role="switch"
              aria-checked={developerMode}
              onClick={() => setDeveloperMode(!developerMode)}
            >
              <span className="palette-dev-copy">
                <strong>{t('工程检视模式')}</strong>
                <small>{t('显示分块、索引、原始流与评测明细')}</small>
              </span>
              <span className={`toggle-pill ${developerMode ? 'is-on' : ''}`} aria-hidden="true" />
            </button>
          </div>
        )}
      </div>
      <button
        className="language-switch"
        type="button"
        onClick={() => setLanguage(language === 'zh' ? 'en' : 'zh')}
        aria-label={language === 'zh' ? t('切换到英文') : 'Switch to Chinese'}
      >
        {language === 'zh' ? 'EN' : '中文'}
      </button>
    </div>
  )
}
