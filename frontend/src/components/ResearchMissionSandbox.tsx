import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { PointerEvent as ReactPointerEvent, RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useLocale, t } from '../i18n'
import { Icon } from './Interface'
import { UnderstandingSummary } from './QueryUnderstandingPanel'
import type { UnderstandingSnapshot } from './QueryUnderstandingPanel'
import type { ResearchSetup } from './researchSetup'
import {
  SCOPE_TIERS,
  detectQueryScopeHint,
  estimateDeepWebScope,
  inferActiveScopeTier,
  normalizeScopeTier,
  type ScopeTierKey,
} from './ResearchScopeRibbon'
import { estimateResearchCost } from '../lib/modelPricing'
import { playSound } from '../lib/soundscape'

export interface ResearchMissionSandboxProps {
  value: ResearchSetup
  hoveredTier?: ScopeTierKey | null
  understanding: UnderstandingSnapshot | null
  previewCurrent: boolean
  busy: boolean
  starting: boolean
  cannotSubmit: boolean
  planRef: RefObject<HTMLElement>
  onChange: (next: ResearchSetup) => void
  onPreview: () => void
  onOpenAdvanced?: (section: 'focus' | 'scope' | 'sources' | 'report' | 'more') => void
}

interface TierTelemetrySpec {
  id: ScopeTierKey
  kickerZh: string
  kickerEn: string
  discovered: number
  fetched: number
  waves: number
  queriesPerWave: number
  concurrency: number
  etaZh: string
  etaEn: string
  particleCount: number
  ringCount: number
  coreRgb: [number, number, number]
  palette: Array<[number, number, number]>
}

const TIER_TELEMETRY: Record<ScopeTierKey, TierTelemetrySpec> = {
  pilot: {
    id: 'pilot',
    kickerZh: '小范围 · 极速',
    kickerEn: 'PILOT · EXPRESS',
    discovered: 12,
    fetched: 5,
    waves: 1,
    queriesPerWave: 2,
    concurrency: 4,
    etaZh: '~2 分钟',
    etaEn: '~2 min',
    particleCount: 10,
    ringCount: 1,
    coreRgb: [152, 202, 182],
    palette: [
      [152, 202, 182], // Celadon Sage
      [234, 224, 208], // Warm Pearl
      [172, 198, 218], // Pale Mist Blue
    ],
  },
  standard: {
    id: 'standard',
    kickerZh: '标准 · 均衡',
    kickerEn: 'STANDARD',
    discovered: 45,
    fetched: 18,
    waves: 2,
    queriesPerWave: 5,
    concurrency: 8,
    etaZh: '~8 分钟',
    etaEn: '~8 min',
    particleCount: 30,
    ringCount: 2,
    coreRgb: [156, 184, 218],
    palette: [
      [156, 184, 218], // Misty Slate-Blue
      [150, 198, 180], // Dusty Sage
      [220, 198, 170], // Morandi Oatmeal
      [212, 176, 180], // Soft Blush
    ],
  },
  comprehensive: {
    id: 'comprehensive',
    kickerZh: '深度全景',
    kickerEn: 'PANORAMIC',
    discovered: 120,
    fetched: 45,
    waves: 3,
    queriesPerWave: 10,
    concurrency: 14,
    etaZh: '~20 分钟',
    etaEn: '~20 min',
    particleCount: 68,
    ringCount: 3,
    coreRgb: [192, 168, 208],
    palette: [
      [192, 168, 208], // Dusty Lavender
      [154, 184, 222], // Periwinkle Mist
      [150, 198, 178], // Sage
      [224, 194, 158], // Warm Sand
      [218, 168, 172], // Dusty Rose
    ],
  },
  deep_web: {
    id: 'deep_web',
    kickerZh: '全网深潜',
    kickerEn: 'DEEP WEB',
    discovered: 260,
    fetched: 85,
    waves: 4,
    queriesPerWave: 14,
    concurrency: 20,
    etaZh: '多轮检索',
    etaEn: 'Multi-wave search',
    particleCount: 132,
    ringCount: 4,
    coreRgb: [224, 148, 154],
    palette: [
      [226, 148, 154], // Morandi Dusty Rose
      [234, 202, 154], // Champagne Sand
      [148, 202, 184], // Celadon Mist
      [158, 186, 226], // Misty Periwinkle
      [202, 174, 214], // Soft Mauve
    ],
  },
}

const ENGINE_CONSTELLATION = [
  { id: 'openalex', label: 'OpenAlex', minTier: 0 },
  { id: 'arxiv', label: 'arXiv', minTier: 0 },
  { id: 'ddg', label: 'DuckDuckGo', minTier: 0 },
  { id: 'fasthttp', label: 'FastHTTP', minTier: 0 },
  { id: 'audit', label: 'Claim Audit', minTier: 0 },
  { id: 'crossref', label: 'Crossref', minTier: 1 },
  { id: 'wiki', label: 'Wikipedia', minTier: 1 },
  { id: 'github', label: 'GitHub', minTier: 1 },
  { id: 'bing', label: 'Bing RSS', minTier: 1 },
  { id: 'exa', label: 'Exa / Tavily', minTier: 2 },
  { id: 'pdf', label: 'PDF OCR', minTier: 2 },
  { id: 'browser', label: 'Browser CDP', minTier: 2 },
  { id: 'gnews', label: 'Google News', minTier: 3 },
  { id: 'hn', label: 'HN Algolia', minTier: 3 },
  { id: 'mapreduce', label: 'Map-Reduce', minTier: 3 },
] as const

const TIER_RANK: Record<ScopeTierKey, number> = {
  pilot: 0,
  standard: 1,
  comprehensive: 2,
  deep_web: 3,
}

const MAX_PARTICLES = 136
const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5))

