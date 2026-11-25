import { ArrowLeft, Check, CircleHelp, Clock, X } from "lucide-react"
import type { ReactNode } from "react"
import type { TaskAction, TaskDetail as Detail, TaskKind, TaskState } from "@/api/types"
import { useResource } from "@/api/useResource"
import { ActionsNote, Badge, DataView, Text } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { formatInstant } from "@/lib/format"
import { hrefFor } from "@/lib/route"

const stateKeys: Record<TaskState, Key> = {
  proposed: "stateProposed",
  active: "stateActive",
  waiting_user: "stateWaitingUser",
  waiting_external: "stateWaitingExternal",
  blocked: "stateBlocked",
  closed: "stateClosed",
  cancelled: "stateCancelled",
}

const kindKeys: Record<TaskKind, Key> = {
  travel: "kindTravel",
  bill: "kindBill",
  deadline: "kindDeadline",
  meeting: "kindMeeting",
  other: "kindOther",
}

const reasonKeys: Record<string, Key> = {
  created: "reasonCreated",
  linked: "reasonLinked",
  owner_done: "reasonOwnerDone",
  snoozed: "reasonSnoozed",
}

const reminderKeys = {
  pending: "reminderPending",
  done: "reminderDone",
  cancelled: "reminderCancelled",
  held: "reminderHeld",
} as const

export function stateLabel(t: T, state: string): string {
  const key = stateKeys[state as TaskState]
  return key ? t(key) : state.replaceAll("_", " ")
}

export function kindLabel(t: T, kind: string): string {
  const key = kindKeys[kind as TaskKind]
  return key ? t(key) : t("kindOther")
}

export const phaseKeys: Key[] = [
  "phaseNoticed",
  "phaseRemembered",
  "phasePrepared",
  "phaseActed",
  "phaseVerified",
]

/**
 * Which of the five phases John has data for, from fields that exist and nothing else: a phase
 * with no data stays empty, never guessed.
 */
export function phasesOn(detail: Detail): boolean[] {
  // "Not sent" means nothing went out, so it is not "Acted"; "unknown" may have, so it is.
  const acted = detail.actions.filter((a) => a.outcome === "confirmed" || a.outcome === "unknown")
  const raw = [
    detail.evidence.length > 0 || detail.why.first_seen !== null,
    detail.history.length > 0,
    detail.preparation !== null,
    acted.length > 0,
    acted.some((a) => a.outcome === "confirmed"),
  ]
  // Contiguous: a phase is lit only when every earlier phase holds.
  return raw.map((value, i) => raw.slice(0, i + 1).every(Boolean) && value)
}

function PhaseStrip({ detail }: { detail: Detail }) {
  const { t } = useI18n()
  const on = phasesOn(detail)
  const last = on.lastIndexOf(true)
  const names = phaseKeys.filter((_, i) => on[i]).map((k) => t(k))
  return (
    <div className="hy-stack gap-1.5">
      <div
        className="hy-phase"
        role="img"
        aria-label={t("phaseLabel", { names: names.length ? names.join(", ") : t("phaseNone") })}
      >
        {on.map((value, i) => (
          <i key={i} className={i === last ? "is-now" : value ? "is-on" : undefined} />
        ))}
      </div>
      <ol className="hy-phase__names max-sm:[&>li:not(.is-now)]:invisible" aria-hidden="true">
        {phaseKeys.map((key, i) => (
          <li key={key} className={i === last ? "is-now" : undefined}>
            {t(key)}
          </li>
        ))}
      </ol>
    </div>
  )
}

function outcomeOf(action: TaskAction, t: T): { text: string; tone: "positive" | "warning" | "danger" | undefined } {
  if (action.outcome === "confirmed") return { text: t("outcomeConfirmed"), tone: "positive" }
  if (action.outcome === "known_not_sent") return { text: t("outcomeNotSent"), tone: "warning" }
  if (action.outcome === "unknown") return { text: t("outcomeUnknown"), tone: "danger" }
  if (action.state === "awaiting_approval") return { text: t("outcomeWaiting"), tone: "warning" }
  return { text: t("outcomePending"), tone: undefined }
}

function Receipt({ action }: { action: TaskAction }) {
  const { t, language, zone } = useI18n()
  const outcome = outcomeOf(action, t)
  const Icon = action.outcome === "confirmed" ? Check : action.outcome === "known_not_sent" ? X : action.outcome === "unknown" ? CircleHelp : Clock
  return (
    <article className="hy-glass hy-glass--2 hy-stack gap-3 rounded-lg p-4">
      <div className="hy-cell items-start">
        <span
          className={`hy-list__icon${outcome.tone ? ` hy-list__icon--${outcome.tone}` : ""}`}
          aria-hidden="true"
        >
          <Icon />
        </span>
        <div className="hy-grow hy-stack gap-1.5">
          <p className="hy-label">{action.label}</p>
          <p className="hy-secondary">{formatInstant(action.at, zone, language)}</p>
          <span className="w-fit max-w-full whitespace-normal">
            <Badge tone={outcome.tone}>{outcome.text}</Badge>
          </span>
        </div>
      </div>
      {action.receipt ? (
        <dl className="hy-kv">
          <dt>{t("receiptCheck")}</dt>
          <dd>{action.receipt}</dd>
        </dl>
      ) : null}
    </article>
  )
}

