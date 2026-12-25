import { useSyncExternalStore } from 'react'

export type SoundEventId =
  // General Cindy-inspired UI & research lifecycle (`cindy-ui`)
  | 'ui.click'
  | 'ui.hover'
  | 'ui.tab'
  | 'ui.toggle'
  | 'ui.drawerOpen'
  | 'ui.drawerClose'
  | 'ui.modalOpen'
  | 'ui.copy'
  | 'research.start'
  | 'research.stage'
  | 'research.complete'
  | 'research.attention'
  | 'research.error'
  // Playing-card model deck & scope controls (`card-deck-ui`)
  | 'card.deal'
  | 'card.hover'
  | 'card.draw'
  | 'card.flip'
  | 'card.snap'
  | 'card.discard'
  | 'test.ok'
  | 'test.error'
  | 'scope.select'

export type SoundMode = 'off' | 'subtle' | 'standard'

export interface PlaySoundOptions {
  /** Optional 0-based index for subtle pitch ladder (e.g., card fan hover `i`, staggered deal) */
  pitchIndex?: number
  /** Per-call relative gain multiplier clamped to [0, 1.25] (default 1.0) */
  gain?: number
}

export interface SoundscapeAPI {
  play(event: SoundEventId, options?: PlaySoundOptions): void
  getMode(): SoundMode
  setMode(mode: SoundMode): void
  cycleMode(): SoundMode
  isEnabled(): boolean
  subscribe(listener: () => void): () => void
  unlock(): void
}

const STORAGE_KEY = 'deepintel.soundscape.v1'
const MAX_ACTIVE_VOICES = 8
const EPSILON = 0.0001

const MODE_GAIN: Record<SoundMode, number> = {
  off: 0,
  subtle: 0.44,
  standard: 0.76,
}

const COOLDOWN_MS: Partial<Record<SoundEventId, number>> = {
  'ui.hover': 65,
  'card.hover': 65,
  'card.deal': 30,
  'ui.click': 40,
}

function prefersReducedMotion(): boolean {
  try {
    return typeof window !== 'undefined' && Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches)
  } catch {
    return false
  }
}

function readInitialMode(): SoundMode {
  if (typeof window === 'undefined') return 'off'
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (raw === 'off' || raw === 'subtle' || raw === 'standard') return raw
  } catch {
    /* Storage may be unavailable */
  }
  return prefersReducedMotion() ? 'off' : 'subtle'
}

let currentMode: SoundMode = readInitialMode()
const listeners = new Set<() => void>()

let audioCtx: AudioContext | null = null
let masterGain: GainNode | null = null
let whiteNoiseBuffer: AudioBuffer | null = null
let pinkNoiseBuffer: AudioBuffer | null = null
let gestureUnlocked = false
let activeVoices = 0
const lastPlayedAt = new Map<SoundEventId, number>()

function emitChange() {
  for (const fn of listeners) fn()
}

function getAudioContextConstructor(): typeof AudioContext | null {
  if (typeof window === 'undefined') return null
  const w = window as unknown as {
    AudioContext?: typeof AudioContext
    webkitAudioContext?: typeof AudioContext
  }
  return w.AudioContext ?? w.webkitAudioContext ?? null
}

function ensureAudioGraph(): { ctx: AudioContext; out: GainNode } | null {
  if (!gestureUnlocked || currentMode === 'off') return null
  const Ctor = getAudioContextConstructor()
  if (!Ctor) return null

  try {
    if (!audioCtx) {
      audioCtx = new Ctor()
      const compressor = audioCtx.createDynamicsCompressor()
      compressor.threshold.setValueAtTime(-16, audioCtx.currentTime)
      compressor.knee.setValueAtTime(18, audioCtx.currentTime)
      compressor.ratio.setValueAtTime(8, audioCtx.currentTime)
      compressor.attack.setValueAtTime(0.003, audioCtx.currentTime)
      compressor.release.setValueAtTime(0.08, audioCtx.currentTime)

      masterGain = audioCtx.createGain()
      masterGain.gain.setValueAtTime(MODE_GAIN[currentMode], audioCtx.currentTime)
      masterGain.connect(compressor)
      compressor.connect(audioCtx.destination)
    }

    if (audioCtx.state === 'suspended') {
      void audioCtx.resume().catch(() => {})
    }
    if (masterGain) {
      masterGain.gain.setTargetAtTime(MODE_GAIN[currentMode], audioCtx.currentTime, 0.015)
    }
    return masterGain ? { ctx: audioCtx, out: masterGain } : null
  } catch {
    return null
  }
}

