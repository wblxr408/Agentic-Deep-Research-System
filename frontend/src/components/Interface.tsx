import { useLocale, uiDefinition, t } from '../i18n'
import { useEffect, useRef } from 'react'
import type { ReactNode } from 'react'

export function Icon({ name, size = 18 }: { name: string; size?: number }) {
  const paths: Record<string, ReactNode> = {
    search: <><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 5 5" /></>,
    arrow: <path d="M4 12h16m-6-6 6 6-6 6" />,
    back: <path d="M20 12H4m6-6-6 6 6 6" />,
    book: <><path d="M12 5v16M3 3l9 2 9-2v16l-9 2-9-2z" /><path d="m6 8 3 1m6 0 3-1" /></>,
    layers: <><path d="m12 3 10 6-10 6L2 9zM2 14l10 6 10-6M2 18l10 6 10-6" /></>,
    settings: <><path d="M4 6h16M4 12h16M4 18h16" /><path d="M8 3v6m8 0v6m-6 0v6" /></>,
    close: <path d="m6 6 12 12M18 6 6 18" />,
    chevron: <path d="m6 9 6 6 6-6" />,
    plus: <path d="M12 4v16M4 12h16" />,
    minus: <path d="M4 12h16" />,
    fit: <><path d="M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5" /><rect x="8" y="8" width="8" height="8" rx="1" /></>,
    target: <><circle cx="12" cy="12" r="7" /><circle cx="12" cy="12" r="2" /><path d="M12 1v4m0 14v4M1 12h4m14 0h4" /></>,
    play: <path d="m8 4 12 8-12 8z" />,
    pause: <path d="M8 4v16M16 4v16" />,
    step: <><path d="m5 5 10 7-10 7zM19 5v14" /></>,
    refresh: <><path d="M20 11a8 8 0 0 0-14.9-4M4 4v4h4" /><path d="M4 13a8 8 0 0 0 14.9 4M20 20v-4h-4" /></>,
    history: <><path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 3v5h5" /><path d="M12 7v5l3 2" /></>,
    clock: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>,
    copy: <><rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" /></>,
    trash: <><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v3" /></>,
    edit: <><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" /></>,
    eye: <><path d="M2 12s3.8-6.5 10-6.5S22 12 22 12s-3.8 6.5-10 6.5S2 12 2 12Z" /><circle cx="12" cy="12" r="2.8" /></>,
    eyeOff: <><path d="m3 3 18 18" /><path d="M10.6 10.6a2.5 2.5 0 0 0 3.4 3.4" /><path d="M9.4 5.7A10.7 10.7 0 0 1 12 5.5c6.2 0 10 6.5 10 6.5a18 18 0 0 1-3.2 3.9" /><path d="M6.2 6.8A18.3 18.3 0 0 0 2 12s3.8 6.5 10 6.5a10.4 10.4 0 0 0 3.7-.7" /></>,
    command: <path d="M18 3a3 3 0 0 0-3 3v12a3 3 0 0 0 3 3 3 3 0 0 0 3-3 3 3 0 0 0-3-3H6a3 3 0 0 0-3 3 3 3 0 0 0 3 3 3 3 0 0 0 3-3V6a3 3 0 0 0-3-3 3 3 0 0 0-3 3 3 3 0 0 0 3 3h12a3 3 0 0 0 3-3 3 3 0 0 0-3-3Z" />,
    shield: <><path d="M12 3 4 6v6c0 5 3.4 8.5 8 10 4.6-1.5 8-5 8-10V6z" /><path d="m9 12 2 2 4-4" /></>,
    key: <><circle cx="8" cy="15" r="4" /><path d="m11 12 9-9m-3 3 2 2m-4 0 2 2" /></>,
    terminal: <><path d="m4 17 6-5-6-5M12 19h8" /></>,
    logOut: <><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" /><path d="m16 17 5-5-5-5M21 12H9" /></>,
    user: <><circle cx="12" cy="8" r="4" /><path d="M5 20a7 7 0 0 1 14 0" /></>,
    panelLeft: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16" /></>,
    panelRight: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M15 4v16" /></>,
    alert: <><path d="M12 9v4m0 4h.01" /><path d="M10.3 3.9 2.4 18a2 2 0 0 0 1.7 3h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z" /></>,
    sparkles: <><path d="m12 3 1.7 4.3L18 9l-4.3 1.7L12 15l-1.7-4.3L6 9l4.3-1.7Z" /><path d="m19 15 .8 2 .2.2 2 .8-2 .8-.2.2-.8 2-.8-2-.2-.2-2-.8 2-.8.2-.2Z" /></>,
    zap: <path d="M13 2 4 14h7l-1 8 9-12h-7z" />,
    folder: <path d="M3 6a2 2 0 0 1 2-2h4.6l2 2H19a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" />,
    upload: <><path d="M12 16V4m-5 5 5-5 5 5M4 16v4h16v-4" /></>,
    more: <><circle cx="6" cy="12" r="1.4" /><circle cx="12" cy="12" r="1.4" /><circle cx="18" cy="12" r="1.4" /></>,
    network: <><circle cx="12" cy="12" r="3" /><circle cx="4" cy="4" r="2" /><circle cx="20" cy="5" r="2" /><circle cx="6" cy="21" r="2" /><path d="m6 6 4 4m5 0 4-4m-8 9-4 4" /></>,
    source: <><rect x="5" y="3" width="14" height="18" rx="2" /><path d="M9 8h6m-6 4h6m-6 4h3" /></>,
    database: <><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0" /></>,
    chart: <><path d="M4 3v17h17M8 15l4-5 4 2 5-7" /></>,
    download: <><path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5" /></>,
    external: <><path d="M14 3h7v7m0-7-11 11M10 5H4v16h16v-6" /></>,
    check: <path d="m5 12 4 4L20 5" />,
  }
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {paths[name] || paths.source}
    </svg>
  )
}

