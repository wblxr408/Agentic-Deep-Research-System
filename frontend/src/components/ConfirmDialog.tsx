import { Modal } from './Interface'
import { t, useLocale } from '../i18n'

export function ConfirmDialog({
  open,
  title,
  message,
  description,
  confirmLabel,
  cancelLabel,
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
}: {
  open: boolean
  title: string
  message?: string
  description?: string
  confirmLabel?: string
  cancelLabel?: string
  danger?: boolean
  busy?: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  useLocale()
  return (
    <Modal open={open} onClose={onCancel} title={title}>
      <div className="confirm-dialog-body">
        <p>{message ?? description ?? ''}</p>
        <div className="confirm-dialog-actions">
          <button type="button" className="btn-secondary" disabled={busy} onClick={onCancel}>
            {cancelLabel || t('取消')}
          </button>
          <button
            type="button"
            className={danger ? 'btn-danger' : 'btn-primary'}
            disabled={busy}
            onClick={onConfirm}
          >
            {confirmLabel || t('确认')}
          </button>
        </div>
      </div>
    </Modal>
  )
}

export default ConfirmDialog
