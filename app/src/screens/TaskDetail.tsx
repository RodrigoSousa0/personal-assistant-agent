import { ArrowLeft, ArrowRight, Bell } from "lucide-react"
import { useEffect, type CSSProperties } from "react"
import type { Closure, FlightOption, TaskAction, TaskDetail as Detail, TaskTrail } from "@/api/types"
import { useResource } from "@/api/useResource"
import { TaskActions } from "@/components/TaskActions"
import { TaskChange } from "@/components/TaskChange"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, Details, FollowThrough, Text } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDay, formatDuration, formatInstant, formatMoney, formatTime, valueText } from "@/lib/format"
import { stateLabel } from "@/lib/labels"
import { phaseKeys, phasesOn } from "@/lib/phases"
import { fingerprint, reminderKeys, taskStory, type StoryEntry } from "@/lib/proof"
import { useLayout } from "@/lib/layout"
import { hrefFor, navigate } from "@/lib/route"
import { witnessOf } from "@/lib/witness"
import { PhoneTaskBody } from "@/phone/TaskDetail"

export const reasonKeys: Record<string, Key> = {
  created: "reasonCreated",
  linked: "reasonLinked",
  owner_created: "reasonOwnerCreated",
  expired_unanswered: "reasonExpiredUnanswered",
  stale_on_arrival: "reasonStaleOnArrival",
  owner_done: "reasonOwnerDone",
  owner_completed: "reasonOwnerDone",
  owner_accepted: "reasonOwnerAccepted",
  owner_dismissed: "reasonOwnerDismissed",
  owner_waiting: "reasonOwnerWaiting",
  owner_resumed: "reasonOwnerResumed",
  owner_rescheduled: "reasonOwnerRescheduled",
  owner_renamed: "reasonOwnerRenamed",
  receipt_verified: "reasonReceiptVerified",
  "receipt verified": "reasonReceiptVerified",
  source_retracted: "reasonSourceRetracted",
  cancelled: "reasonCancelled",
  snoozed: "reasonSnoozed",
}

// Shared with the sidebar and the lists; re-exported so existing imports keep working.
export { kindLabel, stateLabel } from "@/lib/labels"
export { phaseKeys, phasesOn } from "@/lib/phases"

export function outcomeOf(action: Pick<TaskAction, "outcome" | "state">, t: T): { text: string; tone: "positive" | "warning" | "danger" | undefined } {
  if (action.outcome === "confirmed") return { text: t("outcomeConfirmed"), tone: "positive" }
  if (action.outcome === "known_not_sent") return { text: t("outcomeNotSent"), tone: "warning" }
  if (action.outcome === "unknown") return { text: t("outcomeUnknown"), tone: "danger" }
  if (action.state === "awaiting_approval") return { text: t("outcomeWaiting"), tone: "warning" }
  return { text: t("outcomePending"), tone: undefined }
}

export const closesKeys: Record<Closure, Key> = {
  booking_confirmation: "closesBooking",
  payment_match: "closesPayment",
  calendar_readback: "closesCalendar",
  submission_receipt: "closesSubmission",
  owner_verified: "closesOwner",
}

export type Entry = StoryEntry
type Noticed = Extract<Entry, { kind: "noticed" }>
export type Action = Extract<Entry, { kind: "action" }>

function Evidence({ entry }: { entry: Noticed }) {
  const { t, zone } = useI18n()
  return (
    <blockquote className="hy-evidence">
      <p>
        {entry.dropped ? (
          <span className="text-ink-muted">{t("textRemoved")}</span>
        ) : (
          <>
            “<Text value={entry.quote} />”
          </>
        )}
      </p>
      <footer className="hy-meta">
        <Text value={entry.source} /> · {t("readAt", { when: formatInstant(entry.at, zone) })}
      </footer>
    </blockquote>
  )
}

/** An action under Acted: what it was, when, and how it ended, in words and in one outcome colour. */
function ActionCard({ entry }: { entry: Action }) {
  const { t, zone } = useI18n()
  const outcome = outcomeOf(entry, t)
  const witness = witnessOf(entry.id, entry.hash)
  return (
    <li className="jc-story__act">
      <div className="jc-story__act-head">
        <p className="john-row__title">{entry.label}</p>
        <time className="jc-story__when" dateTime={entry.at}>
          {formatInstant(entry.at, zone)}
        </time>
      </div>
      <span className="w-fit max-w-full whitespace-normal">
        {/* One mark per badge: its colour and its words, no icon on top. */}
        <Badge tone={outcome.tone}>{outcome.text}</Badge>
      </span>
      {entry.hash ? (
        // The fingerprint is for matching against the approval card, so it sits in Details there too.
        <Details>
          <p className="jc-code" data-testid="action-fingerprint">
            {t("fingerprint", { code: fingerprint(entry.hash) })}
          </p>
        </Details>
      ) : null}
      {witness ? (
        <span className="w-fit max-w-full whitespace-normal" data-testid="witness">
          {witness.state === "match" ? (
            <Badge tone="positive">
              {t("approvedFromPhone", { code: witness.approved })}
            </Badge>
          ) : (
            <Badge tone="danger">
              {t("differsFromApproved", { code: witness.approved })}
            </Badge>
          )}
        </span>
      ) : null}
    </li>
  )
}

