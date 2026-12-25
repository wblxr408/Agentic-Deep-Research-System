/**
 * useSSE Hook: manages Server-Sent Events connection for live research streaming.
 *
 * Optimizations & Security (PRF-24, A2AB-04 / SEC-11):
 * - rAF / 50ms batched flush into React state (eliminates O(N^2) per-frame copies)
 * - Adjacent report_chunk / report_draft_chunk coalescing inside the pending queue
 * - Clean silent reconnect on `lease_expired` (re-presents fresh credentials)
 * - Tracks `Last-Event-ID` & `gapVersion` for deterministic `delivery_gap` recovery
 * - Capped jittered exponential backoff on transient transport errors
 */

import { useState, useEffect, useRef, useCallback } from 'react'

export interface SSEvent {
  type: string
  data: Record<string, unknown>
  timestamp?: string
  id?: string
}

export interface SSEState {
  events: SSEvent[]
  status: 'connecting' | 'connected' | 'disconnected' | 'error'
  error: string | null
}

export interface UseSSEResult {
  events: SSEvent[]
  status: string
  error: string | null
  clearEvents: () => void
  /** Increments whenever the backend signals a `delivery_gap` so callers can refetch authoritative state. */
  gapVersion: number
  /** Most recent SSE event id received (for diagnostics / replay cursors). */
  lastEventId: string | null
  /** Number of clean silent reconnects performed due to finite SSE lease rotation (A2AB-04). */
  leaseReconnectCount: number
}

const EVENT_TYPES = [
  'connected',
  'agent_start',
  'agent_complete',
  'agent_end',
  'agent_error',
  'thought',
  'tool_start',
  'tool_call',
  'tool_complete',
  'tool_result',
  'tool_error',
  'state_update',
  'reflection',
  'replan_diff',
  'web_crawl_wave',
  'iteration_decision',
  'approval_request',
  'report_chunk',
  'report_draft_chunk',
  'report_citation',
  'lease_expired',
  'done',
  'workflow_error',
  'workflow_start',
  'control_update',
] as const

const MAX_BUFFER_EVENTS = 2500
const MAX_RETRY_ATTEMPTS = 8
const FLUSH_FALLBACK_MS = 50
const COALESCE_CHUNK_TYPES = new Set<string>(['report_chunk', 'report_draft_chunk'])

function appendBatched(base: SSEvent[], incoming: SSEvent[]): SSEvent[] {
  if (incoming.length === 0) return base
  const merged = base.slice()
  for (const event of incoming) {
    const prev = merged.length > 0 ? merged[merged.length - 1] : null
    if (
      prev &&
      COALESCE_CHUNK_TYPES.has(event.type) &&
      prev.type === event.type &&
      typeof prev.data.chunk === 'string' &&
      typeof event.data.chunk === 'string' &&
      prev.data.execution_id === event.data.execution_id &&
      !event.data.delivery_gap
    ) {
      merged[merged.length - 1] = {
        ...event,
        data: {
          ...event.data,
          chunk: prev.data.chunk + event.data.chunk,
        },
      }
    } else if (
      prev &&
      prev.type === 'web_crawl_wave' &&
      event.type === 'web_crawl_wave' &&
      prev.data.wave === event.data.wave &&
      prev.data.phase !== 'wave_complete' &&
      !event.data.delivery_gap
    ) {
      // Coalesce rapid live crawl ticks within the same wave while preserving wave milestones.
      merged[merged.length - 1] = event
    } else {
      merged.push(event)
    }
  }
  return merged.length > MAX_BUFFER_EVENTS
    ? merged.slice(merged.length - MAX_BUFFER_EVENTS)
    : merged
}

