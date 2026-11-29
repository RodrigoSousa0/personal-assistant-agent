import { CalendarClock, ShieldCheck, Sparkles, TriangleAlert, Lightbulb } from "lucide-react"
import { useReducedMotion } from "motion/react"
import type { CSSProperties } from "react"
import { Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDue } from "@/lib/format"
import { focusDeadline, type Focus } from "@/lib/today"
import { hrefFor } from "@/lib/route"
import { formatLeft, useCountdown } from "@/lib/useNow"
import { useFeatures } from "@/state/features"
import { Ring } from "./Ring"
import { TaskActions } from "./TaskActions"
import { Waiting } from "./Waiting"

const eyebrows: Record<Focus["kind"], Key> = {
  approval: "focusApproval",
  proposal: "focusProposal",
  overdue: "overdue",
  due_today: "dueToday",
}

/**
 * The one thing that needs the owner most (the rules are in `pickFocus`). An instant deadline gets
 * the ring, which empties as time runs out; a date-only due shows its day and no ring, never an
 * invented time. The beam turns only around an open approval, and not under reduced motion.
 */
export function FocusCard(props: { focus: Focus | null; waiting?: number; onReview: (actionId: string) => void }) {
  const { t, language, zone } = useI18n()
  const { lan } = useApp()
  const { features } = useFeatures()
  const reduced = useReducedMotion()
  const { focus } = props
  const deadline = focus === null ? null : focusDeadline(focus)
  const left = useCountdown(deadline ?? "")

  if (focus === null) {
    // Nothing to put first, but something below (a held change, a source to fix) still waits: the
    // card never says "nothing needs you" while the list below it has rows.
    const something = (props.waiting ?? 0) > 0
    return (
      <section className="hy-glass hy-glass--card hy-pad--sm hy-cell gap-4 md:p-5" aria-labelledby="focus-title" data-testid="focus-card">
        <span className="hy-list__icon hy-list__icon--positive" aria-hidden="true">
          <Sparkles />
        </span>
        <div className="hy-stack gap-1">
          <h2 className="hy-title" id="focus-title">
            {something ? t("focusWaitingTitle") : t("todayEmptyTitle")}
          </h2>
          {something ? null : <p className="hy-secondary">{t("todayEmptyBody")}</p>}
        </div>
      </section>
    )
  }

  const task = focus.kind === "approval" ? null : focus.task
  const title = focus.kind === "approval" ? focus.approval.preview : focus.kind === "proposal" ? focus.task.title : (task?.title ?? focus.item.text)
  const Icon = focus.kind === "approval" ? ShieldCheck : focus.kind === "proposal" ? Lightbulb : focus.kind === "overdue" ? TriangleAlert : CalendarClock
  const beam = focus.kind === "approval" && !reduced
  const style = beam ? ({ "--hy-tone": "var(--accent)" } as CSSProperties) : undefined
  const due = task ? formatDue(task, zone, language, t) : null

  return (
    <section
      className={`hy-glass hy-glass--card hy-pad--sm hy-stack gap-4 md:p-5${beam ? " hy-beam" : ""}`}
      style={style}
      aria-labelledby="focus-title"
      data-testid="focus-card"
      data-focus={focus.kind}
    >
      <div className="hy-cell items-start gap-4">
        {deadline !== null ? (
          <Ring
            fraction={left.fraction}
            label={left.expired ? t("expired") : t("timeLeft", { left: formatLeft(left.remainingMs, t) })}
          />
        ) : (
          <span className="hy-list__icon" aria-hidden="true">
            <Icon />
          </span>
        )}
        <div className="hy-grow hy-stack min-w-0 gap-1">
          <p className="hy-label text-ink-muted">{t(eyebrows[focus.kind])}</p>
          <h2 className="hy-title break-words" id="focus-title">
            <Text value={title} />
          </h2>
          {deadline !== null ? (
            <p className="hy-secondary">{left.expired ? t("expired") : t("timeLeft", { left: formatLeft(left.remainingMs, t) })}</p>
          ) : due ? (
            <p className="hy-secondary">{due}</p>
          ) : null}
        </div>
      </div>
      {focus.kind === "approval" ? (
        lan ? (
          <Waiting feature="lanApproval" />
        ) : features.approvals === "on" ? (
          <div className="hy-row gap-2">
            <button type="button" className="hy-btn hy-btn--primary min-h-12 md:min-h-0" onClick={() => props.onReview(focus.approval.id)}>
              {t("review")}
            </button>
          </div>
        ) : (
          <Waiting feature="approvals" />
        )
      ) : task ? (
        <div className="hy-row items-start gap-3">
          <TaskActions task={task} hint />
          <a href={hrefFor("tasks", task.id)} className="hy-btn hy-btn--ghost hy-btn--sm">
            {t("openTask")}
          </a>
        </div>
      ) : null}
    </section>
  )
}
