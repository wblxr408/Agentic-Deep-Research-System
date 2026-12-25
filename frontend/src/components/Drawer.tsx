import { useEffect, useRef } from 'react'
import type { ReactNode } from 'react'
import { Icon } from './Interface'
import { t, useLocale } from '../i18n'

export function Drawer({
  open,
  onClose,
  side = 'right',
  title,
  subtitle,
  className = '',
  children,
}: {
  open: boolean
  onClose: () => void
  side?: 'left' | 'right'
  title: string
  subtitle?: string
  className?: string
  children: ReactNode
}) {
  useLocale()
  const panelRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const previous = document.activeElement as HTMLElement | null
    panelRef.current?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation()
        onClose()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      if (previous?.isConnected) previous.focus()
    }
  }, [open, onClose])

  if (!open) return null

  return (
    <div
      className={`drawer-backdrop drawer-backdrop--${side}`}
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <aside
        ref={panelRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={`drawer-panel drawer-panel--${side} ${className}`.trim()}
      >
        <div className="drawer-header">
          <div className="drawer-header-copy">
            <h2>{title}</h2>
            {subtitle && <p>{subtitle}</p>}
          </div>
          <button
            type="button"
            className="icon-button"
            aria-label={t('关闭窗口')}
            onClick={onClose}
          >
            <Icon name="close" size={17} />
          </button>
        </div>
        <div className="drawer-body">{children}</div>
      </aside>
    </div>
  )
}