function getNoiseBuffer(ctx: AudioContext, kind: 'white' | 'pink'): AudioBuffer {
  if (kind === 'white' && whiteNoiseBuffer && whiteNoiseBuffer.sampleRate === ctx.sampleRate) {
    return whiteNoiseBuffer
  }
  if (kind === 'pink' && pinkNoiseBuffer && pinkNoiseBuffer.sampleRate === ctx.sampleRate) {
    return pinkNoiseBuffer
  }
  const length = Math.max(1, Math.floor(ctx.sampleRate * 0.28))
  const buffer = ctx.createBuffer(1, length, ctx.sampleRate)
  const data = buffer.getChannelData(0)

  if (kind === 'white') {
    for (let i = 0; i < length; i++) {
      data[i] = Math.random() * 2 - 1
    }
    whiteNoiseBuffer = buffer
    return buffer
  }

  // Paul Kellet pink-noise approximation for warm paper/air envelopes
  let b0 = 0
  let b1 = 0
  let b2 = 0
  let b3 = 0
  let b4 = 0
  let b5 = 0
  let b6 = 0
  for (let i = 0; i < length; i++) {
    const white = Math.random() * 2 - 1
    b0 = 0.99886 * b0 + white * 0.0555179
    b1 = 0.99332 * b1 + white * 0.0750759
    b2 = 0.969 * b2 + white * 0.153852
    b3 = 0.8665 * b3 + white * 0.3104856
    b4 = 0.55 * b4 + white * 0.5329522
    b5 = -0.7616 * b5 - white * 0.016898
    data[i] = (b0 + b1 + b2 + b3 + b4 + b5 + b6 + white * 0.5362) * 0.11
    b6 = white * 0.115926
  }
  pinkNoiseBuffer = buffer
  return buffer
}

function trackVoice(stopTime: number, now: number) {
  activeVoices++
  const ms = Math.max(15, Math.ceil((stopTime - now) * 1000) + 20)
  window.setTimeout(() => {
    activeVoices = Math.max(0, activeVoices - 1)
  }, ms)
}

function scheduleTone(
  ctx: AudioContext,
  out: AudioNode,
  cfg: {
    type?: OscillatorType
    f0: number
    f1?: number
    start?: number
    attack?: number
    duration: number
    peak: number
    filterFreq?: number
  },
) {
  const now = ctx.currentTime
  const t0 = now + (cfg.start ?? 0)
  const attack = Math.max(0.002, cfg.attack ?? 0.004)
  const tEnd = t0 + Math.max(0.012, cfg.duration)

  const osc = ctx.createOscillator()
  osc.type = cfg.type ?? 'sine'
  osc.frequency.setValueAtTime(Math.max(40, cfg.f0), t0)
  if (cfg.f1 && cfg.f1 !== cfg.f0) {
    osc.frequency.exponentialRampToValueAtTime(Math.max(40, cfg.f1), tEnd)
  }

  const env = ctx.createGain()
  env.gain.setValueAtTime(EPSILON, t0)
  env.gain.linearRampToValueAtTime(Math.max(EPSILON, cfg.peak), t0 + attack)
  env.gain.exponentialRampToValueAtTime(EPSILON, tEnd)

  if (cfg.filterFreq) {
    const lpf = ctx.createBiquadFilter()
    lpf.type = 'lowpass'
    lpf.frequency.setValueAtTime(cfg.filterFreq, t0)
    osc.connect(lpf)
    lpf.connect(env)
  } else {
    osc.connect(env)
  }
  env.connect(out)

  osc.start(t0)
  osc.stop(tEnd + 0.01)
  trackVoice(tEnd, now)
}

