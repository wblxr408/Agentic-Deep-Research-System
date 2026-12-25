import { createContext, useCallback, useContext, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { Icon } from './Interface'
import { t, useLocale } from '../i18n'

export type ToastTone = 'info' | 'success' | 'warning' | 'error'

interface ToastItem {
  id: number
  message: string
  tone: ToastTone
}

interface ToastContextValue {
  notify: (message: string, tone?: ToastTone, durationMs?: number) => void
  dismiss: (id: number) => void
}

const ToastContext = createContext<ToastContextValue>({
  notify: () => {},
  dismiss: () => {},
})

let nextToastId = 1

export function ToastProvider({ children }: { children: ReactNode }) {
  useLocale()
  const [items, setItems] = useState<ToastItem[]>([])

  const dismiss = useCallback((id: number) => {
    setItems((current) => current.filter((item) => item.id !== id))
  }, [])

  const notify = useCallback(
    (message: string, tone: ToastTone = 'info', durationMs = 3600) => {
      const id = nextToastId++
      setItems((current) => [...current.slice(-3), { id, message, tone }])
      if (durationMs > 0) {
        window.setTimeout(() => dismiss(id), durationMs)
      }
    },
    [dismiss]
  )

  const value = useMemo(() => ({ notify, dismiss }), [notify, dismiss])

  return (
    <ToastContext.Provider value={value}>
      {children}
      {items.length > 0 && (
        <div className="toast-viewport" role="status" aria-live="polite">
          {items.map((item) => (
            <div key={item.id} className="toast-item" data-tone={item.tone}>
              <span className="toast-icon">
                <Icon
                  name={
                    item.tone === 'success'
                      ? 'check'
                      : item.tone === 'error' || item.tone === 'warning'
                        ? 'alert'
                        : 'sparkles'
                  }
                  size={16}
                />
              </span>
              <div className="toast-body">{item.message}</div>
              <button
                type="button"
                className="toast-close"
                aria-label={t('关闭提示')}
                onClick={() => dismiss(item.id)}
              >
                <Icon name="close" size={14} />
              </button>
            </div>
          ))}
        </div>
      )}
    </ToastContext.Provider>
  )
}

export const useToast = () => useContext(ToastContext)