interface OrbitalSeed {
  idx: number
  ringSlot: number
  baseAngle: number
  speed: number
  tiltX: number
  tiltY: number
  size: number
  twinklePhase: number
  paletteIdx: number
  radialJitter: number
  // Live animated physical state
  alpha: number
  curRadius: number
  pushX: number
  pushY: number
  velX: number
  velY: number
  r: number
  g: number
  b: number
}

interface SonarRipple {
  x: number
  y: number
  radius: number
  maxRadius: number
  alpha: number
  rgb: [number, number, number]
}

interface DataComet {
  angle: number
  progress: number // 0 -> 1 inward to core
  speed: number
  startR: number
  rgb: [number, number, number]
}

function createParticlePool(): OrbitalSeed[] {
  const pool: OrbitalSeed[] = []
  for (let i = 0; i < MAX_PARTICLES; i++) {
    // Deterministic harmonious pseudo-random sequence (no jitter on re-mount)
    const h1 = Math.sin(i * 12.9898 + 4.1414) * 43758.5453
    const f1 = h1 - Math.floor(h1)
    const h2 = Math.sin(i * 78.233 + 1.919) * 24634.6345
    const f2 = h2 - Math.floor(h2)
    const h3 = Math.sin(i * 39.425 + 7.731) * 19283.4712
    const f3 = h3 - Math.floor(h3)

    const ringSlot = i < 10 ? 0 : i < 32 ? 1 : i < 72 ? 2 : 3
    const dir = ringSlot % 2 === 0 ? 1 : -1
    pool.push({
      idx: i,
      ringSlot,
      baseAngle: i * GOLDEN_ANGLE,
      speed: dir * (0.24 + (3 - ringSlot) * 0.09 + f1 * 0.14),
      tiltX: (ringSlot === 0 ? 0.56 : ringSlot === 1 ? -0.44 : ringSlot === 2 ? 0.36 : -0.28) + (f2 - 0.5) * 0.22,
      tiltY: (ringSlot === 0 ? 0.24 : ringSlot === 1 ? 0.48 : ringSlot === 2 ? -0.42 : 0.32) + (f3 - 0.5) * 0.2,
      size: ringSlot === 0 ? 2.8 + f1 * 1.6 : 1.55 + f1 * 1.9,
      twinklePhase: f2 * Math.PI * 2,
      paletteIdx: i % 5,
      radialJitter: (f3 - 0.5) * 0.18,
      alpha: 0,
      curRadius: 16,
      pushX: 0,
      pushY: 0,
      velX: 0,
      velY: 0,
      r: 156,
      g: 184,
      b: 218,
    })
  }
  return pool
}

