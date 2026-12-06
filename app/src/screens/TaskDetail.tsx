import { ArrowLeft, ArrowRight, Bell, Check, CircleHelp, Clock, TriangleAlert, X } from "lucide-react"
import type { CSSProperties } from "react"
import type { Closure, TaskAction, TaskDetail as Detail, TaskTrail } from "@/api/types"
import { useResource } from "@/api/useResource"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, FollowThrough, Text } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatInstant } from "@/lib/format"
import { kindLabel, stateLabel } from "@/lib/labels"
import { phaseKeys, phasesOn } from "@/lib/phases"
import { fingerprint, reminderKeys, taskStory, type StoryEntry } from "@/lib/proof"
import { hrefFor } from "@/lib/route"
import { witnessOf } from "@/lib/witness"

const reasonKeys: Record<string, Key> = {
  created: "reasonCreated",
  linked: "reasonLinked",
  owner_done: "reasonOwnerDone",
  snoozed: "reasonSnoozed",
}

// Shared with the sidebar and the lists; re-exported so existing imports keep working.
export { kindLabel, stateLabel } from "@/lib/labels"
export { phaseKeys, phasesOn } from "@/lib/phases"

function outcomeOf(action: Pick<TaskAction, "outcome" | "state">, t: T): { text: string; tone: "positive" | "warning" | "danger" | undefined } {
  if (action.outcome === "confirmed") return { text: t("outcomeConfirmed"), tone: "positive" }
  if (action.outcome === "known_not_sent") return { text: t("outcomeNotSent"), tone: "warning" }
  if (action.outcome === "unknown") return { text: t("outcomeUnknown"), tone: "danger" }
  if (action.state === "awaiting_approval") return { text: t("outcomeWaiting"), tone: "warning" }
  return { text: t("outcomePending"), tone: undefined }
}

const closesKeys: Record<Closure, Key> = {
  booking_confirmation: "closesBooking",
  payment_match: "closesPayment",
  calendar_readback: "closesCalendar",
  submission_receipt: "closesSubmission",
  owner_verified: "closesOwner",
}

type Entry = StoryEntry
type Noticed = Extract<Entry, { kind: "noticed" }>
type Action = Extract<Entry, { kind: "action" }>

function Evidence({ entry }: { entry: Noticed }) {
  const { t, language, zone } = useI18n()
  return (
    <blockquote className="hy-evidence">
      <p>
        {entry.dropped ? (
          <span className="inline-flex flex-wrap items-center gap-2 text-ink-muted">
            <Badge>{t("textRemovedBadge")}</Badge>
            {t("textRemoved")}
          </span>
        ) : (
          <>
            “<Text value={entry.quote} />”
          </>
        )}
      </p>
      <footer className="hy-meta">
        <Text value={entry.source} /> · {t("readAt", { when: formatInstant(entry.at, zone, language) })}
      </footer>
    </blockquote>
  )
}

/** An action under Acted: what it was, when, and how it ended, in words and in one outcome colour. */
function ActionCard({ entry }: { entry: Action }) {
  const { t, language, zone } = useI18n()
  const outcome = outcomeOf(entry, t)
  const witness = witnessOf(entry.id, entry.hash)
  const Icon = entry.outcome === "confirmed" ? Check : entry.outcome === "known_not_sent" ? X : entry.outcome === "unknown" ? CircleHelp : Clock
  return (
    <li className="jc-story__act">
      <div className="jc-story__act-head">
        <p className="john-row__title">{entry.label}</p>
        <time className="jc-story__when" dateTime={entry.at}>
          {formatInstant(entry.at, zone, language)}
        </time>
      </div>
      <span className="w-fit max-w-full whitespace-normal">
        <Badge tone={outcome.tone}>
          <Icon aria-hidden="true" className="size-3" />
          {outcome.text}
        </Badge>
      </span>
      {entry.hash ? (
        <p className="hy-meta jc-mono" data-testid="action-fingerprint">
          {t("fingerprint", { code: fingerprint(entry.hash) })}
        </p>
      ) : null}
      {witness ? (
        <span className="w-fit max-w-full whitespace-normal" data-testid="witness">
          {witness.state === "match" ? (
            <Badge tone="positive">
              <Check aria-hidden="true" className="size-3" />
              {t("approvedFromPhone", { code: witness.approved })}
            </Badge>
          ) : (
            <Badge tone="danger">
              <TriangleAlert aria-hidden="true" className="size-3" />
              {t("differsFromApproved", { code: witness.approved })}
            </Badge>
          )}
        </span>
      ) : null}
    </li>
  )
}

