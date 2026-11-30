import { CalendarDays, ChevronRight, Clock, Eye, Lightbulb, Send, ShieldCheck, TriangleAlert, type LucideIcon } from "lucide-react"
import { useRef, useState, type FormEvent, type ReactNode, type Ref } from "react"
import type { InboxItem, Task, TodayItem } from "@/api/types"
import { ConfirmationCard } from "@/components/ConfirmationCard"
import { ApprovalCard } from "@/components/ApprovalCard"
import { FocusCard } from "@/components/Focus"
import { dayMarks, Timeline } from "@/components/Timeline"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { DataView, PartialNote, SectionTitle, Text, Tip } from "@/components/ui"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDue, formatTime } from "@/lib/format"
import { useLayout } from "@/lib/layout"
import { hrefFor } from "@/lib/route"
import { failingSources, needsYou, pickFocus, taskFor } from "@/lib/today"
import { formatLeft, useCountdown } from "@/lib/useNow"
import { MAX_LINE, useChat } from "@/state/chat"
import { useFeatures } from "@/state/features"

const SHOWN = 4

/** A glass panel with a heading and its rows: the one section pattern of Today and Tasks. */
function Panel(props: { id: string; title: string; icon: LucideIcon; count: number; children: ReactNode; sectionRef?: Ref<HTMLElement> }) {
  return (
    <section ref={props.sectionRef} className="hy-glass hy-glass--card john-panel" aria-labelledby={props.id}>
      <div className="px-4 pt-4 pb-3 md:px-5">
        <SectionTitle id={props.id} icon={props.icon} count={props.count}>
          {props.title}
        </SectionTitle>
      </div>
      {props.children}
    </section>
  )
}