function scheduleNoise(
  ctx: AudioContext,
  out: AudioNode,
  cfg: {
    kind?: 'white' | 'pink'
    filter: BiquadFilterType
    f0: number
    f1?: number
    f2?: number
    q?: number
    start?: number
    attack?: number
    duration: number
    peak: number
  },
) {
  const now = ctx.currentTime
  const t0 = now + (cfg.start ?? 0)
  const attack = Math.max(0.002, cfg.attack ?? 0.005)
  const tEnd = t0 + Math.max(0.012, cfg.duration)

  const src = ctx.createBufferSource()
  src.buffer = getNoiseBuffer(ctx, cfg.kind ?? 'white')

  const filter = ctx.createBiquadFilter()
  filter.type = cfg.filter
  filter.Q.setValueAtTime(cfg.q ?? 1.8, t0)
  filter.frequency.setValueAtTime(Math.max(60, cfg.f0), t0)
  if (cfg.f1 && cfg.f2) {
    const tMid = t0 + cfg.duration * 0.45
    filter.frequency.exponentialRampToValueAtTime(Math.max(60, cfg.f1), tMid)
    filter.frequency.exponentialRampToValueAtTime(Math.max(60, cfg.f2), tEnd)
  } else if (cfg.f1 && cfg.f1 !== cfg.f0) {
    filter.frequency.exponentialRampToValueAtTime(Math.max(60, cfg.f1), tEnd)
  }

  const env = ctx.createGain()
  env.gain.setValueAtTime(EPSILON, t0)
  env.gain.linearRampToValueAtTime(Math.max(EPSILON, cfg.peak), t0 + attack)
  env.gain.exponentialRampToValueAtTime(EPSILON, tEnd)

  src.connect(filter)
  filter.connect(env)
  env.connect(out)

  src.start(t0)
  src.stop(tEnd + 0.01)
  trackVoice(tEnd, now)
}

