import type { Memory, Task } from "@/api/types"
import type { T } from "@/i18n"
import { zonedDate } from "@/lib/dayTime"

const LOCALE = "en-GB"

function dateOnly(value: string): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(value)
}

/** A stored value as the owner reads it: a date as a day, an ISO instant as day and time, else as sent. */
export function valueText(value: string, zone: string): string {
  if (dateOnly(value)) return formatDay(value, zone)
  return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(value) && !Number.isNaN(Date.parse(value)) ? formatInstant(value, zone) : value
}

/** "Thu 24 Dec" for a date-only value or an instant, in the owner's zone. */
export function formatDay(value: string, zone: string): string {
  // A date-only value has no zone: read it at noon UTC and format in UTC so it never shifts a day.
  const date = new Date(dateOnly(value) ? `${value}T12:00:00Z` : value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat(LOCALE, {
    weekday: "short",
    day: "numeric",
    month: "short",
    timeZone: dateOnly(value) ? "UTC" : zone,
  })
    .format(date)
    .replace(/\./g, "")
}

export function formatTime(value: string, zone: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat(LOCALE, {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZone: zone,
  }).format(date)
}

/** "Thu 24 Dec, 14:00" for an instant. */
export function formatInstant(value: string, zone: string): string {
  if (dateOnly(value)) return formatDay(value, zone)
  return `${formatDay(value, zone)}, ${formatTime(value, zone)}`
}

/** "€112.00" from integer minor units; the currency's own scale decides the divisor (JPY has none). */
export function formatMoney(minor: number, currency: string): string {
  const format = new Intl.NumberFormat(LOCALE, { style: "currency", currency })
  return format.format(minor / 10 ** (format.resolvedOptions().maximumFractionDigits ?? 2))
}

/** "2 h 50 min". */
export function formatDuration(minutes: number): string {
  const h = Math.floor(minutes / 60)
  const m = minutes % 60
  return h === 0 ? `${m} min` : m === 0 ? `${h} h` : `${h} h ${m} min`
}

/** Whole days from today to the task's due day in the owner's zone (negative when past); null with
 * no date. */
export function dueDayOffset(task: Pick<Task, "due">, zone: string, now: Date = new Date()): number | null {
  if (task.due === null) return null
  const dueDay = dateOnly(task.due) ? task.due : zonedDate(new Date(task.due), zone)
  const days = Math.round((Date.parse(`${dueDay}T12:00:00Z`) - Date.parse(`${zonedDate(now, zone)}T12:00:00Z`)) / 86_400_000)
  return Number.isNaN(days) ? null : days
}

/** How far a task's due day is from today, in the owner's zone: "today", "in 3 days", "2 days
 * late". Null with no certain date, or more than two weeks ahead (the date alone says enough). */
export function dueDistance(
  task: Pick<Task, "due" | "due_uncertain">,
  zone: string,
  t: T,
  now: Date = new Date(),
): { text: string; late: boolean } | null {
  if (task.due_uncertain) return null
  const days = dueDayOffset(task, zone, now)
  if (days === null || days > 14) return null
  if (days < 0) return { text: days === -1 ? t("dueLateOne") : t("dueLateDays", { n: -days }), late: true }
  if (days === 0) return { text: t("dueInToday"), late: false }
  return { text: days === 1 ? t("dueInTomorrow") : t("dueInDays", { n: days }), late: false }
}

/** The due line of a task card: "by Thu 24 Dec", "on Tue 22 Dec", "at 14:00", or "date not certain". */
export function formatDue(
  task: Pick<Task, "due" | "due_is" | "due_uncertain">,
  zone: string,
  t: T,
  now: Date = new Date(),
): string {
  if (task.due_uncertain) return t("dateNotCertain")
  if (task.due === null) return t("noDate")
  if (task.due_is === "by") return t("dueBy", { when: formatDay(task.due, zone) })
  if (dateOnly(task.due)) return t("dueOn", { when: formatDay(task.due, zone) })
  const sameDay = formatDay(task.due, zone) === formatDay(now.toISOString(), zone)
  return t("dueAt", {
    when: sameDay ? formatTime(task.due, zone) : formatInstant(task.due, zone),
  })
}

/** A saved language preference is stored as its code ("pt"); the owner reads the language's name. */
export function readableNotes(memory: Memory, t: T): Memory {
  const named = (code: string): string => {
    try {
      return new Intl.DisplayNames(["en"], { type: "language" }).of(code) ?? code
    } catch {
      return code // not a language code: shown as stored
    }
  }
  return {
    ...memory,
    notes: memory.notes.map((n) => (n.language && n.text ? { ...n, text: t("noteLanguage", { name: named(n.text) }) } : n)),
  }
}
