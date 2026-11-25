import { useCallback, useEffect, useRef, useState } from "react"
import { api, ApiError } from "./client"

export const POLL_MS = 5000

export interface Resource<T> {
  /** `loading` until the first answer; `error` only when nothing has loaded yet. */
  status: "loading" | "ready" | "error"
  data: T | null
  error: ApiError | null
  /** True when an earlier answer is shown and the latest refresh failed. */
  partial: boolean
  retry: () => void
}

interface Held<T> {
  path: string | null
  data: T | null
  error: ApiError | null
}

/** Reads one route and re-reads it every 5 s while the tab is visible (stops when hidden). */
export function useResource<T>(path: string | null): Resource<T> {
  const [held, setHeld] = useState<Held<T>>({ path, data: null, error: null })
  const alive = useRef(0)

  const load = useCallback(async () => {
    if (path === null) return
    const ticket = alive.current
    try {
      const data = await api<T>(path)
      if (ticket === alive.current) setHeld({ path, data, error: null })
    } catch (caught) {
      if (ticket !== alive.current) return
      const error = caught instanceof ApiError ? caught : new ApiError(0, "source_unavailable", "")
      setHeld((now) => ({ path, data: now.path === path ? now.data : null, error }))
    }
  }, [path])

  useEffect(() => {
    alive.current += 1
    if (path === null) return
    void load()
    const tick = () => {
      if (document.visibilityState === "visible") void load()
    }
    const timer = window.setInterval(tick, POLL_MS)
    document.addEventListener("visibilitychange", tick)
    return () => {
      alive.current += 1
      window.clearInterval(timer)
      document.removeEventListener("visibilitychange", tick)
    }
  }, [path, load])

  const mine = held.path === path
  const data = mine ? held.data : null
  const error = mine ? held.error : null
  return {
    status: data !== null ? "ready" : error !== null ? "error" : "loading",
    data,
    error,
    partial: data !== null && error !== null,
    retry: () => void load(),
  }
}
