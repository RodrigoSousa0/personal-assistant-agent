import { ArrowUp, CalendarDays, ChevronRight, Clock, Eye, Lightbulb, TriangleAlert, type LucideIcon } from "lucide-react"
import { useState, type CSSProperties, type FormEvent, type ReactNode } from "react"
import type { InboxItem, Task, TodayItem } from "@/api/types"
import { ConfirmationCard } from "@/components/ConfirmationCard"
import { ApprovalCard } from "@/components/ApprovalCard"
import { FocusCard } from "@/components/Focus"
import { ModelChip } from "@/components/ModelChip"
import { ReadAloud, spokenToday } from "@/components/ReadAloud"
import { dayMarks, Timeline } from "@/components/Timeline"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { DataView, FollowThrough, PartialNote, SectionTitle, Text, Tip } from "@/components/ui"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { greetingKey, localHour } from "@/lib/dayTime"
import { formatDue, formatTime } from "@/lib/format"
import { InspectorSlot, useHasInspector } from "@/lib/inspector"
import { useLayout } from "@/lib/layout"
import { rowPhases } from "@/lib/phases"
import { hrefFor } from "@/lib/route"
import { failingSources, needsYou, nextExpiry, pickFocus, taskFor } from "@/lib/today"
import { formatLeft, useCountdown, useNow } from "@/lib/useNow"
import { MAX_LINE, useChat } from "@/state/chat"
import { useFeatures } from "@/state/features"

const SHOWN = 4

/** A glass panel with a heading and its rows: the one section pattern of Today and Tasks. */
function Panel(props: { id: string; title: string; icon: LucideIcon; count: number; children: ReactNode }) {
  return (
    <section className="hy-glass hy-glass--card john-panel" aria-labelledby={props.id}>
      <div className="jc-panel-head">
        <SectionTitle id={props.id} icon={props.icon} count={props.count}>
          {props.title}
        </SectionTitle>
      </div>
      {props.children}
    </section>
  )
}

/** A panel with at most four rows; the rest are one tap away. Open or closed lives in memory only. */
function Section(props: { id: string; title: string; icon: LucideIcon; count: number; children: ReactNode[]; all?: boolean; more?: number }) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const limit = props.all || open ? props.children.length : SHOWN
  const hidden = props.children.length - limit
  return (
    <Panel id={props.id} title={props.title} icon={props.icon} count={props.count}>
      <ul className="hy-list">{props.children.slice(0, limit)}</ul>
      {props.more ? <p className="hy-meta border-t border-line px-4 py-3">{t("moreNotShown", { n: props.more })}</p> : null}
      {!props.all && props.children.length > SHOWN ? (
        <div className="border-t border-line px-2 py-1">
          <button type="button" className="hy-btn hy-btn--ghost hy-btn--sm min-h-12 md:min-h-8" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? t("showLess") : t("showMore", { n: hidden > 0 ? hidden : props.children.length - SHOWN })}
          </button>
        </div>
      ) : null}
    </Panel>
  )
}

/** The chevron of a row that only opens something (Hyaline CellList): on a touch screen, where no
 * hover can say so, it is what tells a row that opens apart from a row that only informs. */
const opens = <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-ink-muted" />

function Row(props: { children: ReactNode; href?: string | null; lead?: ReactNode }) {
  return (
    <li className="hy-list__row john-row items-center">
      {props.lead}
      <div className="hy-list__body min-w-0">
        {props.href ? (
          <a href={props.href} className="john-row__title">
            {props.children}
          </a>
        ) : (
          props.children
        )}
      </div>
      {props.href ? opens : null}
    </li>
  )
}

function ApprovalNeed(props: { approval: InboxItem; open: boolean; onToggle: () => void }) {
  const { t } = useI18n()
  const { lan } = useApp()
  const { features } = useFeatures()
  const left = useCountdown(props.approval.expires_at)
  return (
    <li className="hy-list__row jc-stripe flex-wrap items-center gap-3" data-stripe="approval" data-testid="need-approval">
      <MiniRing at={props.approval.expires_at} />
      <div className="hy-list__body min-w-0">
        <p className="john-row__title">
          <Text value={props.approval.preview} />
        </p>
        <p className={`hy-meta jc-mono ${left.expired ? "" : left.remainingMs < 120_000 ? "text-warning" : ""}`}>
          {left.expired ? t("expired") : t("expiresIn", { left: formatLeft(left.remainingMs, t) })}
        </p>
      </div>
      {features.approvals === "on" && !lan ? (
        <button
          type="button"
          className="hy-btn hy-btn--sm min-h-12 md:min-h-8"
          aria-expanded={props.open}
          aria-label={props.open ? undefined : t("openApprovalFor", { what: props.approval.preview ?? t("hidden") })}
          onClick={props.onToggle}
        >
          {props.open ? t("hideCard") : t("openApproval")}
        </button>
      ) : null}
      {props.open ? (
        <div className="w-full">
          <ApprovalCard actionId={props.approval.id} />
        </div>
      ) : features.approvals !== "on" ? (
        <div className="w-full">
          <Waiting feature="approvals" />
        </div>
      ) : lan ? (
        <div className="w-full">
          <Waiting feature="lanApproval" />
        </div>
      ) : null}
    </li>
  )
}

