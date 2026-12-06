import type { Task } from "@/api/types"
import type { Language, T } from "@/i18n"

const locale = (language: Language) => (language === "pt" ? "pt-PT" : "en-GB")

function dateOnly(value: string): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(value)
}

/** A stored value as the owner reads it: a date-only value ("2026-12-24") as a day, else as sent. */
export function valueText(value: string, zone: string, language: Language): string {
  return dateOnly(value) ? formatDay(value, zone, language) : value
}

/** "Thu 24 Dec" for a date-only value or an instant, in the owner's zone. */
export function formatDay(value: string, zone: string, language: Language): string {
  // A date-only value has no zone: read it at noon UTC and format in UTC so it never shifts a day.
  const date = new Date(dateOnly(value) ? `${value}T12:00:00Z` : value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat(locale(language), {
    weekday: "short",
    day: "numeric",
    month: "short",
    timeZone: dateOnly(value) ? "UTC" : zone,
  })
    .format(date)
    .replace(/\./g, "")
}

export function formatTime(value: string, zone: string, language: Language): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat(locale(language), {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZone: zone,
  }).format(date)
}

/** "Thu 24 Dec, 14:00" for an instant. */
export function formatInstant(value: string, zone: string, language: Language): string {
  if (dateOnly(value)) return formatDay(value, zone, language)
  return `${formatDay(value, zone, language)}, ${formatTime(value, zone, language)}`
}

/** "€112.00" from integer minor units; the currency's own scale decides the divisor (JPY has none). */
export function formatMoney(minor: number, currency: string, language: Language): string {
  const format = new Intl.NumberFormat(locale(language), { style: "currency", currency })
  return format.format(minor / 10 ** (format.resolvedOptions().maximumFractionDigits ?? 2))
}

/** "2 h 50 min", the same in both languages. */
export function formatDuration(minutes: number): string {
  const h = Math.floor(minutes / 60)
  const m = minutes % 60
  return h === 0 ? `${m} min` : m === 0 ? `${h} h` : `${h} h ${m} min`
}

/** The due line of a task card: "by Thu 24 Dec", "at 14:00", or "date not certain". */
export function formatDue(
  task: Pick<Task, "due" | "due_is" | "due_uncertain">,
  zone: string,
  language: Language,
  t: T,
  now: Date = new Date(),
): string {
  if (task.due_uncertain) return t("dateNotCertain")
  if (task.due === null) return t("noDate")
  if (task.due_is === "by") return t("dueBy", { when: formatDay(task.due, zone, language) })
  if (dateOnly(task.due)) return t("dueAt", { when: formatDay(task.due, zone, language) })
  const sameDay = formatDay(task.due, zone, language) === formatDay(now.toISOString(), zone, language)
  return t("dueAt", {
    when: sameDay ? formatTime(task.due, zone, language) : formatInstant(task.due, zone, language),
  })
}