function Section(props: { id: string; title: string; children: ReactNode }) {
  return (
    <section className="hy-stack gap-2" aria-labelledby={props.id}>
      <h3 className="hy-label text-ink-muted" id={props.id}>
        {props.title}
      </h3>
      {props.children}
    </section>
  )
}

function Body({ detail }: { detail: Detail }) {
  const { t, language, zone } = useI18n()
  const { why } = detail
  const note = `actions-note-${detail.why.id}`
  return (
    <div className="hy-stack gap-5">
      <div className="hy-stack gap-2">
        <h2 className="hy-title">
          <Text value={why.title} />
        </h2>
        <p className="hy-secondary">
          {why.due ? <>{why.due} · </> : null}
          {stateLabel(t, why.state)}
        </p>
        <div className="hy-row gap-2">
          <span className="hy-kbd font-mono">{detail.handle}</span>
          <Badge>{kindLabel(t, detail.kind)}</Badge>
          {detail.preparation ? <Badge tone="info">{t("prepared")}</Badge> : null}
        </div>
      </div>

      <PhaseStrip detail={detail} />

      <Section id={`why-${why.id}`} title={t("whyTitle")}>
        {why.first_seen ? (
          <p className="hy-meta">{t("firstSeen", { when: formatInstant(why.first_seen, zone, language) })}</p>
        ) : null}
        {detail.evidence.map((item, index) => (
          <blockquote key={index} className="hy-evidence">
            <p>
              {item.dropped ? (
                <span className="text-ink-muted">{t("textRemoved")}</span>
              ) : (
                <>
                  “<Text value={item.quote} />”
                </>
              )}
            </p>
            <footer className="hy-meta">
              <Text value={item.source} /> · {t("readAt", { when: formatInstant(item.read_at, zone, language) })}
            </footer>
          </blockquote>
        ))}
      </Section>

      {why.next_step !== "" ? (
        <Section id={`next-${why.id}`} title={t("nextStep")}>
          <p className="hy-secondary text-ink">
            <Text value={why.next_step} />
          </p>
        </Section>
      ) : null}

      {detail.preparation ? (
        <Section id={`prep-${why.id}`} title={t("preparedTitle")}>
          <p className="hy-secondary text-ink">
            <Text value={detail.preparation.text} />
          </p>
          <p className="hy-meta">{formatInstant(detail.preparation.at, zone, language)}</p>
        </Section>
      ) : null}

      {detail.reminders.length > 0 ? (
        <Section id={`rem-${why.id}`} title={t("remindersTitle")}>
          <ul className="hy-stack gap-1">
            {detail.reminders.map((r, i) => (
              <li key={i} className="hy-secondary flex justify-between gap-3 text-ink">
                <span>{formatInstant(r.at, zone, language)}</span>
                <span className="text-ink-muted">{t(reminderKeys[r.state])}</span>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}

      {detail.actions.length > 0 ? (
        <Section id={`act-${why.id}`} title={t("actionsTitle")}>
          {detail.actions.map((action) => (
            <Receipt key={action.id} action={action} />
          ))}
        </Section>
      ) : null}

      {detail.history.length > 0 ? (
        <Section id={`hist-${why.id}`} title={t("historyTitle")}>
          <ol className="hy-timeline">
            {detail.history.map((entry, i) => {
              const key = reasonKeys[entry.reason]
              return (
                <li key={i} className="hy-timeline__item">
                  <span className="hy-list__icon" aria-hidden="true">
                    <Check />
                  </span>
                  <div className="hy-timeline__body">
                    <p>
                      <b>{key ? t(key) : entry.reason.replaceAll("_", " ")}</b>
                    </p>
                    <p className="hy-meta">{stateLabel(t, entry.state)}</p>
                  </div>
                  <time className="hy-list__meta" dateTime={entry.at}>
                    {formatInstant(entry.at, zone, language)}
                  </time>
                </li>
              )
            })}
          </ol>
        </Section>
      ) : null}

      <div className="hy-stack gap-2">
        <div className="hy-row gap-2">
          {why.state === "proposed" ? (
            <button type="button" className="hy-btn hy-btn--primary min-h-12 md:min-h-0" disabled aria-describedby={note}>
              {t("accept")}
            </button>
          ) : null}
          {(["dismiss", "done", "snooze"] as const).map((key) => (
            <button key={key} type="button" className="hy-btn min-h-12 md:min-h-0" disabled aria-describedby={note}>
              {t(key)}
            </button>
          ))}
        </div>
        <ActionsNote id={note} />
      </div>
    </div>
  )
}

/** One task: why it exists, what John prepared and did, and its history. Read only until APP-3. */
export function TaskDetail({ id, onPhone }: { id: string; onPhone: boolean }) {
  const { t } = useI18n()
  const resource = useResource<Detail>(`/tasks/${encodeURIComponent(id)}`)
  return (
    <div className="hy-stack gap-4">
      {onPhone ? (
        <>
          <a href={hrefFor("tasks")} className="hy-btn min-h-12 w-fit">
            <ArrowLeft aria-hidden="true" />
            {t("tasks")}
          </a>
          <h1 className="hy-display-sm px-1">{t("task")}</h1>
        </>
      ) : null}
      <div className={onPhone ? "hy-glass hy-glass--card hy-pad--sm" : undefined}>
        <DataView resource={resource} skeletonRows={2}>
          {(detail) => <Body detail={detail} />}
        </DataView>
      </div>
    </div>
  )
}