export function TraceLoader() {
  useLocale()
  return (
    <svg className="trace-loader" width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
      <rect className="trace-loader-track" x="3" y="3" width="18" height="18" rx="6" fill="none" stroke="currentColor" strokeWidth="1.6" />
      <rect className="trace-loader-dash" x="3" y="3" width="18" height="18" rx="6" pathLength="100" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  )
}

export const statusLabels: Record<string, string> = uiDefinition({
  pending: '等待',
  waiting: '等待',
  running: '进行中',
  started: '进行中',
  done: '完成',
  completed: '完成',
  success: '完成',
  partial: '部分完成',
  paused: '已暂停',
  failed: '失败',
  error: '失败',
  canceled: '已取消',
  skipped: '跳过',
  unknown: '未记录',
  pending_confirmation: '待确认',
  awaiting_approval: '待审批',
})

export function StatusPill({ status, label }: { status: string; label?: string }) {
  useLocale()
  return (
    <span className="state-pill" data-status={status}>
      {status === 'running' && <TraceLoader />}
      <span>{label || statusLabels[status] || status}</span>
    </span>
  )
}

export function PageSkeleton() {
  return (
    <div className="page-skeleton" aria-busy="true">
      <div className="skeleton-block" style={{ height: 34, width: '38%' }} />
      <div className="skeleton-block" style={{ height: 120, width: '100%' }} />
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12 }}>
        <div className="skeleton-block" style={{ height: 110 }} />
        <div className="skeleton-block" style={{ height: 110 }} />
        <div className="skeleton-block" style={{ height: 110 }} />
      </div>
    </div>
  )
}

export function Modal({
  open,
  onClose,
  title,
  children,
  wide = false,
}: {
  open: boolean
  onClose: () => void
  title: string
  children: ReactNode
  wide?: boolean
}) {
  useLocale()
  const ref = useRef<HTMLDialogElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    if (!open || !ref.current) return
    const node = ref.current
    const trigger = document.activeElement as HTMLElement | null
    if (!node.open) node.showModal()
    heading.current?.focus()
    return () => {
      if (node.open) node.close()
      if (trigger?.isConnected) trigger.focus()
    }
  }, [open])

  if (!open) return null
  return (
    <dialog
      ref={ref}
      className={`interface-dialog ${wide ? 'interface-dialog--wide' : ''}`}
      aria-label={title}
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          const rect = event.currentTarget.getBoundingClientRect()
          if (
            event.clientX < rect.left ||
            event.clientX > rect.right ||
            event.clientY < rect.top ||
            event.clientY > rect.bottom
          ) {
            onClose()
          }
        }
      }}
    >
      <div className="dialog-heading">
        <h2 ref={heading} tabIndex={-1}>{title}</h2>
        <button className="icon-button" type="button" aria-label={t('关闭窗口')} onClick={onClose}>
          <Icon name="close" size={17} />
        </button>
      </div>
      <div className="dialog-content">{children}</div>
    </dialog>
  )
}

export function safeExternalUrl(value?: string): string | undefined {
  try {
    const url = new URL(value || '')
    return ['https:', 'http:'].includes(url.protocol) ? url.href : undefined
  } catch {
    return undefined
  }
}

export function safeDataUrl(value: string | undefined, mimeTypes: readonly string[]): string | undefined {
  if (!value) return undefined
  const comma = value.indexOf(',')
  if (comma === -1) return undefined
  const header = value.slice(0, comma + 1).toLowerCase()
  if (!mimeTypes.some((mime) => header === `data:${mime};base64,`)) return undefined
  return /^[A-Za-z0-9+/=\s]+$/.test(value.slice(comma + 1)) ? value : undefined
}
