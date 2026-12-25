/**
 * Cindy-inspired zero-React-rerender DOM motion runtime.
 *
 * Drives:
 *  - Pointer radial spotlight (`[data-cindy-spot]` / `[data-spot]`) via `--mx`, `--my`
 *  - Subtle magnetic pull (`[data-cindy-magnetic]`) via `--tx`, `--ty`
 *  - Scroll reveal (`[data-reveal]`) via IntersectionObserver `.revealed`
 *  - Off-screen ambient pause (`[data-stage]`) via `.is-live`
 *
 * Respects `(prefers-reduced-motion: reduce)` and coarse touch pointers.
 */

export function prefersReducedMotion(): boolean {
  try {
    return typeof window !== 'undefined' && Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches)
  } catch {
    return false
  }
}

export function startCindyMotion(): () => void {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return () => {}
  }

  const root = document.documentElement
  const reduced = prefersReducedMotion()
  const finePointer = Boolean(window.matchMedia?.('(hover: hover) and (pointer: fine)').matches)
  const cleanups: Array<() => void> = []

  if (!reduced) {
    root.classList.add('cindy-fx-on')
    cleanups.push(() => root.classList.remove('cindy-fx-on'))
  }

  // 1. Scroll-triggered reveals (`[data-reveal]`) & live stage observer (`[data-stage]`)
  if (typeof IntersectionObserver !== 'undefined') {
    const revealObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            entry.target.classList.add('revealed')
            revealObserver.unobserve(entry.target)
          }
        }
      },
      { threshold: 0.1, rootMargin: '0px 0px -36px 0px' },
    )

    const stageObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          entry.target.classList.toggle('is-live', entry.isIntersecting)
          if (entry.isIntersecting && entry.intersectionRatio >= 0.18) {
            entry.target.classList.add('motion-ready')
          }
        }
      },
      { threshold: [0, 0.18], rootMargin: '0px 0px -6% 0px' },
    )

    const observedReveals = new WeakSet<Element>()
    const observedStages = new WeakSet<Element>()

    const scanDom = () => {
      document.querySelectorAll('[data-reveal]').forEach((el) => {
        if (observedReveals.has(el)) return
        observedReveals.add(el)
        if (reduced) {
          el.classList.add('revealed')
        } else {
          revealObserver.observe(el)
        }
      })
      document.querySelectorAll('[data-stage]').forEach((el) => {
        if (observedStages.has(el)) return
        observedStages.add(el)
        stageObserver.observe(el)
      })
    }

    scanDom()

    let scanScheduled = false
    const mutationObserver = new MutationObserver(() => {
      if (scanScheduled) return
      scanScheduled = true
      queueMicrotask(() => {
        scanScheduled = false
        scanDom()
      })
    })
    mutationObserver.observe(document.body, { childList: true, subtree: true })

    cleanups.push(() => {
      mutationObserver.disconnect()
      revealObserver.disconnect()
      stageObserver.disconnect()
    })
  } else {
    document.querySelectorAll('[data-reveal]').forEach((el) => el.classList.add('revealed'))
  }

  // 2. Delegated pointer spotlight & magnetic pull (desktop fine pointers only, 1 rAF coalesced)
  if (finePointer && !reduced) {
    let rafId = 0
    let latestEvent: PointerEvent | null = null
    let activeSpot: HTMLElement | null = null
    let activeMag: HTMLElement | null = null

    const clearMag = (el: HTMLElement | null) => {
      if (!el) return
      el.removeAttribute('data-pointer')
      el.style.removeProperty('--tx')
      el.style.removeProperty('--ty')
    }

    const flush = () => {
      rafId = 0
      const event = latestEvent
      if (!event) return
      const target = event.target instanceof Element ? event.target : null

      const spot = target?.closest<HTMLElement>('[data-cindy-spot], [data-spot]') ?? null
      if (spot !== activeSpot) {
        activeSpot?.removeAttribute('data-pointer')
        activeSpot = spot
        activeSpot?.setAttribute('data-pointer', '')
      }
      if (activeSpot) {
        const rect = activeSpot.getBoundingClientRect()
        activeSpot.style.setProperty('--mx', `${(event.clientX - rect.left).toFixed(1)}px`)
        activeSpot.style.setProperty('--my', `${(event.clientY - rect.top).toFixed(1)}px`)
      }

      const mag = target?.closest<HTMLElement>('[data-cindy-magnetic]') ?? null
      if (mag !== activeMag) {
        clearMag(activeMag)
        activeMag = mag
        activeMag?.setAttribute('data-pointer', '')
      }
      if (activeMag) {
        const rect = activeMag.getBoundingClientRect()
        const tx = (event.clientX - rect.left - rect.width / 2) * 0.16
        const ty = (event.clientY - rect.top - rect.height / 2) * 0.24
        activeMag.style.setProperty('--tx', `${tx.toFixed(1)}px`)
        activeMag.style.setProperty('--ty', `${ty.toFixed(1)}px`)
      }
    }

    const onPointerMove = (event: PointerEvent) => {
      if (event.pointerType === 'touch') return
      latestEvent = event
      if (!rafId) rafId = window.requestAnimationFrame(flush)
    }

    const onPointerLeave = () => {
      latestEvent = null
      activeSpot?.removeAttribute('data-pointer')
      activeSpot = null
      clearMag(activeMag)
      activeMag = null
    }

    document.addEventListener('pointermove', onPointerMove, { passive: true })
    document.documentElement.addEventListener('pointerleave', onPointerLeave)

    cleanups.push(() => {
      document.removeEventListener('pointermove', onPointerMove)
      document.documentElement.removeEventListener('pointerleave', onPointerLeave)
      if (rafId) window.cancelAnimationFrame(rafId)
      onPointerLeave()
    })
  }

  return () => {
    for (const fn of cleanups.reverse()) fn()
  }
}
