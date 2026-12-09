import { useCallback, useEffect, useRef, useState } from "react"
import { reportAnswered, reportRead } from "@/lib/reach"
import { api, ApiError } from "./client"

export const POLL_MS = 5000

export interface Resource<T> {
  /** `loading` until the first answer; `error` only when nothing has loaded yet. */
  status: "loading" | "ready" | "error"
  data: T | null
  error: ApiError | null
  /** True when an earlier answer is shown and the latest refresh failed. */
  partial: boolean
  /** Re-reads now; settles when that read has answered (or failed). */
  retry: () => Promise<void>
}

interface Held<T> {
  path: string | null
  data: T | null
  error: ApiError | null
}

// Every mounted resource re-reads when this fires: the header's Refresh button, and after an
// action, so a screen never shows what the action just changed from an older answer.
const listeners = new Set<() => void>()

/** Re-read every route the visible screens use, now. */
export function refreshAll(): void {
  for (const listener of [...listeners]) listener()
}

/**
 * Reads one route and re-reads it every `pollMs` (5 s) while the tab is visible (stops when hidden);
 * `pollMs=null` reads once, then only on retry or refreshAll (a route whose read costs a network call).
 * One read of a route is in flight at a time: a slow answer is waited for, never overlapped by the
 * next tick. A forced re-read (retry, refresh) starts a new one and drops the older answer.
 */
export function useResource<T>(path: string | null, pollMs: number | null = POLL_MS): Resource<T> {
  const [held, setHeld] = useState<Held<T>>({ path, data: null, error: null })
  const alive = useRef(0)
  const inflight = useRef<number | null>(null)
  const sequence = useRef(0)
  const shown = useRef<string | null>(null)

  const load = useCallback(async () => {
    if (path === null || inflight.current !== null) return
    const ticket = alive.current
    const mine = ++sequence.current
    inflight.current = mine
    try {
      const data = await api<T>(path)
      reportRead(true)
      // Same route and JSON as the state on screen: skip the update so an unchanged poll renders
      // nothing (an updater returning the old state still costs React a render).
      const key = `${path}\n${JSON.stringify(data)}`
      if (ticket === alive.current && key !== shown.current) {
        shown.current = key
        setHeld({ path, data, error: null })
      }
    } catch (caught) {
      if (ticket !== alive.current) return
      shown.current = null
      const error = caught instanceof ApiError ? caught : new ApiError(0, "source_unavailable", "")
      if (error.status === 0) reportRead(false)
      else reportAnswered()
      setHeld((now) => ({ path, data: now.path === path ? now.data : null, error }))
    } finally {
      if (inflight.current === mine) inflight.current = null
    }
  }, [path])

  const force = useCallback(() => {
    // A newer ticket makes the open read's answer stale; clearing the flag lets the new read start.
    alive.current += 1
    inflight.current = null
    return load()
  }, [load])

  useEffect(() => {
    alive.current += 1
    inflight.current = null
    if (path === null) return
    void load()
    const tick = () => {
      if (document.visibilityState === "visible") void load()
    }
    const timer = pollMs === null ? 0 : window.setInterval(tick, pollMs)
    if (pollMs !== null) document.addEventListener("visibilitychange", tick)
    listeners.add(force)
    return () => {
      alive.current += 1
      inflight.current = null
      window.clearInterval(timer)
      document.removeEventListener("visibilitychange", tick)
      listeners.delete(force)
    }
  }, [path, load, force, pollMs])

  const mine = held.path === path
  const data = mine ? held.data : null
  const error = mine ? held.error : null
  return {
    status: data !== null ? "ready" : error !== null ? "error" : "loading",
    data,
    error,
    partial: data !== null && error !== null,
    retry: force,
  }
}
