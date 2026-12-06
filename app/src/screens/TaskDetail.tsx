import { ArrowLeft, Bell, Check, CircleHelp, Clock, Eye, Lightbulb, X, type LucideIcon } from "lucide-react"
import type { ReactNode } from "react"
import type { TaskAction, TaskDetail as Detail } from "@/api/types"
import { useResource } from "@/api/useResource"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, FollowThrough, Text } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatInstant } from "@/lib/format"
import { kindLabel, stateLabel } from "@/lib/labels"
import { phasesOn } from "@/lib/phases"
import { reminderKeys, taskStory, type StoryEntry } from "@/lib/proof"
import { hrefFor } from "@/lib/route"

const reasonKeys: Record<string, Key> = {
  created: "reasonCreated",
  linked: "reasonLinked",
  owner_done: "reasonOwnerDone",
  snoozed: "reasonSnoozed",
}

// Shared with the sidebar and the lists; re-exported so existing imports keep working.
export { kindLabel, stateLabel } from "@/lib/labels"
export { phaseKeys, phasesOn } from "@/lib/phases"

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
    <li className="hy-list__row items-start gap-3 px-3">
      <span
        className={`hy-list__icon${outcome.tone ? ` hy-list__icon--${outcome.tone}` : ""}`}
        aria-hidden="true"
      >
        <Icon />
      </span>
      <div className="hy-stack min-w-0 flex-1 gap-1">
        <p className="john-row__title">{action.label}</p>
        <p className="hy-meta">{formatInstant(action.at, zone, language)}</p>
        <span className="w-fit max-w-full whitespace-normal">
          <Badge tone={outcome.tone}>{outcome.text}</Badge>
        </span>
        {action.receipt ? (
          <dl className="hy-kv mt-1">
            <dt>{t("receiptCheck")}</dt>
            <dd>{action.receipt}</dd>
          </dl>
        ) : null}
      </div>
    </li>
  )
}

/** One line of the task's story: its words, its mark and, for an action, how it ended. */
function StoryLine({ entry }: { entry: StoryEntry }) {
  const { t, language, zone } = useI18n()
  let Icon: LucideIcon = Check
  let title: ReactNode
  let meta: ReactNode = null
  if (entry.kind === "noticed") {
    Icon = Eye
    const marker = "\u0000"
    const [before = "", after = ""] = t("storyNoticed", { source: marker }).split(marker)
    title = (
      <>
        {before}
        <bdi>{entry.source}</bdi>
        {after}
      </>
    )
    meta = entry.dropped ? <Badge>{t("textRemovedBadge")}</Badge> : null
  } else if (entry.kind === "history") {
    const key = reasonKeys[entry.reason]
    title = key ? t(key) : entry.reason.replaceAll("_", " ")
    meta = stateLabel(t, entry.state)
  } else if (entry.kind === "prepared") {
    Icon = Lightbulb
    title = t("storyPrepared")
  } else if (entry.kind === "action") {
    const outcome = outcomeOf({ id: "", label: entry.label, state: entry.state, outcome: entry.outcome, at: entry.at, receipt: null }, t)
    Icon = entry.outcome === "confirmed" ? Check : entry.outcome === "known_not_sent" ? X : entry.outcome === "unknown" ? CircleHelp : Clock
    title = entry.label
    meta = <Badge tone={outcome.tone}>{outcome.text}</Badge>
  } else {
    Icon = Bell
    title = t("storyReminder", { state: t(reminderKeys[entry.state]) })
  }
  return (
    <li className="hy-timeline__item" data-story={entry.kind}>
      <span className="hy-list__icon" aria-hidden="true">
        <Icon />
      </span>
      <div className="hy-timeline__body">
        <p>
          <b>{title}</b>
        </p>
        {meta ? <div className="hy-meta">{meta}</div> : null}
      </div>
      <time className="hy-list__meta jc-mono text-xs text-ink-muted" dateTime={entry.at}>
        {formatInstant(entry.at, zone, language)}
      </time>
    </li>
  )
}

function Section(props: { id: string; title: string; children: ReactNode }) {
  return (
    <section className="hy-stack gap-2.5 border-t border-line pt-4" aria-labelledby={props.id}>
      <h3 className="john-subhead" id={props.id}>
        {props.title}
      </h3>
      {props.children}
    </section>
  )
}

function Body({ detail, onPhone }: { detail: Detail; onPhone: boolean }) {
  const { t, language, zone } = useI18n()
  const { why } = detail
  const { lan } = useApp()
  const open = why.state !== "closed" && why.state !== "cancelled"
  const story = taskStory(detail)
  return (
    <div className="hy-stack gap-5">
      <header className="hy-stack gap-2.5">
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
      </header>

      {/* The signature: how far John has followed this task through, from the data alone. */}
      <div className="hy-stack gap-2">
        <p className="john-subhead">{t("followThrough")}</p>
        <FollowThrough on={phasesOn(detail)} full />
      </div>

      {/* What the owner can do sits under what it acts on (VectorLab Detail: actions in the header). */}
      {lan ? (
        <Waiting feature="lan" />
      ) : open ? (
        <TaskActions task={{ id: why.id, handle: detail.handle, state: why.state }} hint variant="focus" />
      ) : null}

      <Section id={`why-${why.id}`} title={t("whyTitle")}>
        {why.first_seen ? (
          <p className="hy-meta">{t("firstSeen", { when: formatInstant(why.first_seen, zone, language) })}</p>
        ) : null}
        {detail.evidence.map((item, index) => (
          <blockquote key={index} className="hy-evidence">
            <p>
              {item.dropped ? (
                <span className="inline-flex flex-wrap items-center gap-2 text-ink-muted">
                  <Badge>{t("textRemovedBadge")}</Badge>
                  {t("textRemoved")}
                </span>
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
          <p className="text-sm text-ink">
            <Text value={why.next_step} />
          </p>
        </Section>
      ) : null}

      {detail.preparation ? (
        <Section id={`prep-${why.id}`} title={t("preparedTitle")}>
          <div className="rounded-lg border border-line bg-[var(--surface-raised)] p-3">
            <p className="text-sm text-ink">
              <Text value={detail.preparation.text} />
            </p>
            <p className="hy-meta jc-mono mt-1.5">{formatInstant(detail.preparation.at, zone, language)}</p>
          </div>
        </Section>
      ) : null}

      {detail.actions.length > 0 ? (
        <Section id={`act-${why.id}`} title={t("actionsTitle")}>
          <ul className="hy-list overflow-clip rounded-lg border border-line">
            {detail.actions.map((action) => (
              <Receipt key={action.id} action={action} />
            ))}
          </ul>
        </Section>
      ) : null}

      {/* One story, oldest first: noticed, remembered, prepared, acted, checked, reminded. */}
      {story.length > 0 ? (
        <Section id={`story-${why.id}`} title={t("storyTitle")}>
          <ol className="hy-timeline" data-testid="task-story">
            {story.map((entry, i) => (
              <StoryLine key={i} entry={entry} />
            ))}
          </ol>
        </Section>
      ) : null}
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
      <div className={onPhone ? "hy-glass hy-glass--card p-4" : undefined}>
        <DataView resource={resource} skeletonRows={2}>
          {(detail) => <Body detail={detail} onPhone={onPhone} />}
        </DataView>
      </div>
    </div>
  )
}