function synthesize(
  ctx: AudioContext,
  out: AudioNode,
  event: SoundEventId,
  pitchIndex: number,
  g: number,
) {
  const clampedPitch = Math.max(0, Math.min(12, Math.floor(pitchIndex)))

  switch (event) {
    case 'ui.click':
      scheduleTone(ctx, out, { type: 'sine', f0: 520, f1: 190, duration: 0.022, peak: 0.055 * g })
      scheduleNoise(ctx, out, { kind: 'white', filter: 'bandpass', f0: 2200, q: 3.2, duration: 0.016, peak: 0.032 * g })
      break

    case 'ui.hover':
      scheduleNoise(ctx, out, { kind: 'white', filter: 'highpass', f0: 3800, q: 1.4, duration: 0.012, peak: 0.018 * g })
      break

    case 'ui.tab':
      scheduleTone(ctx, out, { type: 'triangle', f0: 380, f1: 540, duration: 0.032, peak: 0.05 * g, filterFreq: 1900 })
      scheduleNoise(ctx, out, { kind: 'white', filter: 'bandpass', f0: 1400, q: 2.2, duration: 0.014, peak: 0.02 * g })
      break

    case 'ui.toggle': {
      const on = clampedPitch > 0
      scheduleTone(ctx, out, {
        type: 'sine',
        f0: on ? 440 : 560,
        f1: on ? 640 : 380,
        duration: 0.036,
        peak: 0.055 * g,
      })
      break
    }

    case 'ui.drawerOpen':
      scheduleNoise(ctx, out, {
        kind: 'pink',
        filter: 'lowpass',
        f0: 220,
        f1: 980,
        f2: 420,
        q: 1.2,
        attack: 0.024,
        duration: 0.125,
        peak: 0.06 * g,
      })
      break

    case 'ui.drawerClose':
      scheduleNoise(ctx, out, {
        kind: 'pink',
        filter: 'lowpass',
        f0: 760,
        f1: 180,
        q: 1.1,
        attack: 0.012,
        duration: 0.095,
        peak: 0.048 * g,
      })
      break

    case 'ui.modalOpen':
      scheduleTone(ctx, out, { type: 'sine', f0: 440, duration: 0.095, attack: 0.01, peak: 0.04 * g })
      scheduleTone(ctx, out, { type: 'sine', f0: 659.25, start: 0.018, duration: 0.11, attack: 0.012, peak: 0.034 * g })
      break

    case 'ui.copy':
      scheduleTone(ctx, out, { type: 'sine', f0: 880, duration: 0.032, peak: 0.046 * g })
      scheduleTone(ctx, out, { type: 'sine', f0: 1318.5, start: 0.042, duration: 0.05, peak: 0.046 * g })
      break

    case 'research.start':
      scheduleTone(ctx, out, { type: 'sine', f0: 523.25, duration: 0.18, attack: 0.01, peak: 0.065 * g, filterFreq: 2400 })
      scheduleTone(ctx, out, { type: 'triangle', f0: 783.99, start: 0.065, duration: 0.22, attack: 0.012, peak: 0.055 * g, filterFreq: 2400 })
      break

    case 'research.stage': {
      const freq = 587.33 * Math.pow(2, Math.min(5, clampedPitch) / 12)
      scheduleTone(ctx, out, { type: 'sine', f0: freq, duration: 0.12, attack: 0.008, peak: 0.045 * g, filterFreq: 2200 })
      break
    }

    case 'research.complete':
      scheduleTone(ctx, out, { type: 'sine', f0: 523.25, start: 0, duration: 0.36, attack: 0.01, peak: 0.07 * g, filterFreq: 1900 })
      scheduleTone(ctx, out, { type: 'sine', f0: 659.25, start: 0.075, duration: 0.38, attack: 0.01, peak: 0.065 * g, filterFreq: 1900 })
      scheduleTone(ctx, out, { type: 'sine', f0: 783.99, start: 0.15, duration: 0.42, attack: 0.01, peak: 0.07 * g, filterFreq: 1900 })
      scheduleTone(ctx, out, { type: 'sine', f0: 1046.5, start: 0.225, duration: 0.46, attack: 0.014, peak: 0.032 * g, filterFreq: 1800 })
      break

    case 'research.attention':
      scheduleTone(ctx, out, { type: 'sine', f0: 440, start: 0, duration: 0.22, attack: 0.01, peak: 0.068 * g, filterFreq: 2100 })
      scheduleTone(ctx, out, { type: 'sine', f0: 659.25, start: 0.11, duration: 0.26, attack: 0.01, peak: 0.068 * g, filterFreq: 2100 })
      break

    case 'research.error':
      scheduleTone(ctx, out, { type: 'triangle', f0: 196, f1: 174, start: 0, duration: 0.09, peak: 0.065 * g, filterFreq: 650 })
      scheduleTone(ctx, out, { type: 'triangle', f0: 156, f1: 138, start: 0.075, duration: 0.105, peak: 0.06 * g, filterFreq: 600 })
      break

    // --- Playing-Card Model Deck & Scope Controls (`card-deck-ui`) ---
    case 'card.deal': {
      const mul = 1 + (clampedPitch % 9) * 0.032
      scheduleNoise(ctx, out, {
        kind: 'white',
        filter: 'bandpass',
        f0: 400 * mul,
        f1: 1400 * mul,
        q: 2.4,
        attack: 0.005,
        duration: 0.056,
        peak: 0.08 * g,
      })
      break
    }

    case 'card.hover': {
      const freq = 650 + clampedPitch * 38
      scheduleTone(ctx, out, { type: 'sine', f0: freq, f1: freq * 0.92, duration: 0.019, peak: 0.04 * g })
      scheduleNoise(ctx, out, { kind: 'white', filter: 'bandpass', f0: 2800, q: 2.8, duration: 0.014, peak: 0.022 * g })
      break
    }

    case 'card.draw':
      scheduleNoise(ctx, out, {
        kind: 'white',
        filter: 'bandpass',
        f0: 320,
        f1: 1150,
        q: 1.9,
        attack: 0.01,
        duration: 0.095,
        peak: 0.1 * g,
      })
      scheduleTone(ctx, out, { type: 'sine', f0: 260, f1: 340, duration: 0.055, peak: 0.028 * g, filterFreq: 900 })
      break

    case 'card.flip':
      scheduleNoise(ctx, out, {
        kind: 'white',
        filter: 'bandpass',
        f0: 900,
        f1: 1500,
        q: 2.6,
        attack: 0.004,
        duration: 0.08,
        peak: 0.082 * g,
      })
      scheduleTone(ctx, out, {
        type: 'triangle',
        f0: 280,
        f1: 120,
        start: 0.022,
        duration: 0.034,
        peak: 0.062 * g,
        filterFreq: 1100,
      })
      break

    case 'card.snap':
      scheduleTone(ctx, out, { type: 'triangle', f0: 310, f1: 85, duration: 0.046, peak: 0.088 * g, filterFreq: 950 })
      scheduleTone(ctx, out, { type: 'sine', f0: 520, start: 0.012, duration: 0.062, peak: 0.052 * g })
      break

    case 'card.discard':
      scheduleNoise(ctx, out, {
        kind: 'pink',
        filter: 'lowpass',
        f0: 620,
        f1: 220,
        q: 1.5,
        attack: 0.008,
        duration: 0.11,
        peak: 0.07 * g,
      })
      break

    case 'test.ok':
      scheduleTone(ctx, out, { type: 'sine', f0: 523.25, duration: 0.14, attack: 0.008, peak: 0.074 * g })
      scheduleTone(ctx, out, { type: 'sine', f0: 783.99, start: 0.065, duration: 0.17, attack: 0.008, peak: 0.074 * g })
      break

    case 'test.error':
      scheduleTone(ctx, out, { type: 'triangle', f0: 190, f1: 150, duration: 0.09, peak: 0.068 * g, filterFreq: 560 })
      scheduleTone(ctx, out, { type: 'triangle', f0: 155, f1: 128, start: 0.07, duration: 0.095, peak: 0.056 * g, filterFreq: 520 })
      break

    case 'scope.select':
      scheduleTone(ctx, out, { type: 'sine', f0: 740, f1: 260, duration: 0.025, peak: 0.058 * g })
      scheduleNoise(ctx, out, { kind: 'white', filter: 'bandpass', f0: 3200, q: 3.0, duration: 0.012, peak: 0.022 * g })
      break
  }
}

