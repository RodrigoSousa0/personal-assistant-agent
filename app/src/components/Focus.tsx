import { CalendarClock, CircleCheck, Lightbulb, ShieldCheck, TriangleAlert } from "lucide-react"
import { useReducedMotionConfig } from "motion/react"
import type { CSSProperties } from "react"
import { AnswerBy, FollowThrough, Text } from "@/components/ui"
import { phaseKeys, rowPhases } from "@/lib/phases"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDue } from "@/lib/format"
import type { Focus } from "@/lib/today"
import { hrefFor } from "@/lib/route"
import { useCountdown } from "@/lib/useNow"
import { useFeatures } from "@/state/features"
import { OpenApproval } from "./ApprovalCard"
import { TaskActions } from "./TaskActions"
import { Waiting } from "./Waiting"

const eyebrows: Record<Focus["kind"], Key> = {
  approval: "focusApproval",
  proposal: "focusProposal",
  overdue: "overdue",
  due_today: "dueToday",
}

// The eyebrow carries the status colour with its word: waiting on the owner is warning, late is danger.
const tones: Record<Focus["kind"], string> = {
  approval: "text-warning",
  proposal: "text-ink-muted",
  overdue: "text-danger",
  due_today: "text-ink-muted",
}

/**
 * The one thing that needs the owner most (the rules are in `pickFocus`). An instant deadline is a
 * clock time ("Answer by 13:01"), red only in its last five minutes, never a ring; a
 * date-only due shows its day and no ring, never an invented time. The beam turns only around an
 * approval that is still open, and not under reduced motion. The action sits under the words it
 * acts on, and it is the one accent-filled button of the screen.
 */
export function FocusCard(props: {
  focus: Focus | null
  waiting?: number
  onReview: (actionId: string) => void
  /** The approval's card is open below: its "Approve this change" is now the screen's one primary. */
  reviewing?: string | null
}) {
  const { t, language, zone } = useI18n()
  const { lan } = useApp()
  const { features } = useFeatures()
  const reduced = useReducedMotionConfig()
  const { focus } = props
  // Only for the beam: it turns while the approval is still open.
  const left = useCountdown(focus?.kind === "approval" ? focus.approval.expires_at : "")

  if (focus === null) {
    // Nothing to put first, but something below (a held change, a source to fix) still waits: the
    // card never says "nothing needs you" while the list below it has rows.
    const something = (props.waiting ?? 0) > 0
    return (
      <section className="hy-glass hy-glass--card flex items-start gap-4 p-4 md:p-5" aria-labelledby="focus-title" data-testid="focus-card">
        <span className={`hy-list__icon size-10 ${something ? "hy-list__icon--warning" : "hy-list__icon--positive"}`} aria-hidden="true">
          {something ? <TriangleAlert /> : <CircleCheck />}
        </span>
        <div className="hy-stack min-w-0 gap-1">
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
  const open = focus.kind === "approval" && !left.expired
  const beam = open && !reduced
  const style = beam ? ({ "--hy-tone": "var(--accent)" } as CSSProperties) : undefined
  const due = task ? formatDue(task, zone, language, t) : null

  return (
    <section
      className={`hy-glass hy-glass--card p-4 md:p-5${beam ? " hy-beam" : ""}`}
      style={style}
      aria-labelledby="focus-title"
      data-testid="focus-card"
      data-focus={focus.kind}
    >
      <div className="flex items-start gap-4 md:gap-5">
        <span className={`hy-list__icon size-10${focus.kind === "approval" ? " hy-list__icon--warning" : ""}`} aria-hidden="true">
          <Icon />
        </span>
        <div className="hy-stack min-w-0 flex-1 gap-3">
          <div className="hy-stack gap-1">
            <p className={`hy-label ${tones[focus.kind]}`}>{t(eyebrows[focus.kind])}</p>
            <h2 className="john-focus-title" id="focus-title">
              <Text value={title} />
            </h2>
            {focus.kind === "approval" ? (
              <p>
                <AnswerBy at={focus.approval.expires_at} />
              </p>
            ) : due ? (
              <p className="hy-secondary">{due}</p>
            ) : null}
            {/* The same thread as the task's own page: how far John has followed it through. */}
            {task ? (
              <div className="mt-1 flex items-center gap-2">
                <FollowThrough on={rowPhases(task)} />
                <span className="hy-meta">{t(phaseKeys[rowPhases(task).lastIndexOf(true)] ?? "phaseNone")}</span>
              </div>
            ) : null}
          </div>
          {focus.kind === "approval" ? (
            lan ? (
              <Waiting feature="lanApproval" />
            ) : features.approvals === "on" ? (
              <div className="hy-stack gap-3">
                <div className="hy-row gap-2">
                  <button
                    type="button"
                    className={`hy-btn min-h-12 md:min-h-9${open && props.reviewing !== focus.approval.id ? " hy-btn--primary" : ""}`}
                    aria-expanded={props.reviewing === focus.approval.id}
                    aria-label={props.reviewing === focus.approval.id ? undefined : t("openApprovalFor", { what: focus.approval.preview ?? t("hidden") })}
                    onClick={() => props.onReview(focus.approval.id)}
                  >
                    {props.reviewing === focus.approval.id ? t("hideCard") : t("openApproval")}
                  </button>
                </div>
                {/* The card opens here, under the words it decides on, not in a second row below. */}
                {props.reviewing === focus.approval.id ? <OpenApproval actionId={focus.approval.id} onClose={() => props.onReview(focus.approval.id)} /> : null}
              </div>
            ) : (
              <Waiting feature="approvals" />
            )
          ) : task ? (
            <div className="hy-row items-start gap-2">
              <TaskActions task={task} hint variant="focus" />
              <a href={hrefFor("tasks", task.id)} className="hy-btn hy-btn--ghost min-h-12 md:min-h-9">
                {t("openTask")}
              </a>
            </div>
          ) : null}
        </div>
      </div>
    </section>
  )
}