/** "Gmail needs fixing": the name is the source's own label, shown as text, with no other source text. */
function SourceLine({ name }: { name: string | null }) {
  const { t } = useI18n()
  if (name === null) return <>{t("aSourceNeedsFixing")}</>
  const marker = "\u0000"
  const [before = "", after = ""] = t("sourceNeedsFixing", { name: marker }).split(marker)
  return (
    <>
      {before}
      <bdi>{name}</bdi>
      {after}
    </>
  )
}

/** The small countdown ring of an approval row: the share of the window left, amber near the end. */
function MiniRing({ at }: { at: string }) {
  const left = useCountdown(at)
  const style = { "--hy-p": left.fraction } as CSSProperties
  return <span className={`hy-expiry shrink-0${left.remainingMs < 120_000 ? " is-low" : ""}`} style={style} aria-hidden="true" />
}

/**
 * The AI input of Today (KokonutUI's input family, our own code): one line to John in the owner's
 * own words, in an elevated field with the model chip and the send button. The label stays visible
 * (it is not the placeholder, which is an example of how to say it), and the waiting note sits
 * inside the same field.
 */
function QuickAdd() {
  const { t } = useI18n()
  const { features } = useFeatures()
  const chat = useChat()
  const [text, setText] = useState("")
  const waiting = features.chat !== "on"
  const note = "quick-add-note"
  const field = "quick-add-field"
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (waiting || text.trim() === "") return
    if (await chat.send(text, "quick")) setText("")
  }
  return (
    <form className="jc-composer" onSubmit={(event) => void submit(event)} aria-label={t("quickAdd")}>
      <label className="jc-composer__label" htmlFor={field}>
        {t("quickAddLabel")}
      </label>
      <input
        id={field}
        className="min-h-11 md:min-h-7"
        placeholder={t("quickAddPlaceholder")}
        maxLength={MAX_LINE}
        autoComplete="off"
        value={text}
        disabled={waiting}
        aria-describedby={waiting ? note : undefined}
        onChange={(event) => setText(event.target.value)}
      />
      <div className="jc-composer__bar">
        {waiting ? <Waiting feature="chat" id={note} /> : <ModelChip />}
        <Tip label={t("send")} shortcut="Enter" align="end">
          <button type="submit" className="hy-btn hy-btn--primary jc-send" disabled={waiting || chat.sending || text.trim() === ""} aria-label={t("send")}>
            <ArrowUp aria-hidden="true" />
          </button>
        </Tip>
      </div>
    </form>
  )
}

function TaskRow(props: { item: TodayItem; task: Task | null; hintId: string; stripe: "overdue" | "due" }) {
  const { t, language, zone } = useI18n()
  const task = props.task
  return (
    <li className="hy-list__row john-row jc-stripe flex-wrap items-center gap-x-3 gap-y-2" data-stripe={props.stripe}>
      <div className="hy-list__body min-w-0">
        {props.item.task_id ? (
          <a href={hrefFor("tasks", props.item.task_id)} className="john-row__title">
            <Text value={task?.title ?? props.item.text} />
          </a>
        ) : (
          <p className="john-row__title">
            <Text value={props.item.text} />
          </p>
        )}
        {task ? (
          <div className="mt-1 flex items-center gap-3">
            <FollowThrough on={rowPhases(task)} />
            <p className="hy-meta jc-mono">{formatDue(task, zone, language, t)}</p>
          </div>
        ) : null}
      </div>
      {task ? (
        <div className="john-row__actions">
          <TaskActions task={task} describedBy={props.hintId} />
        </div>
      ) : null}
    </li>
  )
}

/**
 * Today. On a phone it is one column in Studio's order. On a desktop the same panels are sorted by
 * who acts (Hyaline Assistant rule 2): what needs the owner on the left (the focus card, "Needs
 * you", overdue and due today), and the day John watches on the right (the timeline, the calendar,
 * what went quiet, what John cannot see). Two columns from 1280px; one below.
 */
