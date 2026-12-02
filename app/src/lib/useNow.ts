import { useEffect, useRef, useState } from "react"
import type { T } from "@/i18n"

/** The current time, re-read every `ms` while the page is mounted. Reads `Date.now()` so tests can
 * move the clock. With `until` (epoch ms, or null for none) it stops ticking once that instant
 * has passed: a clock with nothing left to count needs no timer. */
export function useNow(ms = 1000, until?: number | null): Date {
  const [now, setNow] = useState(() => new Date())
  const live = until === undefined || (until !== null && now.getTime() < until)
  useEffect(() => {
    if (!live) return
    setNow(new Date())
    const timer = window.setInterval(() => setNow(new Date()), ms)
    return () => window.clearInterval(timer)
  }, [ms, live])
  return now
}

export interface Countdown {
  remainingMs: number
  /** 1 to 0 as the time runs out: the expiry ring "empties as time runs out" (Hyaline 07). */
  fraction: number
  expired: boolean
}

/** Time left until an instant. The ring's full length is how long was left when the app first saw
 * the deadline: the server does not say when a window opened, so the app never invents one. */
export function useCountdown(deadline: string): Countdown {
  const end = new Date(deadline).getTime()
  const now = useNow(1000, Number.isNaN(end) ? null : end)
  const first = useRef<{ deadline: string; total: number } | null>(null)
  const remainingMs = Number.isNaN(end) ? 0 : Math.max(0, end - now.getTime())
  if (first.current === null || first.current.deadline !== deadline) {
    first.current = { deadline, total: Math.max(remainingMs, 1) }
  }
  return {
    remainingMs,
    fraction: Math.min(1, remainingMs / first.current.total),
    expired: remainingMs <= 0,
  }
}

/** "14:52" under an hour, "3 h 5 min" beyond, "2 d 4 h" beyond a day. */
export function formatLeft(ms: number, t: T): string {
  const total = Math.floor(ms / 1000)
  const days = Math.floor(total / 86400)
  const hours = Math.floor((total % 86400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  if (days > 0) return t("leftDaysHours", { d: days, h: hours })
  if (hours > 0) return t("leftHoursMinutes", { h: hours, m: minutes })
  return `${minutes}:${String(total % 60).padStart(2, "0")}`
}