function MorandiAstrolabeCanvas({
  tier,
  formation,
  en,
  isPreviewHover,
  etaLabel,
  kickerLabel,
  onToggleFormation,
}: {
  tier: ScopeTierKey
  formation: 'orbit' | 'vortex'
  en: boolean
  isPreviewHover: boolean
  etaLabel: string
  kickerLabel: string
  onToggleFormation: () => void
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const tierRef = useRef<ScopeTierKey>(tier)
  const formationRef = useRef<'orbit' | 'vortex'>(formation)
  const poolRef = useRef<OrbitalSeed[] | null>(null)
  const ripplesRef = useRef<SonarRipple[]>([])
  const cometsRef = useRef<DataComet[]>([])
  const pointerRef = useRef<{ x: number; y: number; active: boolean; normX: number; normY: number }>({
    x: 0,
    y: 0,
    active: false,
    normX: 0,
    normY: 0,
  })
  const gyroRef = useRef<{ rx: number; ry: number; vortexBlend: number; coreRgb: [number, number, number] }>({
    rx: 0,
    ry: 0,
    vortexBlend: 0,
    coreRgb: [...TIER_TELEMETRY[tier].coreRgb],
  })
  const [interacted, setInteracted] = useState(false)

  // Sync refs immediately without tearing down RAF loop
  useEffect(() => {
    const prev = tierRef.current
    tierRef.current = tier
    if (prev !== tier) {
      const canvas = canvasRef.current
      if (canvas) {
        const rect = canvas.getBoundingClientRect()
        const spec = TIER_TELEMETRY[tier]
        ripplesRef.current.push({
          x: rect.width * 0.5,
          y: rect.height * 0.5,
          radius: 12,
          maxRadius: Math.max(rect.width, rect.height) * 0.62,
          alpha: 0.72,
          rgb: spec.coreRgb,
        })
      }
    }
  }, [tier])

  useEffect(() => {
    formationRef.current = formation
  }, [formation])

  const triggerPulse = useCallback((clientX?: number, clientY?: number, playAudio = true) => {
    const canvas = canvasRef.current
    if (!canvas) return
    const rect = canvas.getBoundingClientRect()
    const x = typeof clientX === 'number' ? clientX - rect.left : rect.width * 0.5
    const y = typeof clientY === 'number' ? clientY - rect.top : rect.height * 0.5
    const spec = TIER_TELEMETRY[tierRef.current]
    const maxR = Math.max(rect.width, rect.height) * 0.66

    ripplesRef.current.push({
      x,
      y,
      radius: 6,
      maxRadius: maxR,
      alpha: 0.85,
      rgb: spec.coreRgb,
    })
    // Secondary delayed harmonic halo
    ripplesRef.current.push({
      x,
      y,
      radius: 1,
      maxRadius: maxR * 0.78,
      alpha: 0.45,
      rgb: spec.palette[1] || spec.coreRgb,
    })

    // Physically impulse nearby particles outward on harmonic springs
    const pool = poolRef.current
    if (pool) {
      const cx = rect.width * 0.5
      const cy = rect.height * 0.5
      for (let i = 0; i < spec.particleCount; i++) {
        const p = pool[i]
        const approxX = cx + Math.cos(p.baseAngle) * p.curRadius
        const approxY = cy + Math.sin(p.baseAngle) * p.curRadius * 0.72
        const dx = approxX - x
        const dy = approxY - y
        const dist = Math.hypot(dx, dy) || 1
        if (dist < 145) {
          const force = (1 - dist / 145) * 9.5
          p.velX += (dx / dist) * force
          p.velY += (dy / dist) * force
        }
      }
    }

    if (playAudio) {
      playSound('scope.select', { pitchIndex: TIER_RANK[tierRef.current] })
    }
    setInteracted(true)
  }, [])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    if (!poolRef.current) {
      poolRef.current = createParticlePool()
    }
    const pool = poolRef.current

    const prefersReduced =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

    let width = 330
    let height = 286
    let dpr = Math.min(window.devicePixelRatio || 1, 2)

    const resize = () => {
      const rect = canvas.getBoundingClientRect()
      if (rect.width < 10 || rect.height < 10) return
      width = rect.width
      height = rect.height
      dpr = Math.min(window.devicePixelRatio || 1, 2)
      canvas.width = Math.round(width * dpr)
      canvas.height = Math.round(height * dpr)
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    }

    resize()
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(resize) : null
    ro?.observe(canvas)

    let rafId = 0
    let lastTs = performance.now()
    let elapsed = 0
    let cometTimer = 0
    let autoSonarTimer = 0

    const drawFrame = (dt: number) => {
      elapsed += dt
      const spec = TIER_TELEMETRY[tierRef.current]
      const cx = width * 0.5
      const cy = height * 0.5
      const maxOrbitR = Math.min(width, height) * 0.43
      const ptr = pointerRef.current
      const gyro = gyroRef.current

      // Smoothly interpolate 3D tilt, formation morph & Morandi core glow RGB
      const targetRx = ptr.active ? ptr.normY * 0.34 : Math.sin(elapsed * 0.42) * 0.1
      const targetRy = ptr.active ? ptr.normX * 0.38 : Math.cos(elapsed * 0.34) * 0.12
      const smooth = Math.min(1, dt * 4.5)
      gyro.rx += (targetRx - gyro.rx) * smooth
      gyro.ry += (targetRy - gyro.ry) * smooth

      const targetVortex = formationRef.current === 'vortex' ? 1 : 0
      gyro.vortexBlend += (targetVortex - gyro.vortexBlend) * Math.min(1, dt * 5.2)

      for (let c = 0; c < 3; c++) {
        gyro.coreRgb[c] += (spec.coreRgb[c] - gyro.coreRgb[c]) * Math.min(1, dt * 4.0)
      }
      const [cr, cg, cb] = gyro.coreRgb.map((v) => Math.round(v))

      // Periodic ambient sonar wave for deep_web & comprehensive
      autoSonarTimer += dt
      const sonarInterval = tierRef.current === 'deep_web' ? 2.5 : tierRef.current === 'comprehensive' ? 4.2 : 99
      if (!prefersReduced && autoSonarTimer >= sonarInterval) {
        autoSonarTimer = 0
        ripplesRef.current.push({
          x: cx,
          y: cy,
          radius: 14,
          maxRadius: maxOrbitR * 1.24,
          alpha: 0.34,
          rgb: spec.coreRgb,
        })
      }

      // Spawn gentle inward knowledge comets
      cometTimer += dt
      const cometInterval =
        tierRef.current === 'deep_web'
          ? 0.24
          : tierRef.current === 'comprehensive'
            ? 0.52
            : tierRef.current === 'standard'
              ? 0.95
              : 1.8
      if (!prefersReduced && cometTimer >= cometInterval && cometsRef.current.length < 18) {
        cometTimer = 0
        const pal = spec.palette[Math.floor(Math.random() * spec.palette.length)]
        cometsRef.current.push({
          angle: Math.random() * Math.PI * 2,
          progress: 0,
          speed: 0.42 + Math.random() * 0.35,
          startR: maxOrbitR * (0.76 + Math.random() * 0.34),
          rgb: pal,
        })
      }

      ctx.clearRect(0, 0, width, height)

      // 1. Painterly Nocturnal Morandi Nebula Aura (soft radial clouds inside canvas)
      const bgAura = ctx.createRadialGradient(cx, cy, 4, cx, cy, maxOrbitR * 1.42)
      bgAura.addColorStop(0, `rgba(${cr}, ${cg}, ${cb}, 0.24)`)
      bgAura.addColorStop(0.46, `rgba(${cr}, ${cg}, ${cb}, 0.08)`)
      bgAura.addColorStop(1, 'rgba(14, 14, 22, 0)')
      ctx.fillStyle = bgAura
      ctx.fillRect(0, 0, width, height)

      // Secondary opposing Morandi cloud for watercolor depth
      const palAlt = spec.palette[spec.palette.length - 1]
      const secAura = ctx.createRadialGradient(
        cx - maxOrbitR * 0.52,
        cy + maxOrbitR * 0.46,
        2,
        cx - maxOrbitR * 0.52,
        cy + maxOrbitR * 0.46,
        maxOrbitR * 0.95
      )
      secAura.addColorStop(0, `rgba(${palAlt[0]}, ${palAlt[1]}, ${palAlt[2]}, 0.14)`)
      secAura.addColorStop(1, 'rgba(14, 14, 22, 0)')
      ctx.fillStyle = secAura
      ctx.fillRect(0, 0, width, height)

      // 2. Delicate 3D-Projected Armillary Orbital Rings (fade gracefully when in vortex mode)
      const ringVisibility = 1 - gyro.vortexBlend * 0.72
      if (ringVisibility > 0.04) {
        for (let rIdx = 0; rIdx < spec.ringCount; rIdx++) {
          const frac = (rIdx + 1) / (spec.ringCount + 0.18)
          const rRadius = maxOrbitR * (0.34 + frac * 0.68)
          const tiltAngle = (rIdx % 2 === 0 ? 1 : -1) * (0.28 + rIdx * 0.13) + gyro.ry * 0.55
          const squashY = Math.max(0.32, Math.min(0.92, 0.58 + (rIdx % 2 === 0 ? 0.12 : -0.08) + gyro.rx * 0.45))

          ctx.save()
          ctx.translate(cx, cy)
          ctx.rotate(tiltAngle)
          ctx.beginPath()
          ctx.ellipse(0, 0, rRadius, rRadius * squashY, 0, 0, Math.PI * 2)
          ctx.strokeStyle = `rgba(${cr}, ${cg}, ${cb}, ${(0.22 - rIdx * 0.032) * ringVisibility})`
          ctx.lineWidth = rIdx === 0 ? 1.15 : 0.85
          if (rIdx === spec.ringCount - 1 && spec.ringCount > 2) {
            ctx.setLineDash([3, 5])
          }
          ctx.stroke()
          ctx.restore()
        }
      }

      // 3. Expanding Acoustic Sonar Ripple Waves
      for (let i = ripplesRef.current.length - 1; i >= 0; i--) {
        const rip = ripplesRef.current[i]
        rip.radius += dt * 112
        const life = 1 - rip.radius / rip.maxRadius
        if (life <= 0) {
          ripplesRef.current.splice(i, 1)
          continue
        }
        ctx.beginPath()
        ctx.arc(rip.x, rip.y, rip.radius, 0, Math.PI * 2)
        ctx.strokeStyle = `rgba(${rip.rgb[0]}, ${rip.rgb[1]}, ${rip.rgb[2]}, ${(rip.alpha * life * life).toFixed(3)})`
        ctx.lineWidth = 1.6 * life + 0.4
        ctx.stroke()
      }

      // 4. Compute 3D Projected Positions of All Active Particles (Spring Morph Orbit <-> Vortex)
      const projected: Array<{
        seed: OrbitalSeed
        x: number
        y: number
        z: number
        scale: number
        alpha: number
      }> = []

      const activeCount = spec.particleCount
      for (let i = 0; i < MAX_PARTICLES; i++) {
        const p = pool[i]
        const isActive = i < activeCount
        const targetAlpha = isActive ? 1 : 0
        p.alpha += (targetAlpha - p.alpha) * Math.min(1, dt * (isActive ? 4.4 : 6.0))
        if (p.alpha < 0.015) continue

        // Smooth color morphing toward current tier palette
        const targetCol = spec.palette[p.paletteIdx % spec.palette.length]
        p.r += (targetCol[0] - p.r) * Math.min(1, dt * 4.5)
        p.g += (targetCol[1] - p.g) * Math.min(1, dt * 4.5)
        p.b += (targetCol[2] - p.b) * Math.min(1, dt * 4.5)

        // Target radius in Orbital Armillary mode
        const clampedSlot = Math.min(p.ringSlot, spec.ringCount - 1)
        const slotFrac = (clampedSlot + 1) / (spec.ringCount + 0.18)
        const orbitR = maxOrbitR * (0.34 + slotFrac * 0.68) * (1 + p.radialJitter)

        // Target radius in Golden Spiral Vortex mode
        const spiralT = Math.sqrt((i + 1) / Math.max(1, activeCount))
        const vortexR = maxOrbitR * (0.18 + spiralT * 0.88)

        const targetR = orbitR * (1 - gyro.vortexBlend) + vortexR * gyro.vortexBlend
        p.curRadius += (targetR - p.curRadius) * Math.min(1, dt * 5.2)

        const theta =
          p.baseAngle +
          elapsed * p.speed * (1 + gyro.vortexBlend * 0.55) +
          gyro.vortexBlend * spiralT * 2.4

        // 3D coordinates on inclined orbital plane (flattens slightly into spiral disc in vortex mode)
        const incScale = 1 - gyro.vortexBlend * 0.65
        const ox = Math.cos(theta) * p.curRadius
        const oyRaw = Math.sin(theta) * p.curRadius
        const oy = oyRaw * Math.cos(p.tiltX * incScale + gyro.rx)
        const oz = oyRaw * Math.sin(p.tiltX * incScale + gyro.rx) + ox * Math.sin(p.tiltY * incScale + gyro.ry) * 0.45

        // Gentle spring-damped ripple displacement
        p.pushX += p.velX
        p.pushY += p.velY
        p.velX *= Math.pow(0.08, dt)
        p.velY *= Math.pow(0.08, dt)
        p.pushX *= Math.pow(0.06, dt)
        p.pushY *= Math.pow(0.06, dt)

        // Subtle magnetic gravity eddy around pointer
        let screenX = cx + ox + p.pushX
        let screenY = cy + oy + p.pushY
        if (ptr.active) {
          const dx = ptr.x - screenX
          const dy = ptr.y - screenY
          const dist = Math.hypot(dx, dy)
          if (dist > 6 && dist < 96) {
            const pull = (1 - dist / 96) * 11
            screenX += (dx / dist) * pull
            screenY += (dy / dist) * pull
          }
        }

        const depthNorm = (oz / Math.max(1, maxOrbitR) + 1.2) / 2.4 // ~0.1 to 1.0
        const scale = 0.68 + depthNorm * 0.62
        const twinkle = 0.78 + 0.22 * Math.sin(elapsed * 2.2 + p.twinklePhase)

        projected.push({
          seed: p,
          x: screenX,
          y: screenY,
          z: oz,
          scale,
          alpha: p.alpha * twinkle * (0.45 + depthNorm * 0.55),
        })
      }

      // Sort back-to-front so foreground orbs glide cleanly over background ones
      projected.sort((a, b) => a.z - b.z)

      // 5. Delicate Constellation Filaments (Core spokes in Pilot, Cross-Cluster chords in Wide)
      if (tierRef.current === 'pilot') {
        for (const item of projected) {
          const midX = (cx + item.x) * 0.5 + (item.y - cy) * 0.14
          const midY = (cy + item.y) * 0.5 - (item.x - cx) * 0.14
          ctx.beginPath()
          ctx.moveTo(cx, cy)
          ctx.quadraticCurveTo(midX, midY, item.x, item.y)
          ctx.strokeStyle = `rgba(${Math.round(item.seed.r)}, ${Math.round(item.seed.g)}, ${Math.round(item.seed.b)}, ${(0.24 * item.alpha).toFixed(3)})`
          ctx.lineWidth = 0.9
          ctx.stroke()
        }
      } else {
        // Connect luminous neighboring knowledge clusters without visual noise
        const maxLinks = tierRef.current === 'deep_web' ? 42 : 26
        const linkDist = tierRef.current === 'deep_web' ? 44 : 58
        let linksDrawn = 0
        for (let i = 0; i < projected.length && linksDrawn < maxLinks; i += 2) {
          const a = projected[i]
          for (let j = i + 1; j < projected.length && linksDrawn < maxLinks; j++) {
            const b = projected[j]
            const d = Math.hypot(a.x - b.x, a.y - b.y)
            if (d < linkDist) {
              const strength = (1 - d / linkDist) * Math.min(a.alpha, b.alpha) * 0.26
              ctx.beginPath()
              ctx.moveTo(a.x, a.y)
              ctx.lineTo(b.x, b.y)
              ctx.strokeStyle = `rgba(${cr}, ${cg}, ${cb}, ${strength.toFixed(3)})`
              ctx.lineWidth = 0.75
              ctx.stroke()
              linksDrawn++
            }
          }
        }
      }

      // 6. Interactive Magnetic Pointer Constellation Filaments!
      if (ptr.active) {
        const ptrHalo = ctx.createRadialGradient(ptr.x, ptr.y, 1, ptr.x, ptr.y, 44)
        ptrHalo.addColorStop(0, `rgba(${cr}, ${cg}, ${cb}, 0.26)`)
        ptrHalo.addColorStop(1, 'rgba(0,0,0,0)')
        ctx.fillStyle = ptrHalo
        ctx.beginPath()
        ctx.arc(ptr.x, ptr.y, 44, 0, Math.PI * 2)
        ctx.fill()

        let hooked = 0
        for (let i = projected.length - 1; i >= 0 && hooked < 7; i--) {
          const item = projected[i]
          const d = Math.hypot(item.x - ptr.x, item.y - ptr.y)
          if (d < 92) {
            const op = (1 - d / 92) * 0.56 * item.alpha
            ctx.beginPath()
            ctx.moveTo(ptr.x, ptr.y)
            ctx.lineTo(item.x, item.y)
            ctx.strokeStyle = `rgba(${Math.round(item.seed.r)}, ${Math.round(item.seed.g)}, ${Math.round(item.seed.b)}, ${op.toFixed(3)})`
            ctx.lineWidth = 0.95
            ctx.stroke()
            hooked++
          }
        }
      }

      // 7. Inward Converging Knowledge Comets (evidence flowing into synthesis core)
      for (let i = cometsRef.current.length - 1; i >= 0; i--) {
        const comet = cometsRef.current[i]
        comet.progress += dt * comet.speed
        if (comet.progress >= 1) {
          cometsRef.current.splice(i, 1)
          continue
        }
        const ease = 1 - Math.pow(1 - comet.progress, 2.2)
        const rNow = comet.startR * (1 - ease)
        const rTail = comet.startR * (1 - Math.max(0, ease - 0.14))
        const swirlAngle = comet.angle + ease * 0.9
        const tailAngle = comet.angle + Math.max(0, ease - 0.14) * 0.9
        const hx = cx + Math.cos(swirlAngle) * rNow
        const hy = cy + Math.sin(swirlAngle) * rNow * 0.72
        const tx = cx + Math.cos(tailAngle) * rTail
        const ty = cy + Math.sin(tailAngle) * rTail * 0.72
        const op = Math.sin(comet.progress * Math.PI) * 0.85

        const grad = ctx.createLinearGradient(tx, ty, hx, hy)
        grad.addColorStop(0, `rgba(${comet.rgb[0]}, ${comet.rgb[1]}, ${comet.rgb[2]}, 0)`)
        grad.addColorStop(1, `rgba(${comet.rgb[0]}, ${comet.rgb[1]}, ${comet.rgb[2]}, ${op.toFixed(3)})`)
        ctx.beginPath()
        ctx.moveTo(tx, ty)
        ctx.lineTo(hx, hy)
        ctx.strokeStyle = grad
        ctx.lineWidth = 1.6
        ctx.lineCap = 'round'
        ctx.stroke()
      }

      // 8. Draw Central Breathing Morandi Synthesis Core (layered between back & front particles)
      const corePulse = 1 + Math.sin(elapsed * 2.1) * 0.08
      const coreOuter = ctx.createRadialGradient(cx, cy, 2, cx, cy, 34 * corePulse)
      coreOuter.addColorStop(0, `rgba(${cr}, ${cg}, ${cb}, 0.56)`)
      coreOuter.addColorStop(0.45, `rgba(${cr}, ${cg}, ${cb}, 0.18)`)
      coreOuter.addColorStop(1, 'rgba(0,0,0,0)')
      ctx.fillStyle = coreOuter
      ctx.beginPath()
      ctx.arc(cx, cy, 34 * corePulse, 0, Math.PI * 2)
      ctx.fill()

      // Inner crystal core ring + bright pearl center
      ctx.beginPath()
      ctx.arc(cx, cy, 10.5 * corePulse, 0, Math.PI * 2)
      ctx.strokeStyle = `rgba(${cr}, ${cg}, ${cb}, 0.58)`
      ctx.lineWidth = 1.15
      ctx.stroke()

      ctx.beginPath()
      ctx.arc(cx, cy, 4.6, 0, Math.PI * 2)
      ctx.fillStyle = '#faf6ee'
      ctx.fill()

      // 9. Draw Luminous Morandi Star-Particles
      for (const item of projected) {
        const pr = Math.round(item.seed.r)
        const pg = Math.round(item.seed.g)
        const pb = Math.round(item.seed.b)
        const rad = item.seed.size * item.scale

        // Soft outer watercolor halo
        const haloR = rad * 3.1
        const glow = ctx.createRadialGradient(item.x, item.y, 0.2, item.x, item.y, haloR)
        glow.addColorStop(0, `rgba(${pr}, ${pg}, ${pb}, ${(0.52 * item.alpha).toFixed(3)})`)
        glow.addColorStop(1, `rgba(${pr}, ${pg}, ${pb}, 0)`)
        ctx.fillStyle = glow
        ctx.beginPath()
        ctx.arc(item.x, item.y, haloR, 0, Math.PI * 2)
        ctx.fill()

        // Crisp luminous star center
        ctx.beginPath()
        ctx.arc(item.x, item.y, rad, 0, Math.PI * 2)
        ctx.fillStyle = `rgba(${Math.min(255, pr + 38)}, ${Math.min(255, pg + 38)}, ${Math.min(255, pb + 38)}, ${(0.95 * item.alpha).toFixed(3)})`
        ctx.fill()
      }
    }

    // Seed initial state immediately so frame 1 is richly populated (not fading in from empty!)
    const initSpec = TIER_TELEMETRY[tierRef.current]
    for (let i = 0; i < initSpec.particleCount; i++) {
      const p = pool[i]
      p.alpha = 1
      const col = initSpec.palette[p.paletteIdx % initSpec.palette.length]
      p.r = col[0]
      p.g = col[1]
      p.b = col[2]
      const clampedSlot = Math.min(p.ringSlot, initSpec.ringCount - 1)
      const slotFrac = (clampedSlot + 1) / (initSpec.ringCount + 0.18)
      p.curRadius = Math.min(width, height) * 0.43 * (0.34 + slotFrac * 0.68) * (1 + p.radialJitter)
    }

    // Draw one immediate static frame even if reduced motion is active
    drawFrame(0.016)

    if (!prefersReduced) {
      const tick = (now: number) => {
        if (!document.hidden) {
          const dt = Math.min(0.05, Math.max(0.004, (now - lastTs) / 1000))
          drawFrame(dt)
        }
        lastTs = now
        rafId = window.requestAnimationFrame(tick)
      }
      rafId = window.requestAnimationFrame(tick)
    }

    return () => {
      if (rafId) window.cancelAnimationFrame(rafId)
      ro?.disconnect()
    }
  }, [])

  const handlePointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const rect = event.currentTarget.getBoundingClientRect()
    const x = event.clientX - rect.left
    const y = event.clientY - rect.top
    pointerRef.current = {
      x,
      y,
      active: true,
      normX: ((x / Math.max(1, rect.width)) - 0.5) * 2,
      normY: ((y / Math.max(1, rect.height)) - 0.5) * 2,
    }
  }

  const handlePointerLeave = () => {
    pointerRef.current.active = false
  }

  return (
    <div className="sandbox-astrolabe-stage">
      <div className="sandbox-astrolabe-overlay-top">
        <span className={`sandbox-tier-pill is-${tier}`}>
          {kickerLabel}
          {isPreviewHover && <em className="sandbox-preview-tag">{en ? 'Preview' : '预览'}</em>}
        </span>
        <span className="sandbox-eta tabular-nums">{etaLabel}</span>
      </div>

      <canvas
        ref={canvasRef}
        className="sandbox-astrolabe-canvas"
        aria-label={en ? 'Interactive Morandi research constellation sandbox' : '交互式研究星盘沙盘'}
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
        onClick={(event) => triggerPulse(event.clientX, event.clientY, true)}
      />

      <div className="sandbox-astrolabe-overlay-bottom">
        <span className={`sandbox-play-hint ${interacted ? 'is-soft' : ''}`}>
          {en ? 'Click ripple · Hover gravity' : '轻点涟漪 · 悬停引力'}
        </span>

        <div className="sandbox-play-controls">
          <button
            type="button"
            className="sandbox-play-pill"
            onClick={(event) => {
              event.stopPropagation()
              playSound('ui.toggle', { pitchIndex: formation === 'orbit' ? 1 : 0 })
              onToggleFormation()
              setInteracted(true)
            }}
            title={en ? 'Morph between Armillary Orbit and Spiral Vortex' : '切换星轨 / 星旋形态'}
          >
            <span>{formation === 'orbit' ? (en ? 'Vortex' : '星旋') : (en ? 'Orbit' : '星轨')}</span>
          </button>
          <button
            type="button"
            className="sandbox-play-pill is-accent"
            onClick={(event) => {
              event.stopPropagation()
              triggerPulse(undefined, undefined, true)
            }}
            title={en ? 'Emit sonar pulse wave' : '释放脉冲涟漪'}
          >
            <span>{en ? 'Pulse' : '脉冲'}</span>
          </button>
        </div>
      </div>
    </div>
  )
}

