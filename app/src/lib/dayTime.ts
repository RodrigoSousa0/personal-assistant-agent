import type { Key } from "@/i18n"

// Time in the owner's zone. Everything the app shows about "today" is measured in `/me.zone`, not
// in the browser's: a laptop in another zone must still show the owner's day (AGENTS.md: display
// in Europe/Brussels, resolve against the source's zone).

const HOUR = 3_600_000

/** True for an instant (`2026-11-24T14:00:00Z`); a date-only value (`2026-12-24`) has no time. */
export function isInstant(value: string): boolean {
  return value.includes("T")
}

/** How far the zone's wall clock is ahead of UTC at this instant, in ms (DST included). */
export function zoneOffsetMs(at: Date, zone: string): number {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: zone,
    hourCycle: "h23",
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "numeric",
    minute: "numeric",
    second: "numeric",
  }).formatToParts(at)
  const n = (type: string) => Number(parts.find((p) => p.type === type)?.value)
  const local = Date.UTC(n("year"), n("month") - 1, n("day"), n("hour"), n("minute"), n("second"))
  return local - Math.floor(at.getTime() / 1000) * 1000
}

/** The instant the zone's wall clock reads `hour`:00 on a calendar day (`YYYY-MM-DD`). */
export function zonedTime(date: string, hour: number, zone: string): Date {
  const [y, m, d] = date.split("-").map(Number)
  const guess = Date.UTC(y ?? 1970, (m ?? 1) - 1, d ?? 1, hour)
  // Offsets change at 02:00 or 03:00 local, so one correction settles away from a change; a second
  // makes it exact where the guess straddled one.
  const first = guess - zoneOffsetMs(new Date(guess), zone)
  return new Date(guess - zoneOffsetMs(new Date(first), zone))
}

/** The instant a zone's calendar day starts. */
export function zonedMidnight(date: string, zone: string): Date {
  return zonedTime(date, 0, zone)
}

export function addDays(date: string, days: number): string {
  const [y, m, d] = date.split("-").map(Number)
  return new Date(Date.UTC(y ?? 1970, (m ?? 1) - 1, (d ?? 1) + days)).toISOString().slice(0, 10)
}

export interface DayWindow {
  start: Date
  end: Date
  /** 23, 24 or 25: the day's real length. */
  hours: number
}

/** The owner's day, 00:00 to 24:00 in the zone: 25 hours on 25 Oct 2026, 23 on 29 Mar 2026. */
export function dayWindow(date: string, zone: string): DayWindow {
  const start = zonedMidnight(date, zone)
  const end = zonedMidnight(addDays(date, 1), zone)
  return { start, end, hours: Math.round((end.getTime() - start.getTime()) / HOUR) }
}

/** Where an instant sits along the day, 0 to 1, or null when it is another day. */
export function dayFraction(at: Date, window: DayWindow): number | null {
  const span = window.end.getTime() - window.start.getTime()
  const offset = at.getTime() - window.start.getTime()
  return offset < 0 || offset >= span ? null : offset / span
}

/** The hour (0 to 23) on the owner's wall clock. */
export function localHour(now: Date, zone: string): number {
  const hour = new Intl.DateTimeFormat("en-US", { timeZone: zone, hour: "numeric", hourCycle: "h23" })
    .formatToParts(now)
    .find((p) => p.type === "hour")?.value
  return Number(hour ?? 0) % 24
}

/** The greeting for the owner's hour. The words are per language in the string tables. */
export function greetingKey(hour: number): Key {
  if (hour >= 5 && hour < 12) return "greetMorning"
  if (hour >= 12 && hour < 18) return "greetAfternoon"
  return "greetEvening"
}

/** The zone's calendar date (`YYYY-MM-DD`) of an instant. */
export function zonedDate(at: Date, zone: string): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: zone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(at)
  const n = (type: string) => parts.find((p) => p.type === type)?.value ?? ""
  return `${n("year")}-${n("month")}-${n("day")}`
}