/** What a phase's station says when nothing proves it yet: what would. */
const hints: Key[] = ["phaseHintNoticed", "phaseHintRemembered", "phaseHintPrepared", "phaseHintActed", "phaseHintVerified"]

/**
 * The task's story told down the follow-through thread: one station per phase, with the date the
 * data proved it, and under it the entries that prove it (oldest first, each with its own date).
 * A phase with entries that prove nothing yet (an outcome that is unknown or not sent) shows them
 * under an open station; a phase with none says what would prove it. Reminders close the story.
 */
function Story({ detail }: { detail: Detail }) {
  const { t, language, zone } = useI18n()
  const story = taskStory(detail)
  const lit = phasesOn(detail)
  const last = lit.lastIndexOf(true)
  const actions = story.filter((e): e is Action => e.kind === "action")
  const checked = actions.filter((a) => a.outcome === "confirmed" && a.receipt !== null)
  const buckets: Entry[][] = [
    story.filter((e) => e.kind === "noticed"),
    story.filter((e) => e.kind === "history"),
    story.filter((e) => e.kind === "prepared"),
    actions,
    checked,
  ]
  const reminders = story.filter((e): e is Extract<Entry, { kind: "reminder" }> => e.kind === "reminder")
  const provenAt = (i: number): string | null => {
    if (!lit[i]) return null
    if (i === 0 && detail.why.first_seen) return detail.why.first_seen
    if (i === 3) return actions.find((a) => a.outcome === "confirmed")?.at ?? null
    return buckets[i]?.[0]?.at ?? null
  }

  return (
    <div data-testid="task-story">
      <ol className="jc-story">
        {phaseKeys.map((key, i) => {
          const entries = buckets[i] ?? []
          const state = i === last ? "now" : lit[i] ? "on" : entries.length > 0 ? "open" : "off"
          const at = provenAt(i)
          return (
            <li key={key} className="jc-story__phase" data-state={state} data-phase={key} style={{ "--i": i } as CSSProperties}>
              <span className="jc-story__station" aria-hidden="true" />
              <div className="jc-story__head">
                <h4 className="jc-story__name">{t(key)}</h4>
                {at ? (
                  <time className="jc-story__when" dateTime={at}>
                    {formatInstant(at, zone, language)}
                  </time>
                ) : state === "open" ? (
                  <span className="jc-story__when">{t("phaseOpen")}</span>
                ) : null}
              </div>
              <div className="jc-story__body">
                {/* Only an unproven phase says what would prove it: Noticed can be proven by the
                    first-seen time alone, after its message text was erased. */}
                {state === "off" ? <p className="jc-story__hint">{t(hints[i] ?? "phaseNone")}</p> : null}
                {i === 0 ? entries.map((e, n) => (e.kind === "noticed" ? <Evidence key={n} entry={e} /> : null)) : null}
                {i === 1 && entries.length > 0 ? (
                  <ul className="jc-story__entries">
                    {entries.map((e, n) =>
                      e.kind === "history" ? (
                        <li key={n} className="jc-story__entry">
                          <span>
                            {reasonKeys[e.reason] ? t(reasonKeys[e.reason]!) : e.reason.replaceAll("_", " ")}
                            <span className="text-ink-muted"> · {stateLabel(t, e.state)}</span>
                          </span>
                          <time dateTime={e.at}>{formatInstant(e.at, zone, language)}</time>
                        </li>
                      ) : null,
                    )}
                  </ul>
                ) : null}
                {i === 2 && detail.preparation ? (
                  <div className="jc-story__act">
                    <p className="text-sm text-ink">
                      <Text value={detail.preparation.text} />
                    </p>
                  </div>
                ) : null}
                {i === 3 && entries.length > 0 ? (
                  <ul className="jc-story__entries">
                    {entries.map((e, n) => (e.kind === "action" ? <ActionCard key={n} entry={e} /> : null))}
                  </ul>
                ) : null}
                {i === 4 && entries.length > 0 ? (
                  <ul className="jc-story__entries">
                    {entries.map((e, n) =>
                      e.kind === "action" ? (
                        <li key={n} className="jc-story__entry">
                          <span>{e.label}</span>
                          <span className="text-ink-muted">{e.receipt}</span>
                        </li>
                      ) : null,
                    )}
                  </ul>
                ) : null}
              </div>
            </li>
          )
        })}
      </ol>
      {reminders.length > 0 ? (
        <div className="jc-story__coda">
          <Bell aria-hidden="true" />
          <div className="hy-stack gap-1.5">
            <h4 className="jc-story__name">{t("remindersTitle")}</h4>
            <ul className="jc-story__entries">
              {reminders.map((r, n) => (
                <li key={n} className="jc-story__entry">
                  <span>{t("storyReminder", { state: t(reminderKeys[r.state]) })}</span>
                  <time dateTime={r.at}>{formatInstant(r.at, zone, language)}</time>
                </li>
              ))}
            </ul>
          </div>
        </div>
      ) : null}
    </div>
  )
}