/**
 * The typed flight options John read, cheapest first, as a list whose rows wrap on a phone. The
 * values are observed web data: shown as text, never as a link, and nothing here books anything.
 */
export function FlightOptions({ options }: { options: FlightOption[] }) {
  const { t, zone } = useI18n()
  if (options.length === 0) return null
  return (
    <div className="hy-stack mt-2 gap-2" data-testid="flight-options">
      <ul className="divide-y divide-line" aria-label={t("flightOptions")}>
        {options.map((o, n) => {
          const sameDay = formatDay(o.arrival_at, zone) === formatDay(o.departure_at, zone)
          return (
            <li key={n} className="hy-stack gap-1 py-2 first:pt-0" data-testid="flight-option">
              <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                <p className="john-row__title">
                  {o.from} <span aria-hidden="true">→</span>
                  <span className="sr-only"> {t("flightTo")} </span> {o.to}
                </p>
                <p className="hy-num text-sm font-semibold text-ink">{formatMoney(o.price.minor, o.price.currency)}</p>
              </div>
              <p className="hy-meta hy-num">
                <time dateTime={o.departure_at}>{formatInstant(o.departure_at, zone)}</time>
                {" – "}
                <time dateTime={o.arrival_at}>
                  {sameDay ? formatTime(o.arrival_at, zone) : formatInstant(o.arrival_at, zone)}
                </time>
                {" · "}
                {formatDuration(o.duration_minutes)}
                {" · "}
                {o.stops === 0 ? t("flightDirect") : o.stops === 1 ? t("flightOneStop") : t("flightStops", { n: o.stops })}
              </p>
              <p className="hy-meta">
                <Text value={o.provider} /> · <Text value={o.baggage} />
              </p>
              {o.availability_uncertain ? (
                <span className="w-fit max-w-full whitespace-normal">
                  <Badge tone="warning">{t("flightUncertain")}</Badge>
                </span>
              ) : null}
            </li>
          )
        })}
      </ul>
      <p className="hy-meta">{t("nothingBooked")}</p>
    </div>
  )
}

/** What a phase's station says when nothing proves it yet: what would. */
export const hints: Key[] = ["phaseHintNoticed", "phaseHintRemembered", "phaseHintPrepared", "phaseHintActed", "phaseHintVerified"]

/**
 * The task's story told down the follow-through thread: one station per phase, with the date the
 * data proved it, and under it the entries that prove it (oldest first, each with its own date).
 * A phase with entries that prove nothing yet (an outcome that is unknown or not sent) shows them
 * under an open station; a phase with none says what would prove it. Reminders close the story.
 */
/** The story sorted into the five phases, with the time each phase was proven. Shared by the phone. */
export function storyParts(detail: Detail) {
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
    // A confirmed action and its checked receipt prove their own stations, even when an earlier
    // station is still open (a notice John sent before anything was prepared): "Not proven yet"
    // over a "Done and checked" entry would contradict itself.
    if (i === 3) return actions.find((a) => a.outcome === "confirmed")?.at ?? null
    if (i === 4) return checked[0]?.at ?? null
    if (!lit[i]) return null
    if (i === 0 && detail.why.first_seen) return detail.why.first_seen
    return buckets[i]?.[0]?.at ?? null
  }

  return { lit, last, buckets, reminders, provenAt }
}

