import { beforeEach, vi } from 'vitest'

export const researchPreview = {
  interpretation_id: 'research-preview', ready: true, query_type: 'general',
  slots: { entities: [], modules: [] }, temporal: {}, clarifications: [],
  delivery: { template: 'markdown-v1', formats: ['markdown'] },
}

beforeEach(() => {
  window.history.replaceState(null, '', window.location.pathname)
  // jsdom does not implement the browser's native dialog methods.
  for (const [name, run] of Object.entries({
    showModal: (element: HTMLDialogElement) => { element.open = true },
    close: (element: HTMLDialogElement) => { element.open = false },
  })) {
    if (name in HTMLDialogElement.prototype) continue
    Object.defineProperty(HTMLDialogElement.prototype, name, {
      configurable: true,
      value: vi.fn(function (this: HTMLDialogElement) { run(this) }),
    })
  }
})