export function useSSE(
  sessionId: string | null,
  runKey = '',
  enabled = true
): UseSSEResult {
  const feedKey = `${sessionId || ''}|${runKey}`
  const [feed, setFeed] = useState<{ key: string; events: SSEvent[] }>({ key: feedKey, events: [] })
  const events = feed.key === feedKey ? feed.events : []
  const [status, setStatus] = useState<string>('disconnected')
  const [error, setError] = useState<string | null>(null)
  const [gapVersion, setGapVersion] = useState<number>(0)
  const [lastEventId, setLastEventId] = useState<string | null>(null)
  const [leaseReconnectCount, setLeaseReconnectCount] = useState<number>(0)

  const eventSourceRef = useRef<EventSource | null>(null)
  const completedRef = useRef(false)
  const errorCountRef = useRef(0)
  const lastEventIdRef = useRef<string | null>(null)
  const pendingRef = useRef<SSEvent[]>([])
  const rafIdRef = useRef<number | null>(null)
  const fallbackTimerRef = useRef<number | null>(null)
  const reconnectTimerRef = useRef<number | null>(null)

  const cancelScheduledFlush = useCallback(() => {
    if (rafIdRef.current !== null && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
      window.cancelAnimationFrame(rafIdRef.current)
      rafIdRef.current = null
    }
    if (fallbackTimerRef.current !== null) {
      window.clearTimeout(fallbackTimerRef.current)
      fallbackTimerRef.current = null
    }
  }, [])

  const clearEvents = useCallback(() => {
    pendingRef.current = []
    cancelScheduledFlush()
    setFeed({ key: feedKey, events: [] })
    setError(null)
    setGapVersion(0)
    setLastEventId(null)
    setLeaseReconnectCount(0)
    lastEventIdRef.current = null
    completedRef.current = false
    errorCountRef.current = 0
  }, [feedKey, cancelScheduledFlush])

  useEffect(() => {
    let active = true

    const clearReconnectTimer = () => {
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current)
        reconnectTimerRef.current = null
      }
    }

    const closeCurrentSource = () => {
      if (eventSourceRef.current) {
        eventSourceRef.current.close()
        eventSourceRef.current = null
      }
    }

    const flushPending = () => {
      cancelScheduledFlush()
      if (!active || pendingRef.current.length === 0) return
      const batch = pendingRef.current
      pendingRef.current = []
      setFeed((previous) => {
        const base = previous.key === feedKey ? previous.events : []
        return { key: feedKey, events: appendBatched(base, batch) }
      })
    }

    const scheduleFlush = () => {
      if (rafIdRef.current !== null || fallbackTimerRef.current !== null) return
      if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
        rafIdRef.current = window.requestAnimationFrame(() => {
          rafIdRef.current = null
          flushPending()
        })
      }
      // Background tabs throttle rAF; guarantee bounded <=50ms flush.
      fallbackTimerRef.current = window.setTimeout(() => {
        fallbackTimerRef.current = null
        flushPending()
      }, FLUSH_FALLBACK_MS)
    }

    const enqueue = (event: SSEvent, immediate = false) => {
      if (!active) return
      if (typeof event.data.session_id === 'string' && event.data.session_id !== sessionId) return
      if (runKey && typeof event.data.execution_id === 'string' && event.data.execution_id !== runKey) return

      const pending = pendingRef.current
      const prev = pending.length > 0 ? pending[pending.length - 1] : null
      if (
        prev &&
        COALESCE_CHUNK_TYPES.has(event.type) &&
        prev.type === event.type &&
        typeof prev.data.chunk === 'string' &&
        typeof event.data.chunk === 'string' &&
        prev.data.execution_id === event.data.execution_id &&
        !event.data.delivery_gap
      ) {
        pending[pending.length - 1] = {
          ...event,
          data: {
            ...event.data,
            chunk: prev.data.chunk + event.data.chunk,
          },
        }
      } else {
        pending.push(event)
      }

      if (event.data.delivery_gap === true) {
        setGapVersion((v) => v + 1)
      }

      if (immediate) {
        flushPending()
      } else {
        scheduleFlush()
      }
    }

    if (!sessionId || !enabled) {
      pendingRef.current = []
      cancelScheduledFlush()
      clearReconnectTimer()
      closeCurrentSource()
      setStatus('disconnected')
      setError(null)
      completedRef.current = false
      errorCountRef.current = 0
      return
    }

    completedRef.current = false
    errorCountRef.current = 0
    lastEventIdRef.current = null
    setLastEventId(null)

    const buildStreamUrl = () => {
      const base = `/api/v1/research/stream/${encodeURIComponent(sessionId)}`
      const cursor = lastEventIdRef.current
      return cursor ? `${base}?last_event_id=${encodeURIComponent(cursor)}` : base
    }

    const openConnection = (silentReconnect = false) => {
      if (!active || completedRef.current) return
      clearReconnectTimer()
      closeCurrentSource()

      if (!silentReconnect) {
        setStatus('connecting')
        setError(null)
      }

      const eventSource = new EventSource(buildStreamUrl())
      eventSourceRef.current = eventSource

      eventSource.onopen = () => {
        if (!active || eventSourceRef.current !== eventSource) return
        errorCountRef.current = 0
        setStatus('connected')
        setError(null)
      }

      eventSource.onmessage = (event) => {
        if (!active || eventSourceRef.current !== eventSource) return
        if (event.lastEventId) {
          lastEventIdRef.current = event.lastEventId
          setLastEventId(event.lastEventId)
        }
        try {
          const data = JSON.parse(event.data)
          enqueue({ type: 'message', data, timestamp: new Date().toISOString(), id: event.lastEventId || undefined })
        } catch {
          // Ignore non-JSON keepalive comments
        }
      }

      EVENT_TYPES.forEach((type) => {
        eventSource.addEventListener(type, (event: MessageEvent) => {
          if (!active || eventSourceRef.current !== eventSource) return
          if (event.lastEventId) {
            lastEventIdRef.current = event.lastEventId
            setLastEventId(event.lastEventId)
          }
          try {
            const data = JSON.parse(event.data)
            if (typeof data.session_id === 'string' && data.session_id !== sessionId) return
            if (runKey && typeof data.execution_id === 'string' && data.execution_id !== runKey) return

            // A2AB-04 finite SSE lease rotation: silently reconnect with fresh credentials & cursor.
            if (type === 'lease_expired' || data.reason === 'lease_expired') {
              if (typeof data.last_event_id === 'string' && data.last_event_id) {
                lastEventIdRef.current = data.last_event_id
                setLastEventId(data.last_event_id)
              }
              errorCountRef.current = 0
              setLeaseReconnectCount((count) => count + 1)
              closeCurrentSource()
              reconnectTimerRef.current = window.setTimeout(() => openConnection(true), 120)
              return
            }

            const isTerminal = type === 'done' || type === 'workflow_error'
            if (isTerminal) {
              completedRef.current = true
              clearReconnectTimer()
              closeCurrentSource()
              setStatus('disconnected')
            }

            const retainedTime = typeof data.timestamp === 'string' ? data.timestamp : undefined
            const timestamp =
              retainedTime && !/(?:Z|[+-]\d{2}:\d{2})$/i.test(retainedTime)
                ? `${retainedTime}Z`
                : retainedTime
            enqueue(
              {
                type,
                data,
                timestamp: timestamp || new Date().toISOString(),
                id: event.lastEventId || undefined,
              },
              isTerminal || data.delivery_gap === true
            )
          } catch {
            enqueue({
              type,
              data: { raw: event.data },
              timestamp: new Date().toISOString(),
              id: event.lastEventId || undefined,
            })
          }
        })
      })

      eventSource.onerror = () => {
        if (!active || completedRef.current || eventSourceRef.current !== eventSource) return
        closeCurrentSource()
        errorCountRef.current += 1
        setStatus('error')
        setError('SSE connection error')
        if (errorCountRef.current <= MAX_RETRY_ATTEMPTS) {
          const baseDelay = Math.min(15000, 1000 * 2 ** (errorCountRef.current - 1))
          const jittered = Math.round(baseDelay * (0.75 + Math.random() * 0.5))
          reconnectTimerRef.current = window.setTimeout(() => {
            openConnection(false)
          }, jittered)
        }
      }
    }

    openConnection(false)

    return () => {
      active = false
      pendingRef.current = []
      cancelScheduledFlush()
      clearReconnectTimer()
      closeCurrentSource()
      completedRef.current = false
      setStatus('disconnected')
    }
  }, [sessionId, runKey, feedKey, enabled, cancelScheduledFlush])

  return {
    events,
    status,
    error,
    clearEvents,
    gapVersion,
    lastEventId,
    leaseReconnectCount,
  }
}