function Story({ detail }: { detail: Detail }) {
  const { t, zone } = useI18n()
  const { lit, last, buckets, reminders, provenAt } = storyParts(detail)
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
                <h3 className="jc-story__name">{t(key)}</h3>
                {at ? (
                  <time className="jc-story__when" dateTime={at}>
                    {formatInstant(at, zone)}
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
                          <time dateTime={e.at}>{formatInstant(e.at, zone)}</time>
                        </li>
                      ) : null,
                    )}
                  </ul>
                ) : null}
                {i === 2 && detail.preparation ? (
                  <div className="jc-story__act">
                    {detail.preparation.text !== null || detail.preparation.options.length === 0 ? (
                      <p className="whitespace-pre-line text-sm text-ink">
                        <Text value={detail.preparation.text} />
                      </p>
                    ) : null}
                    {/* Without a next step the options have no other place on the page. */}
                    {detail.why.next_step === "" ? <FlightOptions options={detail.preparation.options} /> : null}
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
            <h3 className="jc-story__name">{t("remindersTitle")}</h3>
            <ul className="jc-story__entries">
              {reminders.map((r, n) => (
                <li key={n} className="jc-story__entry">
                  {r.state === "pending" ? (
                    <span>{t("storyReminderOn", { when: formatInstant(r.at, zone) })}</span>
                  ) : (
                    <>
                      <span>{t("storyReminder", { state: t(reminderKeys[r.state]) })}</span>
                      <time dateTime={r.at}>{formatInstant(r.at, zone)}</time>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </div>
        </div>
      ) : null}
    </div>
  )
}

function Body({ detail }: { detail: Detail }) {
  const { t, zone } = useI18n()
  const { why } = detail
  const { lan } = useApp()
  const open = why.state !== "closed" && why.state !== "cancelled"
  // What the task waits for comes from the trail (SF-a). A server without it, or a failed read,
  // just leaves the line out: it is never an error on this screen.
  const trail = useResource<TaskTrail>(`/tasks/${encodeURIComponent(why.id)}/trail`)
  const awaiting = trail.data?.awaiting
  // A phone renders the kit's own page (src/phone); the trail read above is shared.
  if (useLayout() === "phone") return <PhoneTaskBody detail={detail} awaiting={awaiting} />
  return (
    <div className="hy-stack gap-5">
      <header className="hy-stack gap-3">
        {/* The pushed page's heading is the task itself, not the word "Task". */}
        <h1 className="john-detail-title">
          <Text value={why.title} />
        </h1>
        <p className="hy-secondary hy-num">{why.due ? valueText(why.due, zone) : t("noDate")}</p>
        {awaiting && closesKeys[awaiting] ? (
          <p className="hy-secondary text-ink-muted" data-testid="closes-when">
            {t(closesKeys[awaiting])}
          </p>
        ) : null}
        {/* The signature: how far John has followed this task through, in one sentence and five dots. */}
        <FollowThrough on={phasesOn(detail)} full state={why.state} />
      </header>

      {why.next_step !== "" ? (
        <section className="jc-next" aria-labelledby={`next-${why.id}`}>
          <ArrowRight aria-hidden="true" />
          <h2 className="john-subhead" id={`next-${why.id}`}>
            {t("nextStep")}
          </h2>
          <p className="col-start-2 text-sm text-ink">
            <Text value={why.next_step} />
          </p>
          {/* The next step often points at what John prepared ("choose one of the flights"): it is
              shown right here, not only further down the story. The server sends it as one text. */}
          {detail.preparation ? (
            <div className="col-start-2 hy-stack mt-2 gap-1" data-testid="next-prepared">
              <p className="hy-meta">{t("preparedFound")}</p>
              {detail.preparation.options.length === 0 ? (
                <p className="whitespace-pre-line text-sm text-ink">
                  <Text value={detail.preparation.text} />
                </p>
              ) : null}
              <FlightOptions options={detail.preparation.options} />
              {/* The typed options are the cards; the same list as John wrote it folds away under them. */}
              {detail.preparation.text !== null && detail.preparation.options.length > 0 ? (
                <details className="jc-details hy-meta" data-testid="prepared-note">
                  <summary>{t("preparedNote")}</summary>
                  <p className="whitespace-pre-line text-sm text-ink">
                    <Text value={detail.preparation.text} />
                  </p>
                </details>
              ) : null}
            </div>
          ) : null}
        </section>
      ) : null}

      {/* What the owner can do sits under what it acts on (VectorLab Detail: actions in the header). */}
      {lan ? (
        <Waiting feature="lan" />
      ) : open ? (
        <>
          <TaskActions task={{ id: why.id, handle: detail.handle, state: why.state }} hint variant="focus" />
          <TaskChange task={{ id: why.id, state: why.state }} />
        </>
      ) : null}

      <section className="hy-stack gap-3 border-t border-line pt-4" aria-labelledby={`story-${why.id}`}>
        <h2 className="john-subhead" id={`story-${why.id}`}>
          {t("storyTitle")}
        </h2>
        <Story detail={detail} />
      </section>
    </div>
  )
}

/**
 * One task: why it exists, what John prepared and did, its history, and the actions its state
 * allows. It is the Tasks list's sub-page on every screen size, at reading width (about 680px), with
 * "← Tasks" back; Escape goes back too, as the side sheet it replaces did.
 */
export function TaskDetail({ id }: { id: string }) {
  const { t } = useI18n()
  const resource = useResource<Detail>(`/tasks/${encodeURIComponent(id)}`)
  useEffect(() => {
    const back = (event: KeyboardEvent) => {
      // A popover, a dialog or a field that used Escape has stopped it or prevented it already.
      if (event.key !== "Escape" || event.defaultPrevented) return
      if (event.target instanceof HTMLElement && event.target.closest("input, textarea, select, [role=dialog]")) return
      navigate(hrefFor("tasks"))
    }
    window.addEventListener("keydown", back)
    return () => window.removeEventListener("keydown", back)
  }, [])
  return (
    <div className="hy-stack w-full max-w-[680px] gap-4" data-testid="task-detail">
      <a href={hrefFor("tasks")} className="hy-btn hy-btn--ghost jc-back min-h-12 w-fit -ml-2 px-2 lg:min-h-9">
        <ArrowLeft aria-hidden="true" />
        {t("tasks")}
      </a>
      {/* The page is the surface: no card around the story. */}
      <DataView resource={resource} skeletonRows={2}>
        {(detail) => <Body detail={detail} />}
      </DataView>
    </div>
  )
}
