import { useLayoutEffect, useState } from 'react'
import { useLocale } from '../i18n'
import { useAppearance } from './Appearance'
import appearanceTokens from '../appearance-tokens.css?raw'
import applicationControls from '../templates/kombai/application-controls.css?raw'
import corvid from '../templates/kombai/corvid.html?raw'
import northloop from '../templates/kombai/northloop.html?raw'
import obelisk from '../templates/kombai/obelisk.html?raw'
import calmbrook from '../templates/kombai/calmbrook.html?raw'
import verrin from '../templates/kombai/verrin.html?raw'
import halyard from '../templates/kombai/halyard.html?raw'
import corvidLayout from '../templates/kombai/corvid-adrs.css?raw'
import northloopLayout from '../templates/kombai/northloop-adrs.css?raw'

// Sandboxed vendor HTML has no script access. The parent owns every form request.
const policy = `<meta http-equiv="Content-Security-Policy" content="script-src 'none'; form-action 'none'; base-uri 'none'; img-src 'self' data:; connect-src 'none'">`
const originals = { corvid, northloop, obelisk, calmbrook, verrin, halyard }
const directoryLayouts: Partial<Record<keyof typeof originals, string>> = { corvid: corvidLayout, northloop: northloopLayout }
const originalsPrepared = Object.fromEntries(Object.entries(originals).map(([name, html]) => {
  const layout = directoryLayouts[name as keyof typeof originals] ?? ''
  return [name, html.replace(/<head>/i, `<head>${policy}`)
    .replace(/<\/head>/i, `<style>${appearanceTokens}\n${layout}\n${applicationControls}</style></head>`)]
}))

const prepared = new WeakSet<Document>()
const seeds = new WeakMap<Element, Element>()
const duplicateChrome: Partial<Record<keyof typeof originals, string>> = {
  corvid: '.topbar', northloop: '.topbar, .rail__brand, .rail__foot', obelisk: '.topbar, .scrim, .modal, .popover',
  verrin: '.topbar, .scrim, .palette', calmbrook: '.utilities, .bubble',
}

export function setCopy(node: Element | null | undefined, label: string) {
  if (!node) return
  const text = Array.from(node.childNodes).find(child => child.nodeType === 3 && child.textContent?.trim())
  if (text) text.textContent = label
  else node.append(label)
}

export function translateCopy(doc: Document, copy: Record<string, string>) {
  const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT)
  while (walker.nextNode()) {
    const text = walker.currentNode
    const key = text.textContent?.trim() ?? ''
    if (Object.prototype.hasOwnProperty.call(copy, key)) text.textContent = copy[key]
  }
}

export function bindAction(node: Element | null | undefined, action: () => void, label?: string) {
  const control = node as HTMLElement | null
  if (!control) return
  if (label) {
    setCopy(control, label)
    control.setAttribute('aria-label', label)
  }
  if (control.tagName === 'A' && !control.hasAttribute('href')) control.setAttribute('href', '#')
  control.removeAttribute('aria-disabled')
  control.removeAttribute('data-template-placeholder')
  control.onclick = event => {
    event.preventDefault()
    action()
  }
}

export function templateHref(view: string, tool?: string) {
  const url = new URL(window.location.href)
  url.searchParams.set('view', view)
  if (tool) url.searchParams.set('tools', tool)
  else url.searchParams.delete('tools')
  url.hash = ''
  return `${url.pathname}${url.search}`
}

export function bindLink(node: Element | null | undefined, view: string, label?: string, tool?: string) {
  if (!node) return
  const href = templateHref(view, tool)
  if (node.tagName === 'A') node.setAttribute('href', href)
  bindAction(node, () => window.location.assign(href), label)
}

export function bindSearch(input: HTMLInputElement | null, value: string, label: string, update: (value: string) => void) {
  if (!input) return
  if (input.value !== value) input.value = value
  input.placeholder = label
  input.setAttribute('aria-label', label)
  input.oninput = () => update(input.value)
}

export function templateField<T extends HTMLInputElement | HTMLSelectElement>(parent: Element | null, name: string, create: () => T) {
  if (!parent) return null
  const existing = parent.querySelector<T>(`[data-field="${name}"]`)
  if (existing) return existing
  const field = create()
  field.dataset.field = name
  parent.append(field)
  return field
}

export function renderSlots<T>(parent: Element | null, rows: readonly T[], fill: (node: Element, item: T, index: number) => void) {
  if (!parent) return
  const seed = seeds.get(parent) ?? parent.firstElementChild
  if (!seed) return
  seeds.set(parent, seed)
  const focus = parent.ownerDocument.activeElement
  const row = focus?.closest('[data-slot-index]')
  const focusIndex = row && focus ? Array.from(row.querySelectorAll('button,a')).indexOf(focus) : -1
  parent.replaceChildren(...rows.map((item, index) => {
    const clone = seed.cloneNode(true) as Element
    clone.setAttribute('data-slot-index', String(index))
    fill(clone, item, index)
    return clone
  }))
  if (row && focusIndex >= 0) {
    const replacement = parent.querySelector(`[data-slot-index="${row.getAttribute('data-slot-index')}"]`)
    ;(replacement?.querySelectorAll<HTMLElement>('button,a')[focusIndex])?.focus({ preventScroll: true })
  }
}

export default function KombaiDocument({ name, title, bind, fullScreen = false }: {
  name: keyof typeof originals
  title: string
  bind: (doc: Document, first: boolean) => void
  fullScreen?: boolean
}) {
  const [doc, setDoc] = useState<Document | null>(null)
  const language=useLocale()
  const { theme } = useAppearance()

  useLayoutEffect(() => {
    if (!doc) return
    const first = !prepared.has(doc)
    if (first) {
      prepared.add(doc)
      const chrome=duplicateChrome[name]
      if(chrome)doc.querySelectorAll(chrome).forEach(node=>node.remove())
      doc.querySelectorAll('a,button').forEach(node => {
        if (node.tagName === 'A') node.removeAttribute('href')
        node.setAttribute('data-template-placeholder', '')
      })
      doc.querySelectorAll('img[src^="http"]').forEach(node => node.setAttribute('src', '/branding/adrs-logo-v1.png'))
    }
    doc.title = title
    doc.documentElement.lang = language==='zh'?'zh-CN':'en'
    doc.documentElement.dataset.template = name
    doc.documentElement.dataset.theme = theme
    bind(doc, first)
    doc.querySelectorAll('[data-template-placeholder]').forEach(node=>node.remove())
  }, [doc, bind, title, name, language, theme])

  return <iframe key={language} title={title} srcDoc={originalsPrepared[name]} sandbox="allow-same-origin"
    referrerPolicy="no-referrer"
    onLoad={event => setDoc(event.currentTarget.contentDocument)}
    style={{ display: 'block', border: 0, width: '100%', height: fullScreen ? '100dvh' : directoryLayouts[name] ? '100%' : 'calc(100dvh - 76px)', visibility: doc ? 'visible' : 'hidden' }} />
}
