import { useI18n } from "@/i18n"
import { dayFraction, dayWindow, isInstant, zonedTime } from "@/lib/dayTime"
import { formatTime } from "@/lib/format"
import { useNow } from "@/lib/useNow"
import type { Inbox, Task, Today } from "@/api/types"
import { SectionTitle } from "./ui"

interface Mark {
  key: string
  at: Date
  kind: "calendar" | "task" | "approval"
  label: string | null
}

// The kind is carried by shape first (circle, square, diamond) and by colour second, and the list
// below says it in words, so nothing depends on the picture or on colour.
const shapes = {
  calendar: "rounded-full bg-info",
  task: "rounded-xs bg-warning",
  approval: "rotate-45 rounded-[2px] bg-danger",
} as const

/** The marks of one day: calendar starts, task dues that are instants, approval expiries. A
 * date-only due has no hour, so it has no mark. */
export function dayMarks(today: Today | null, tasks: Task[], inbox: Inbox | null, now: number = Date.now()): Mark[] {
  const marks: Mark[] = []
  for (const [index, item] of (today?.sections.find((s) => s.kind === "calendar")?.items ?? []).entries()) {
    if (item.at !== null) marks.push({ key: `cal-${index}`, at: new Date(item.at), kind: "calendar", label: item.text })
  }
  for (const task of tasks) {
    if (task.due !== null && isInstant(task.due)) {
      marks.push({ key: `task-${task.id}`, at: new Date(task.due), kind: "task", label: task.title })
    }
  }
  // An approval that already expired is no longer "expiring": it has no mark.
  for (const approval of (inbox?.items ?? []).filter((a) => new Date(a.expires_at).getTime() > now)) {
    marks.push({ key: `approval-${approval.id}`, at: new Date(approval.expires_at), kind: "approval", label: approval.preview })
  }
  return marks.filter((m) => !Number.isNaN(m.at.getTime())).sort((a, b) => a.at.getTime() - b.at.getTime())
}

const kindKeys = { calendar: "markCalendar", task: "markTask", approval: "markApproval" } as const

/**
 * "Today at a glance": the owner's day from 00:00 to 24:00 in their zone (25 hours on 25 Oct 2026,
 * 23 on 29 Mar 2026), a "now" marker, and a mark per item. The same items are listed below as text,
 * so the picture is a summary and never the only place a fact is shown.
 */
export function Timeline(props: { date: string; zone: string; marks: Mark[] }) {
  const { t, language } = useI18n()
  const now = useNow(60_000)
  const win = dayWindow(props.date, props.zone)
  const place = (at: Date) => {
    const fraction = dayFraction(at, win)
    return fraction === null ? null : Math.round(fraction * 10000) / 100
  }
  const here = place(now)
  const todays = props.marks.filter((m) => place(m.at) !== null)
  return (
    <section className="hy-glass hy-glass--card hy-stack gap-3 p-4 md:p-5" aria-labelledby="glance-title">
      <SectionTitle id="glance-title">{t("glance")}</SectionTitle>
      <div className="relative mx-1 h-11" data-testid="timeline" data-hours={win.hours}>
        <div className="absolute inset-x-0 top-[13px] h-0.5 rounded-full bg-line" />
        {[0, 6, 12, 18].map((hour) => {
          const at = hour === 0 ? win.start : zonedTime(props.date, hour, props.zone)
          return (
            <span key={hour} className="absolute top-[13px] flex -translate-x-1/2 flex-col items-center" style={{ left: `${place(at) ?? 0}%` }} aria-hidden="true">
              <span className="h-1.5 w-px bg-[var(--line-strong)]" />
              <span className="hy-meta mt-1 font-mono">{String(hour).padStart(2, "0")}</span>
            </span>
          )
        })}
        {here !== null ? (
          <span
            className="absolute top-0.5 h-6 w-0.5 -translate-x-1/2 rounded-full bg-ink"
            style={{ left: `${here}%` }}
            data-testid="now-marker"
            title={t("now")}
            aria-hidden="true"
          />
        ) : null}
        {todays.map((mark) => (
          <span
            key={mark.key}
            data-testid="mark"
            data-kind={mark.kind}
            className={`absolute top-2 size-3 -translate-x-1/2 ring-2 ring-[var(--surface)] ${shapes[mark.kind]}`}
            style={{ left: `${place(mark.at)}%` }}
            aria-hidden="true"
          />
        ))}
      </div>
      {todays.length === 0 ? (
        <p className="hy-secondary text-ink-muted">{t("glanceEmpty")}</p>
      ) : (
        <ul className="hy-stack gap-2 border-t border-line pt-3" aria-label={t("glance")}>
          {todays.map((mark) => (
            <li key={mark.key} className="flex items-baseline gap-3 text-sm text-ink">
              <span className="hy-num w-11 shrink-0 font-mono text-ink-muted">{formatTime(mark.at.toISOString(), props.zone, language)}</span>
              <span className="min-w-0 flex-1 break-words">{mark.label ?? t("hidden")}</span>
              <span className="hy-meta shrink-0">{t(kindKeys[mark.kind])}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