// Install once-per-window capture listeners to unlock AudioContext cleanly on first user gesture
if (typeof window !== 'undefined') {
  const handleUnlock = () => {
    gestureUnlocked = true
    if (audioCtx && audioCtx.state === 'suspended') {
      void audioCtx.resume().catch(() => {})
    }
  }
  window.addEventListener('pointerdown', handleUnlock, { capture: true, passive: true })
  window.addEventListener('keydown', handleUnlock, { capture: true, passive: true })

  window.addEventListener('storage', (event) => {
    if (event.key !== STORAGE_KEY) return
    const next = readInitialMode()
    if (next !== currentMode) {
      currentMode = next
      emitChange()
    }
  })
}

export const soundscape: SoundscapeAPI = {
  play(event, options) {
    if (currentMode === 'off') return
    if (typeof window === 'undefined' || !gestureUnlocked) return
    if (activeVoices >= MAX_ACTIVE_VOICES) return

    const nowMs = performance.now()
    const cooldown = COOLDOWN_MS[event] ?? 38
    const prev = lastPlayedAt.get(event) ?? 0
    if (nowMs - prev < cooldown) return
    lastPlayedAt.set(event, nowMs)

    const graph = ensureAudioGraph()
    if (!graph) return

    const gainMul = Math.max(0, Math.min(1.25, options?.gain ?? 1))
    const pitchIndex = options?.pitchIndex ?? 0
    try {
      synthesize(graph.ctx, graph.out, event, pitchIndex, gainMul)
    } catch {
      /* Audio failures must never disturb UI interaction */
    }
  },

  getMode() {
    return currentMode
  },

  setMode(mode) {
    if (mode !== 'off' && mode !== 'subtle' && mode !== 'standard') return
    currentMode = mode
    try {
      window.localStorage.setItem(STORAGE_KEY, mode)
    } catch {
      /* Ignore storage quota errors */
    }
    if (masterGain && audioCtx) {
      masterGain.gain.setTargetAtTime(MODE_GAIN[mode], audioCtx.currentTime, 0.015)
    }
    emitChange()
  },

  cycleMode() {
    const next: SoundMode = currentMode === 'off' ? 'subtle' : currentMode === 'subtle' ? 'standard' : 'off'
    gestureUnlocked = true
    this.setMode(next)
    if (next !== 'off') {
      this.play('ui.toggle', { pitchIndex: next === 'standard' ? 2 : 1 })
    }
    return next
  },

  isEnabled() {
    return currentMode !== 'off'
  },

  subscribe(listener) {
    listeners.add(listener)
    return () => {
      listeners.delete(listener)
    }
  },

  unlock() {
    gestureUnlocked = true
    ensureAudioGraph()
  },
}

export function playSound(event: SoundEventId, options?: PlaySoundOptions): void {
  soundscape.play(event, options)
}

export function useSoundscape() {
  const mode = useSyncExternalStore(
    soundscape.subscribe,
    () => soundscape.getMode(),
    () => 'off' as SoundMode,
  )
  return {
    mode,
    enabled: mode !== 'off',
    setMode: soundscape.setMode.bind(soundscape),
    cycleMode: soundscape.cycleMode.bind(soundscape),
    play: soundscape.play.bind(soundscape),
  }
}
