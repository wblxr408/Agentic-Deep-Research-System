import { t, useLocale, uiMessage } from '../i18n'
import { useEffect, useRef, useState } from 'react'
import { safeJson } from './http'

interface TemplateRecord {
  template_id: string
  version: number
  name: string
  project_label: string | null
  configuration: Record<string, unknown>
  layout_source_id?: string | null
}

function ordered(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(ordered)
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([key, item]) => [key, ordered(item)])
    )
  }
  return value
}

async function readJson(response: Response) {
  const value = (await safeJson<Record<string, any>>(response)) || {}
  if (!response.ok) {
    const errors: Record<string, string> = {
      layout_source_not_owned_or_missing: '样例已不可用，请重新导入。',
      template_version_changed: '样式已更新，请重新读取后再保存。',
      template_not_found: '样式已不可用，请重新读取。',
      template_version_limit_100: '此样式保存次数已满，请另存为新样式。',
      template_origin_not_owned_or_missing: '原样式已不可用，请重新选择。',
    }
    throw new Error(t(errors[value.detail] || '模板配置不完整或请求未完成。'))
  }
  return value
}

export default function DeliveryTemplateManager({
  configuration,
  onApply,
  layoutSourceId,
  name: controlledName,
  onNameChange,
  expanded = false,
  disabled = false,
}: {
  configuration: unknown
  onApply: (
    configuration: Record<string, unknown>,
    origin: { template_id: string; version: number },
    meta?: { sourceId: string | null; name: string }
  ) => void
  layoutSourceId?: string | null
  name?: string
  onNameChange?: (name: string) => void
  expanded?: boolean
  disabled?: boolean
}) {
  useLocale()

  const [items, setItems] = useState<TemplateRecord[]>([])
  const [selected, setSelected] = useState<TemplateRecord | null>(null)
  const [versions, setVersions] = useState<TemplateRecord[]>([])
  const [localName, setLocalName] = useState('')
  const [project, setProject] = useState('')
  const name = controlledName ?? localName
  const setName = (next: string) => (onNameChange ? onNameChange(next) : setLocalName(next))
  const [busyAction, setBusyAction] = useState<'load' | 'save' | null>(null)
  const [loadedOnce, setLoadedOnce] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const pending = useRef(false)
  const request = useRef<{ key: string; id: string } | null>(null)

  const busy = busyAction !== null
  const unchanged = Boolean(
    selected &&
      selected.name === name.trim() &&
      (selected.project_label || '') === project.trim() &&
      (selected.layout_source_id || null) === (layoutSourceId || null) &&
      JSON.stringify(ordered(selected.configuration)) === JSON.stringify(ordered(configuration))
  )

  async function run(actionKind: 'load' | 'save', action: () => Promise<void>) {
    if (pending.current) return
    pending.current = true
    setBusyAction(actionKind)
    setError('')
    setMessage('')
    try {
      await action()
    } catch (err) {
      setError(err instanceof Error ? uiMessage(err.message) : t('模板操作未完成。'))
    } finally {
      pending.current = false
      setBusyAction(null)
    }
  }

  async function refresh() {
    const result = await readJson(await fetch('/api/v1/research/delivery-templates'))
    setItems((result.items as TemplateRecord[]) || [])
    setLoadedOnce(true)
  }

  useEffect(() => {
    if (expanded && !loadedOnce) {
      void run('load', refresh)
    }
  }, [expanded, loadedOnce])

  function choose(id: string) {
    const item = items.find((item) => item.template_id === id) || null
    setSelected(item)
    setVersions([])
    if (item) {
      setName(item.name)
      setProject(item.project_label || '')
    }
  }

  async function save(asNew: boolean) {
    const path = `/api/v1/research/delivery-templates${!asNew && selected ? '/' + encodeURIComponent(selected.template_id) : ''}`
    const body = {
      name: name.trim(),
      project_label: project.trim() || null,
      configuration,
      ...(layoutSourceId && (configuration as Record<string, unknown>)?.layout
        ? { layout_source_id: layoutSourceId }
        : {}),
      expected_version: asNew ? null : selected?.version,
    }
    const key = JSON.stringify({ path, body })
    if (request.current?.key !== key) request.current = { key, id: crypto.randomUUID() }
    const saved = (await readJson(
      await fetch(path, {
        method: asNew ? 'POST' : 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, request_id: request.current!.id }),
      })
    )) as TemplateRecord
    setSelected(saved)
    setVersions([])
    setMessage(t('已保存“{0}”。', saved.name))
    try {
      await refresh()
    } catch {
      setError(t('模板已保存；列表刷新未完成，可再次读取已保存样式。'))
    }
  }

  const content = (
    <div className="space-y-2">
      <button
        type="button"
        className="btn-ghost text-xs"
        disabled={busy || disabled}
        onClick={() => void run('load', refresh)}
      >
        {t('读取已保存样式')}
      </button>
      <label className="block text-xs">
        {t('已保存样式')}
        <select
          className="input-xm mt-1 w-full"
          value={selected?.template_id || ''}
          disabled={busy || disabled}
          onChange={(event) => choose(event.target.value)}
        >
          <option value="">{t('选择样式')}</option>
          {items.map((item) => (
            <option key={item.template_id} value={item.template_id}>
              {item.name}
              {item.project_label ? ` · ${item.project_label}` : ''}
            </option>
          ))}
        </select>
      </label>
      {selected && (
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn-ghost text-xs"
            disabled={busy || disabled}
            onClick={() =>
              void run('load', async () => {
                const result = await readJson(
                  await fetch(
                    `/api/v1/research/delivery-templates/${encodeURIComponent(selected.template_id)}/versions`
                  )
                )
                setVersions((result.items as TemplateRecord[]) || [])
              })
            }
          >
            {t('历史样式')}
          </button>
          {!!versions.length && (
            <label className="text-xs">
              {t('保存记录')}
              <select
                className="input-xm ml-2"
                value={selected.version}
                disabled={busy || disabled}
                onChange={(event) =>
                  setSelected(
                    versions.find((item) => item.version === Number(event.target.value)) || null
                  )
                }
              >
                {versions.map((item) => (
                  <option key={item.version} value={item.version}>
                    {t('第 ')}
                    {item.version}
                    {t(' 次保存')}
                  </option>
                ))}
              </select>
            </label>
          )}
          <button
            type="button"
            className="btn-ghost text-xs"
            disabled={busy || disabled}
            onClick={() => {
              onApply(
                selected.configuration,
                { template_id: selected.template_id, version: selected.version },
                { sourceId: selected.layout_source_id || null, name: selected.name }
              )
              setMessage(t('已选用“{0}”。', selected.name))
            }}
          >
            {t('使用这个样式')}
          </button>
        </div>
      )}
      <label className="block text-xs">
        {t('样式名称')}
        <input
          className="input-xm mt-1 w-full"
          maxLength={300}
          value={name}
          disabled={busy || disabled}
          onChange={(event) => setName(event.target.value)}
        />
      </label>
      <label className="block text-xs">
        {t('归类（可选）')}
        <input
          className="input-xm mt-1 w-full"
          maxLength={300}
          value={project}
          disabled={busy || disabled}
          onChange={(event) => setProject(event.target.value)}
        />
      </label>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className="btn-ghost text-xs"
          disabled={busy || disabled || !name.trim()}
          onClick={() => void run('save', () => save(true))}
        >
          {t('另存一个样式')}
        </button>
        <button
          type="button"
          className="btn-ghost text-xs"
          disabled={busy || disabled || !selected || !name.trim() || unchanged}
          onClick={() => void run('save', () => save(false))}
        >
          {t('更新这个样式')}
        </button>
      </div>
      {busyAction && (
        <p role="status" className="text-xs">
          {busyAction === 'load' ? t('正在读取…') : t('正在保存…')}
        </p>
      )}
      {message && (
        <p role="status" className="text-xs">
          {uiMessage(message)}
        </p>
      )}
      {error && (
        <p role="alert" className="text-xs text-red-700">
          {uiMessage(error)}
        </p>
      )}
    </div>
  )

  return expanded ? (
    <section className="layout-saved-area saved-template-manager">
      <h4>{t('我的报告样式')}</h4>
      {content}
    </section>
  ) : (
    <details
      className="choice-more saved-template-manager"
      onToggle={(event) => {
        if (event.currentTarget.open && !loadedOnce) {
          void run('load', refresh)
        }
      }}
    >
      <summary className="cursor-pointer text-sm">{t('我的报告样式')}</summary>
      {content}
    </details>
  )
}