/** A panel with at most four rows; the rest are one tap away. Open or closed lives in memory only. */
function Section(props: { id: string; title: string; icon: LucideIcon; count: number; children: ReactNode[]; all?: boolean }) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const limit = props.all || open ? props.children.length : SHOWN
  const hidden = props.children.length - limit
  return (
    <Panel id={props.id} title={props.title} icon={props.icon} count={props.count}>
      <ul className="hy-list">{props.children.slice(0, limit)}</ul>
      {!props.all && props.children.length > SHOWN ? (
        <div className="border-t border-line px-2 py-1">
          <button type="button" className="hy-btn hy-btn--ghost hy-btn--sm min-h-12 md:min-h-9" aria-expanded={open} onClick={() => setOpen(!open)}>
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
    <li className="hy-list__row john-row items-center md:px-5">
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
    <li className="hy-list__row flex-wrap items-center gap-3 md:px-5" data-testid="need-approval">
      <span className="hy-list__icon hy-list__icon--warning" aria-hidden="true">
        <ShieldCheck />
      </span>
      <div className="hy-list__body min-w-0">
        <p className="john-row__title">
          <Text value={props.approval.preview} />
        </p>
        <p className={`hy-meta ${left.expired ? "" : left.remainingMs < 120_000 ? "text-warning" : ""}`}>
          {left.expired ? t("expired") : t("expiresIn", { left: formatLeft(left.remainingMs, t) })}
        </p>
      </div>
      {features.approvals === "on" && !lan ? (
        <button type="button" className="hy-btn hy-btn--sm min-h-12 md:min-h-9" aria-expanded={props.open} onClick={props.onToggle}>
          {props.open ? t("hideCard") : t("review")}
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

/** One line to John, in the owner's own words. The label stays visible (it is not the placeholder,
 * which is an example of how to say it), and the waiting note sits inside the same glass. */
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
    <form className="hy-glass hy-glass--card hy-stack gap-2 p-3 md:px-4" onSubmit={(event) => void submit(event)} aria-label={t("quickAdd")}>
      <label className="hy-label px-1 text-ink-muted" htmlFor={field}>
        {t("quickAddLabel")}
      </label>
      <div className="flex items-center gap-2">
        <input
          id={field}
          className="hy-input h-12 min-w-0 flex-1 md:h-11"
          placeholder={t("quickAddPlaceholder")}
          maxLength={MAX_LINE}
          autoComplete="off"
          value={text}
          disabled={waiting}
          aria-describedby={waiting ? note : undefined}
          onChange={(event) => setText(event.target.value)}
        />
        <Tip label={t("send")} align="end">
          <button type="submit" className="hy-btn hy-btn--primary hy-btn--icon size-12 md:size-11" disabled={waiting || chat.sending || text.trim() === ""} aria-label={t("send")}>
            <Send aria-hidden="true" />
          </button>
        </Tip>
      </div>
      {waiting ? <Waiting feature="chat" id={note} /> : null}
    </form>
  )
}

function TaskRow(props: { item: TodayItem; task: Task | null; hintId: string }) {
  const { t, language, zone } = useI18n()
  const task = props.task
  return (
    <li className="hy-list__row john-row flex-wrap items-center gap-x-3 gap-y-2 md:px-5">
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
        {task ? <p className="hy-meta">{formatDue(task, zone, language, t)}</p> : null}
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
  const [openApproval, setOpenApproval] = useState<string | null>(null)
  const needsRef = useRef<HTMLElement>(null)

  const needs = needsYou(inbox.data, tasks.data, confirmations.data, failingSources(sources.data, today.data))
  const focus = pickFocus(inbox.data, tasks.data, today.data)

  return (
    <DataView resource={today} skeletonRows={3}>
      {(data) => {
        const section = (kind: string) => data.sections.find((s) => s.kind === kind)?.items ?? []
        const overdue = section("overdue")
        const dueToday = section("due_today")
        const calendar = section("calendar").filter((i) => i.at !== null)
        const stale = section("stale")
        const blind = section("sources")
        const hintId = "today-commands-line"
        const first = tasks.data?.tasks.find((x) => x.state !== "proposed")
        const review = (id: string) => {
          setOpenApproval(id)
          needsRef.current?.scrollIntoView?.({ block: "start" })
        }

        const partial = tasks.status === "error" || inbox.status === "error" ? <PartialNote /> : null
        const quick = <QuickAdd />
        const focusCard = <FocusCard focus={focus} waiting={needs.length} onReview={review} reviewing={openApproval} />
        const glance = <Timeline date={data.date} zone={zone} marks={dayMarks(data, tasks.data?.tasks ?? [], inbox.data)} />
        const needsPanel = (
          <Panel id="needs-title" title={t("needsYou")} icon={TriangleAlert} count={needs.length} sectionRef={needsRef}>
            {needs.length === 0 ? <p className="hy-secondary px-4 pb-4 text-ink-muted md:px-5">{t("needsNothing")}</p> : null}
            <ul className="hy-list">
              {needs.map((need) =>
                need.kind === "approval" ? (
                  <ApprovalNeed
                    key={need.key}
                    approval={need.approval}
                    open={openApproval === need.approval.id}
                    onToggle={() => setOpenApproval(openApproval === need.approval.id ? null : need.approval.id)}
                  />
                ) : need.kind === "held" ? (
                  <li key={need.key} className="hy-list__row md:px-5">
                    <div className="w-full">
                      <ConfirmationCard item={need.item} />
                    </div>
                  </li>
                ) : need.kind === "source" ? (
                  <li key={need.key} className="hy-list__row john-row items-center gap-3 md:px-5" data-testid="need-source">
                    <span className="hy-list__icon hy-list__icon--warning" aria-hidden="true">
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
                  <li key={need.key} className="hy-list__row john-row flex-wrap items-center gap-x-3 gap-y-2 md:px-5">
                    <span className="hy-list__icon" aria-hidden="true">
                      <Lightbulb />
                    </span>
                    <div className="hy-list__body min-w-0">
                      <a href={hrefFor("tasks", need.task.id)} className="john-row__title">
                        <Text value={need.task.title} />
                      </a>
                      <p className="hy-meta">{t("suggested")}</p>
                    </div>
                    <div className="john-row__actions">
                      <TaskActions task={need.task} describedBy={hintId} />
                    </div>
                  </li>
                ),
              )}
            </ul>
            {inbox.data && inbox.data.more > 0 ? <p className="hy-meta border-t border-line px-4 py-3 md:px-5">{t("moreApprovals", { n: inbox.data.more })}</p> : null}
            {lan ? (
              <div className="px-4 pb-4 md:px-5">
                <Waiting feature="lan" />
              </div>
            ) : features.commands !== "on" && needs.some((n) => n.kind === "proposal") ? (
              <div className="px-4 pb-4 md:px-5">
                <Waiting feature="commands" handle={tasks.data?.tasks.find((x) => x.state === "proposed")?.handle} id={hintId} />
              </div>
            ) : null}
          </Panel>
        )
        const overduePanel =
          overdue.length > 0 ? (
            <Section id="overdue-title" title={t("overdue")} icon={TriangleAlert} count={overdue.length}>
              {overdue.map((item, i) => (
                <TaskRow key={`o-${i}`} item={item} task={taskFor(tasks.data, item)} hintId={hintId} />
              ))}
            </Section>
          ) : null
        const duePanel =
          dueToday.length > 0 ? (
            <Section id="due-title" title={t("dueToday")} icon={Clock} count={dueToday.length}>
              {dueToday.map((item, i) => (
                <TaskRow key={`d-${i}`} item={item} task={taskFor(tasks.data, item)} hintId={hintId} />
              ))}
            </Section>
          ) : null
        const commandsLine =
          (overdue.length > 0 || dueToday.length > 0) && !lan && features.commands !== "on" && first && needs.every((n) => n.kind !== "proposal") ? (
            <Waiting feature="commands" handle={first.handle} id={hintId} />
          ) : null
        const calendarPanel =
          calendar.length > 0 ? (
            <Section id="calendar-title" title={t("calendar")} icon={CalendarDays} count={calendar.length}>
              {calendar.map((item, i) => (
                <Row key={`c-${i}`} lead={<span className="hy-num w-12 shrink-0 font-mono text-sm text-ink-muted">{formatTime(item.at ?? "", zone, language)}</span>}>
                  <span className="john-row__title">
                    <Text value={item.text} />
                  </span>
                </Row>
              ))}
            </Section>
          ) : null
        const stalePanel =
          stale.length > 0 ? (
            <Section id="stale-title" title={t("stale")} icon={Eye} count={stale.length}>
              {stale.map((item, i) => (
                <Row key={`s-${i}`} href={item.task_id ? hrefFor("tasks", item.task_id) : null}>
                  <Text value={item.text} />
                </Row>
              ))}
            </Section>
          ) : null
        const blindPanel =
          blind.length > 0 ? (
            <Section id="blind-title" title={t("cannotSee")} icon={TriangleAlert} count={blind.length} all>
              {blind.map((item, i) => (
                <li key={`b-${i}`} className="hy-list__row john-row items-center md:px-5">
                  <div className="hy-list__body min-w-0">
                    <a href={hrefFor("more", "sources")} className="john-row__title">
                      <Text value={item.text} />
                    </a>
                    <p className="hy-meta">{t("blindSpot")}</p>
                  </div>
                  {opens}
                </li>
              ))}
            </Section>
          ) : null

        if (layout === "desktop") {
          return (
            <>
              {partial}
              {quick}
              <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(320px,380px)]">
                <div className="hy-stack min-w-0 gap-4">
                  {focusCard}
                  {needsPanel}
                  {overduePanel}
                  {duePanel}
                  {commandsLine}
                </div>
                <div className="hy-stack min-w-0 gap-4" data-testid="today-rail">
                  {glance}
                  {calendarPanel}
                  {stalePanel}
                  {blindPanel}
                </div>
              </div>
            </>
          )
        }
        return (
          <>
            {partial}
            {quick}
            {focusCard}
            {glance}
            {needsPanel}
            {overduePanel}
            {duePanel}
            {commandsLine}
            {calendarPanel}
            {stalePanel}
            {blindPanel}
          </>
        )
      }}
    </DataView>
  )
}
