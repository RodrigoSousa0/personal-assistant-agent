import { CalendarClock, CircleCheck, Lightbulb, ShieldCheck, TriangleAlert } from "lucide-react"
import { useReducedMotionConfig } from "motion/react"
import type { CSSProperties, ReactNode } from "react"
import { AnswerBy, FollowThrough, Text } from "@/components/ui"
import { phaseKeys, rowPhases } from "@/lib/phases"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDue } from "@/lib/format"
import { useLayout } from "@/lib/layout"
import type { Focus } from "@/lib/today"
import { hrefFor } from "@/lib/route"
import { useCountdown } from "@/lib/useNow"
import { useFeatures } from "@/state/features"
import { ApprovalCard } from "./ApprovalCard"
import { ConfirmationCard } from "./ConfirmationCard"
import { TaskActions } from "./TaskActions"
import { Waiting } from "./Waiting"

type Told = Exclude<Focus["kind"], "held">

const eyebrows: Record<Told, Key> = {
  approval: "focusApproval",
  proposal: "focusProposal",
  overdue: "overdue",
  due_today: "dueToday",
}

// The eyebrow carries the status colour with its word: waiting on the owner is warning, late is danger.
const tones: Record<Told, string> = {
  approval: "text-warning",
  proposal: "text-ink-muted",
  overdue: "text-danger",
  due_today: "text-ink-muted",
}

/**
 * The one thing that needs the owner most (the rules are in `pickFocus`), or the need the owner
 * picked in "Needs you". A decision is decided here and only here: on a computer the approval's
 * Yes/No and code step sit on this card; on a phone one "Answer" opens them in a full-height sheet.
 * An instant deadline is a clock time ("Answer by 13:01"), red only in its last five minutes, never
 * a ring. The beam turns only around an approval that is still open, and not under reduced motion.
 * `inline` draws it as the head of the "Needs you" panel instead of as a card of its own.
 */
export function FocusCard(props: {
  focus: Focus | null
  waiting?: number
  inline?: boolean
  /** On a phone: open this approval in its sheet. */
  onAnswer?: (actionId: string) => void
}) {
  const { t, language, zone } = useI18n()
  const { lan } = useApp()
  const { features } = useFeatures()
  const phone = useLayout() === "phone"
  const reduced = useReducedMotionConfig()
  const { focus } = props
  // Only for the beam: it turns while the approval is still open.
  const left = useCountdown(focus?.kind === "approval" ? focus.approval.expires_at : "")

  if (focus === null) {
    // Nothing to put first, but something below (a source to fix) still waits: the card never says
    // "nothing needs you" while the list below it has rows.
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

  const open = focus.kind === "approval" && !left.expired
  const beam = open && !reduced
  const frame = (label: { by: string } | { name: string }, children: ReactNode) => (
    <section
      className={`${props.inline ? "border-b border-line p-4 md:p-5" : "hy-glass hy-glass--card p-4 md:p-5"}${beam ? " hy-beam" : ""} outline-none`}
      style={beam ? ({ "--hy-tone": "var(--accent)" } as CSSProperties) : undefined}
      aria-labelledby={"by" in label ? label.by : undefined}
      aria-label={"name" in label ? label.name : undefined}
      tabIndex={-1}
      data-testid="focus-card"
      data-focus={focus.kind}
    >
      {children}
    </section>
  )

  // The decision cards bring their own heading, Answer by, Yes/No and code step: shown once, here.
  if (focus.kind === "held") return frame({ name: t("decisionTitle") }, <ConfirmationCard key={focus.item.id} item={focus.item} />)
  const decidesHere = focus.kind === "approval" && !lan && features.approvals === "on"
  if (focus.kind === "approval" && decidesHere && !phone) {
    return frame({ name: t("decisionTitle") }, <ApprovalCard key={focus.approval.id} actionId={focus.approval.id} />)
  }

  const task = focus.kind === "approval" ? null : focus.task
  const title = focus.kind === "approval" ? focus.approval.preview : focus.kind === "proposal" ? focus.task.title : (task?.title ?? focus.item.text)
  const Icon = focus.kind === "approval" ? ShieldCheck : focus.kind === "proposal" ? Lightbulb : focus.kind === "overdue" ? TriangleAlert : CalendarClock
  const due = task ? formatDue(task, zone, language, t) : null

  return frame(
    { by: "focus-title" },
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
          ) : decidesHere ? (
            // A phone: the code step and Yes/No get the whole screen, in a sheet.
            <button
              type="button"
              className={`hy-btn min-h-12 w-full${open ? " hy-btn--primary" : ""}`}
              aria-label={t("answerFor", { what: focus.approval.preview ?? t("hidden") })}
              onClick={() => props.onAnswer?.(focus.approval.id)}
            >
              {t("answer")}
            </button>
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
    </div>,
  )
}