export function TodayScreen() {
  const { t, language, zone } = useI18n()
  const { today, tasks, inbox, sources, confirmations, lan } = useApp()
  const { features } = useFeatures()
  const layout = useLayout()
  const inspector = useHasInspector()
  const [openApproval, setOpenApproval] = useState<string | null>(null)

  const now = useNow(15_000, nextExpiry(inbox.data)).getTime()
  const needs = needsYou(inbox.data, tasks.data, confirmations.data, failingSources(sources.data, today.data), now)
  const focus = pickFocus(inbox.data, tasks.data, today.data, now)
  // The approval in the focus card is said there once, not again as the first row below it.
  const listed = needs.filter((n) => !(focus?.kind === "approval" && n.kind === "approval" && n.approval.id === focus.approval.id))

  return (
    <DataView resource={today} skeletonRows={3}>
      {(data) => {
        const section = (kind: string) => data.sections.find((s) => s.kind === kind)?.items ?? []
        const cut = (kind: string) => data.sections.find((s) => s.kind === kind)?.more ?? 0
        const overdue = section("overdue")
        const dueToday = section("due_today")
        const calendar = section("calendar").filter((i) => i.at !== null)
        const stale = section("stale")
        const hintId = "today-commands-line"
        const first = tasks.data?.tasks.find((x) => x.state !== "proposed")
        const review = (id: string) => setOpenApproval(openApproval === id ? null : id)

        const partial = tasks.status === "error" || inbox.status === "error" ? <PartialNote /> : null
        const quick = <QuickAdd />
        const focusCard = <FocusCard focus={focus} waiting={needs.length} onReview={review} reviewing={openApproval} />
        const glance = <Timeline date={data.date} zone={zone} marks={dayMarks(data, tasks.data?.tasks ?? [], inbox.data, now)} />
        const needsPanel = (
          <Panel id="needs-title" title={t("needsYou")} icon={TriangleAlert} count={listed.length}>
            {listed.length === 0 ? <p className="hy-secondary px-4 pb-4 text-ink-muted">{t(needs.length > 0 ? "needsNothingElse" : "needsNothing")}</p> : null}
            <ul className="hy-list">
              {listed.map((need) =>
                need.kind === "approval" ? (
                  <ApprovalNeed
                    key={need.key}
                    approval={need.approval}
                    open={openApproval === need.approval.id}
                    onToggle={() => setOpenApproval(openApproval === need.approval.id ? null : need.approval.id)}
                  />
                ) : need.kind === "held" ? (
                  <li key={need.key} className="hy-list__row">
                    <div className="w-full">
                      <ConfirmationCard item={need.item} />
                    </div>
                  </li>
                ) : need.kind === "source" ? (
                  <li key={need.key} className="hy-list__row john-row jc-stripe items-center gap-3" data-stripe="source" data-testid="need-source">
                    <span className="hy-list__icon hy-list__icon--danger" aria-hidden="true">
                      <Eye />
                    </span>
                    <div className="hy-list__body min-w-0">
                      <a href={hrefFor("more", "sources")} className="john-row__title">
                        <SourceLine name={need.name} />
                      </a>
                      <p className="hy-meta">{t("blindSpot")}</p>
                    </div>
                    {opens}
                  </li>
                ) : (
                  <li key={need.key} className="hy-list__row john-row jc-stripe flex-wrap items-center gap-x-3 gap-y-2" data-stripe="suggestion">
                    <span className="hy-list__icon" aria-hidden="true">
                      <Lightbulb />
                    </span>
                    <div className="hy-list__body min-w-0">
                      <a href={hrefFor("tasks", need.task.id)} className="john-row__title">
                        <Text value={need.task.title} />
                      </a>
                      <div className="mt-1 flex items-center gap-3">
                        <FollowThrough on={rowPhases(need.task)} />
                        <p className="hy-meta">{t("suggested")}</p>
                      </div>
                    </div>
                    <div className="john-row__actions">
                      <TaskActions task={need.task} describedBy={hintId} />
                    </div>
                  </li>
                ),
              )}
            </ul>
            {inbox.data && inbox.data.more > 0 ? <p className="hy-meta border-t border-line px-4 py-3">{t("moreApprovals", { n: inbox.data.more })}</p> : null}
            {lan ? (
              <div className="px-4 py-3">
                <Waiting feature="lan" />
              </div>
            ) : features.commands !== "on" && needs.some((n) => n.kind === "proposal") ? (
              <div className="px-4 py-3">
                <Waiting feature="commands" handle={tasks.data?.tasks.find((x) => x.state === "proposed")?.handle} id={hintId} />
              </div>
            ) : null}
          </Panel>
        )
        const overduePanel =
          overdue.length > 0 ? (
            <Section id="overdue-title" title={t("overdue")} icon={TriangleAlert} count={overdue.length} more={cut("overdue")}>
              {overdue.map((item, i) => (
                <TaskRow key={`o-${i}`} item={item} task={taskFor(tasks.data, item)} hintId={hintId} stripe="overdue" />
              ))}
            </Section>
          ) : null
        const duePanel =
          dueToday.length > 0 ? (
            <Section id="due-title" title={t("dueToday")} icon={Clock} count={dueToday.length} more={cut("due_today")}>
              {dueToday.map((item, i) => (
                <TaskRow key={`d-${i}`} item={item} task={taskFor(tasks.data, item)} hintId={hintId} stripe="due" />
              ))}
            </Section>
          ) : null
        const commandsLine =
          (overdue.length > 0 || dueToday.length > 0) && !lan && features.commands !== "on" && first && needs.every((n) => n.kind !== "proposal") ? (
            <Waiting feature="commands" handle={first.handle} id={hintId} />
          ) : null
        const calendarPanel =
          calendar.length > 0 ? (
            <Section id="calendar-title" title={t("calendar")} icon={CalendarDays} count={calendar.length} more={cut("calendar")}>
              {calendar.map((item, i) => (
                <Row key={`c-${i}`} lead={<span className="hy-num w-11 shrink-0 font-mono text-xs text-ink-muted">{formatTime(item.at ?? "", zone, language)}</span>}>
                  <span className="john-row__title">
                    <Text value={item.text} />
                  </span>
                </Row>
              ))}
            </Section>
          ) : null
        const stalePanel =
          stale.length > 0 ? (
            <Section id="stale-title" title={t("stale")} icon={Eye} count={stale.length} more={cut("stale")}>
              {stale.map((item, i) => (
                <Row key={`s-${i}`} href={item.task_id ? hrefFor("tasks", item.task_id) : null}>
                  <Text value={item.text} />
                </Row>
              ))}
            </Section>
          ) : null
        // What is read aloud is the text on this screen: what needs the owner, then what is due today.
        const titles = [
          ...needs.flatMap((n) => (n.kind === "approval" ? [n.approval.preview] : n.kind === "proposal" ? [n.task.title] : [])),
          ...dueToday.map((item) => taskFor(tasks.data, item)?.title ?? item.text),
        ].filter((title): title is string => title !== null && title !== "")
        const aloud = spokenToday(t, t(greetingKey(localHour(new Date(now), zone))), needs.length, titles)
        const counters = (
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
            <ul className="jc-counters" aria-label={t("countersLabel")} data-testid="counters">
              <li className="jc-counter" style={{ "--jc-tone": "var(--warning)" } as CSSProperties}>
                <i aria-hidden="true" />
                <b>{needs.length}</b> {t("countNeedsYou")}
              </li>
              <li className="jc-counter" style={{ "--jc-tone": "var(--info)" } as CSSProperties}>
                <i aria-hidden="true" />
                <b>{overdue.length + dueToday.length}</b> {t("countDueToday")}
              </li>
              <li className="jc-counter">
                <i aria-hidden="true" />
                <b>{calendar.length}</b> {t("countCalendar")}
              </li>
            </ul>
            <ReadAloud text={aloud} />
          </div>
        )
        const day = (
          <>
            {glance}
            {calendarPanel}
            {stalePanel}
          </>
        )

        if (layout === "desktop") {
          return (
            <>
              {partial}
              {counters}
              <div className="hy-stack min-w-0 gap-3">
                {focusCard}
                {quick}
                {needsPanel}
                {overduePanel}
                {duePanel}
                {commandsLine}
              </div>
              {inspector ? (
                <InspectorSlot>
                  <div className="hy-stack gap-3 p-4" data-testid="today-rail">
                    {day}
                  </div>
                </InspectorSlot>
              ) : (
                <div className="grid items-start gap-3 lg:grid-cols-2" data-testid="today-rail">
                  {day}
                </div>
              )}
            </>
          )
        }
        return (
          <>
            {partial}
            {counters}
            {focusCard}
            {quick}
            {glance}
            {needsPanel}
            {overduePanel}
            {duePanel}
            {commandsLine}
            {calendarPanel}
            {stalePanel}
          </>
        )
      }}
    </DataView>
  )
}