function Body({ detail, onPhone }: { detail: Detail; onPhone: boolean }) {
  const { t } = useI18n()
  const { why } = detail
  const { lan } = useApp()
  const open = why.state !== "closed" && why.state !== "cancelled"
  // What the task waits for comes from the trail (SF-a). A server without it, or a failed read,
  // just leaves the line out: it is never an error on this screen.
  const trail = useResource<TaskTrail>(`/tasks/${encodeURIComponent(why.id)}/trail`)
  const awaiting = trail.data?.awaiting
  return (
    <div className="hy-stack gap-5">
      <header className="hy-stack gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Badge>{kindLabel(t, detail.kind)}</Badge>
          {detail.preparation ? <Badge tone="info">{t("prepared")}</Badge> : null}
        </div>
        {/* On a phone the pushed screen's heading is the task itself, not the word "Task". */}
        {onPhone ? (
          <h1 className="john-detail-title">
            <Text value={why.title} />
          </h1>
        ) : (
          <h2 className="john-detail-title">
            <Text value={why.title} />
          </h2>
        )}
        <p className="jc-facts">
          {why.due ? <span className="jc-mono">{why.due}</span> : null}
          <span>{stateLabel(t, why.state)}</span>
        </p>
        {awaiting && closesKeys[awaiting] ? (
          <p className="hy-secondary text-ink-muted" data-testid="closes-when">
            {t(closesKeys[awaiting])}
          </p>
        ) : null}
        {/* The signature: how far John has followed this task through, from the data alone. */}
        <FollowThrough on={phasesOn(detail)} full />
      </header>

      {why.next_step !== "" ? (
        <section className="jc-next" aria-labelledby={`next-${why.id}`}>
          <ArrowRight aria-hidden="true" />
          <h3 className="john-subhead" id={`next-${why.id}`}>
            {t("nextStep")}
          </h3>
          <p className="col-start-2 text-sm text-ink">
            <Text value={why.next_step} />
          </p>
        </section>
      ) : null}

      {/* What the owner can do sits under what it acts on (VectorLab Detail: actions in the header). */}
      {lan ? (
        <Waiting feature="lan" />
      ) : open ? (
        <TaskActions task={{ id: why.id, handle: detail.handle, state: why.state }} hint variant="focus" />
      ) : null}

      <section className="hy-stack gap-3 border-t border-line pt-4" aria-labelledby={`story-${why.id}`}>
        <h3 className="john-subhead" id={`story-${why.id}`}>
          {t("storyTitle")}
        </h3>
        <Story detail={detail} />
      </section>
    </div>
  )
}

/** One task: why it exists, what John prepared and did, its history, and the actions its state allows. */
export function TaskDetail({ id, onPhone }: { id: string; onPhone: boolean }) {
  const { t } = useI18n()
  const resource = useResource<Detail>(`/tasks/${encodeURIComponent(id)}`)
  return (
    <div className="hy-stack gap-4">
      {onPhone ? (
        <>
          <a href={hrefFor("tasks")} className="hy-btn hy-btn--ghost min-h-12 w-fit -ml-2 px-2">
            <ArrowLeft aria-hidden="true" />
            {t("tasks")}
          </a>
        </>
      ) : null}
      {/* On a phone the page is the surface: no card around the story, so it has the full width. */}
      <DataView resource={resource} skeletonRows={2}>
        {(detail) => <Body detail={detail} onPhone={onPhone} />}
      </DataView>
    </div>
  )
}