export default function ResearchMissionSandbox({
  value,
  hoveredTier = null,
  understanding,
  previewCurrent,
  busy,
  starting,
  cannotSubmit,
  planRef,
  onChange,
  onPreview,
  onOpenAdvanced,
}: ResearchMissionSandboxProps) {
  const locale = useLocale()
  const en = locale === 'en'
  const [dockTab, setDockTab] = useState<'sandbox' | 'plan'>('sandbox')
  const [formation, setFormation] = useState<'orbit' | 'vortex'>('orbit')

  // Automatically bring Plan Preview into view inside the right dock when preview completes
  useEffect(() => {
    if (understanding && previewCurrent) {
      setDockTab('plan')
    }
  }, [understanding, previewCurrent])

  const selectedTier: ScopeTierKey = useMemo(() => {
    const contractTier = previewCurrent
      ? normalizeScopeTier((understanding?.scope_contract as { tier?: string } | undefined)?.tier)
      : null
    if (contractTier) return contractTier
    const inferred = inferActiveScopeTier(value)
    if (inferred !== 'auto') return inferred
    const hint = detectQueryScopeHint(value.query)
    if (hint) return hint.tier
    return 'standard'
  }, [value, understanding, previewCurrent])

  const displayTier: ScopeTierKey = dockTab === 'sandbox' && hoveredTier ? hoveredTier : selectedTier
  const isPreviewHover = displayTier !== selectedTier
  const deepWeb = displayTier === 'deep_web'
  const tierRank = TIER_RANK[displayTier]
  const baseSpec = TIER_TELEMETRY[displayTier]

  const contract = (!isPreviewHover && previewCurrent ? understanding?.scope_contract : undefined) as
    | {
        target_discovered_urls?: number | null
        target_fetched_pages?: number | null
        crawl_waves?: number | null
        queries_per_wave?: number | null
        fetch_concurrency?: number | null
      }
    | undefined

  const estimate = !isPreviewHover && displayTier === 'deep_web'
    ? estimateDeepWebScope(value.queryDraft.targetSourceCap) : null
  const discovered = contract?.target_discovered_urls ?? estimate?.discovered ?? baseSpec.discovered
  const fetched = contract?.target_fetched_pages ?? estimate?.fetched ?? baseSpec.fetched
  const waves = contract?.crawl_waves ?? estimate?.waves ?? baseSpec.waves
  const concurrency = contract?.fetch_concurrency ?? baseSpec.concurrency

  const activeEngines = useMemo(() => {
    const enabled = ENGINE_CONSTELLATION.filter((e) => tierRank >= e.minTier)
    return value.useInternal
      ? [...enabled, { id: 'local_rag', label: 'Local RAG', minTier: 0 }]
      : enabled
  }, [tierRank, value.useInternal])

  const { data: llmInfo } = useQuery<{ provider?: string; model?: string } | null>({
    queryKey: ['studio-rail-llm-status'],
    enabled: !deepWeb,
    queryFn: async () => {
      const res = await fetch('/api/v1/config/llm')
      return res.ok ? ((await res.json()) as { provider?: string; model?: string }) : null
    },
    staleTime: 30_000,
  })

  const costEstimate = useMemo(() => {
    // A page target does not imply a token ceiling or a reliable cost.
    if (deepWeb) return null
    const spec = SCOPE_TIERS.find((item) => item.id === displayTier)
    const tokens = (!isPreviewHover && value.budgetLimits?.max_total_tokens) || spec?.budget.max_total_tokens || 80_000
    return { ...estimateResearchCost(llmInfo?.provider, llmInfo?.model, tokens), tokensK: Math.round(tokens / 1000) }
  }, [deepWeb, displayTier, isPreviewHover, value.budgetLimits, llmInfo])

  const planSummary = costEstimate
    ? en
      ? `Will sweep ~${discovered} pages across ${waves} wave(s), deep-read ${fetched} primary sources, estimated ${baseSpec.etaEn} (${costEstimate.usdRange}).`
      : `本次将分 ${waves} 轮并发扫源约 ${discovered} 页、精读 ${fetched} 篇核心文献，预计 ${baseSpec.etaZh}，预估成本 ${costEstimate.cnyRange}。`
    : en
      ? `Plan up to ${waves} search rounds to find ${discovered} candidate URLs and retrieve text from ${fetched} pages. Check claims against the sources before citing them.`
      : `计划用最多 ${waves} 轮检索发现 ${discovered} 个候选网址，目标获取 ${fetched} 页正文。引用前会核对原文。`

  const resolution = previewCurrent ? understanding?.delivery_resolution : null

  return (
    <aside
      className={`studio-obsidian-sandbox is-tier-${displayTier}`}
      data-cindy-spot=""
      aria-label={en ? 'Interactive Execution Sandbox' : '实时执行沙盘与计划预览'}
    >
      {/* Top Dock Switcher (Astrolabe Sandbox vs Live Plan Preview) */}
      <div className="sandbox-top-bar">
        <div className="sandbox-kicker">
          <i className="sandbox-live-dot" aria-hidden="true" />
          <span>{en ? 'SANDBOX' : '推演沙盘'}</span>
        </div>

        <div className="sandbox-mode-pills" role="tablist" aria-label={en ? 'Sandbox view' : '沙盘视图切换'}>
          <button
            type="button"
            role="tab"
            aria-selected={dockTab === 'sandbox'}
            className={dockTab === 'sandbox' ? 'is-active' : ''}
            onClick={() => {
              playSound('ui.tab')
              setDockTab('sandbox')
            }}
          >
            {en ? 'Astrolabe' : '星盘'}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={dockTab === 'plan'}
            className={dockTab === 'plan' ? 'is-active' : ''}
            onClick={() => {
              playSound('ui.tab')
              setDockTab('plan')
            }}
          >
            <span>{en ? 'Plan' : '计划核对'}</span>
            {understanding && <em className={`sandbox-plan-dot ${previewCurrent ? 'is-ready' : ''}`} />}
          </button>
        </div>
      </div>

      {dockTab === 'plan' && understanding ? (
        <div className="sandbox-plan-pane cindy-view-enter">
          {understanding.slots.scale && (
            <div className="sandbox-scale-box">
              <label>
                <span>{t('规模与补充约束')}</span>
                <textarea
                  value={value.queryDraft.constraints}
                  rows={2}
                  maxLength={1500}
                  disabled={starting}
                  placeholder={t('如员工至少 500 人。留空时沿用研究问题的表述。')}
                  onChange={(e) =>
                    onChange({
                      ...value,
                      queryDraft: { ...value.queryDraft, constraints: e.target.value },
                    })
                  }
                />
              </label>
              <button
                type="button"
                className="sandbox-ghost-btn"
                disabled={cannotSubmit || previewCurrent}
                onClick={() => {
                  playSound('ui.click')
                  onPreview()
                }}
              >
                {t('更新研究计划')}
              </button>
            </div>
          )}

          {previewCurrent ? (
            <div className="sandbox-understanding-host">
              <div className="sandbox-plain-brief">
                <strong>{en ? 'Plain-Language Brief' : '一句人话确认'}</strong>
                <p>{planSummary}</p>
              </div>
              <UnderstandingSummary value={understanding} focusRef={planRef} variant="rail" />
              {resolution && onOpenAdvanced && (
                <button
                  type="button"
                  className="sandbox-ghost-btn"
                  disabled={busy}
                  onClick={() => onOpenAdvanced('report')}
                >
                  {t('调整本次交付')}
                </button>
              )}
              {!value.organizationDraft.enabled && !!understanding.context_candidates?.length && (
                <div className="sandbox-candidates">
                  <span>{t('你指的是哪些对象？')}</span>
                  {understanding.context_candidates.map((item) => (
                    <label key={item.entity_id}>
                      <input
                        type="checkbox"
                        checked={value.queryDraft.referenceIds.includes(item.entity_id)}
                        onChange={(event) =>
                          onChange({
                            ...value,
                            queryDraft: {
                              ...value.queryDraft,
                              referenceIds: event.target.checked
                                ? [...value.queryDraft.referenceIds, item.entity_id]
                                : value.queryDraft.referenceIds.filter((id) => id !== item.entity_id),
                            },
                          })
                        }
                      />
                      <span>{item.name}</span>
                    </label>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <p className="sandbox-stale-note">
              {busy ? t('正在更新计划…') : t('选择已更新，可重新预览。')}
            </p>
          )}
        </div>
      ) : (
        <div className="sandbox-live-pane cindy-view-enter">
          {/* Interactive 60fps Morandi Particle Astrolabe */}
          <MorandiAstrolabeCanvas
            tier={displayTier}
            formation={formation}
            en={en}
            isPreviewHover={isPreviewHover}
            etaLabel={en ? baseSpec.etaEn : baseSpec.etaZh}
            kickerLabel={en ? baseSpec.kickerEn : baseSpec.kickerZh}
            onToggleFormation={() => setFormation((prev) => (prev === 'orbit' ? 'vortex' : 'orbit'))}
          />

          {/* Clean 2×2 Frosted Glass Telemetry Tiles (ZERO Horizontal Bars!) */}
          <div className="sandbox-kpi-tiles tabular-nums">
            <div className="sandbox-kpi-tile is-sage">
              <strong>{discovered}</strong>
              <span>{en ? 'Candidate URLs' : '候选网址'}</span>
            </div>
            <div className="sandbox-kpi-tile is-mist">
              <strong>{fetched}</strong>
              <span>{en ? 'Page text target' : '正文目标'}</span>
            </div>
            <div className="sandbox-kpi-tile is-rose">
              <strong>
                {waves}
                <small>×{concurrency}</small>
              </strong>
              <span>{en ? 'Waves · Conc' : '波次 · 并发'}</span>
            </div>
            {costEstimate ? (
              <div className="sandbox-kpi-tile is-sand" title={`${costEstimate.tokensK}k tokens`}>
                <strong>{en ? costEstimate.usdRange : costEstimate.cnyRange}</strong>
                <span>{en ? `Est. Cost · ${costEstimate.tokensK}k tok` : `预估花费 · ${costEstimate.tokensK}k`}</span>
              </div>
            ) : (
              <div className="sandbox-kpi-tile is-sand">
                <strong>{value.budgetLimits?.max_total_tokens.toLocaleString('en-US') ?? (en ? 'Unlimited' : '无上限')}</strong>
                <span>{en ? 'Total token limit' : '总 Token 上限'}</span>
              </div>
            )}
          </div>

          {/* Quiet Luminous Active-Only Engine Capsule Strip (ZERO Dead Gray Clutter) */}
          <div className="sandbox-engines-section">
            <div className="sandbox-engines-head">
              <span>{en ? 'ACTIVE ENGINES' : '已激活引擎'}</span>
              <strong className="tabular-nums">{activeEngines.length}</strong>
            </div>
            <div className="sandbox-engine-pills">
              {activeEngines.map((eng) => (
                <span
                  key={eng.id}
                  className={`sandbox-eng-chip is-on ${eng.id === 'local_rag' ? 'is-rag' : ''}`}
                >
                  <i aria-hidden="true" />
                  <span>{eng.label}</span>
                </span>
              ))}
            </div>
          </div>

          {/* Quick Action Footer when Plan not yet previewed */}
          {!understanding && (
            <div className="sandbox-foot-cta">
              <button
                type="button"
                className="sandbox-preview-btn cindy-press"
                disabled={cannotSubmit || busy}
                onClick={() => {
                  playSound('ui.click')
                  onPreview()
                }}
              >
                <Icon name="sparkles" size={13} />
                <span>{busy && !starting ? t('预览中…') : (en ? 'Run Live Plan Preview' : '生成结构化计划预览')}</span>
              </button>
            </div>
          )}
        </div>
      )}
    </aside>
  )
}
