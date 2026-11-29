import { CalendarDays, Clock, Eye, Lightbulb, Send, ShieldCheck, TriangleAlert, type LucideIcon } from "lucide-react"
import { useRef, useState, type FormEvent, type ReactNode } from "react"
import type { Task, TodayItem } from "@/api/types"
import { ConfirmationCard } from "@/components/ConfirmationCard"
import { ApprovalCard } from "@/components/ApprovalCard"
import { FocusCard } from "@/components/Focus"
import { dayMarks, Timeline } from "@/components/Timeline"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { DataView, PartialNote, Text } from "@/components/ui"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDue, formatTime } from "@/lib/format"
import { hrefFor } from "@/lib/route"
import { failingSources, needsYou, pickFocus, taskFor } from "@/lib/today"
import { formatLeft, useCountdown } from "@/lib/useNow"
import { MAX_LINE, useChat } from "@/state/chat"
import { useFeatures } from "@/state/features"
import type { InboxItem } from "@/api/types"

const SHOWN = 4

/** A card with a heading and at most four rows; the rest are one tap away. Open or closed lives in
 * memory only. */
function Section(props: { id: string; title: string; icon: LucideIcon; count: number; children: ReactNode[]; all?: boolean }) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const Icon = props.icon
  const limit = props.all || open ? props.children.length : SHOWN
  const hidden = props.children.length - limit
  return (
    <section className="hy-glass hy-glass--card hy-pad--sm hy-stack gap-2 md:p-5" aria-labelledby={props.id}>
      <h2 className="hy-title flex items-center gap-2" id={props.id}>
        <Icon aria-hidden="true" className="size-4 text-ink-muted" />
        {props.title}
        <span className="hy-meta hy-num ml-1">{props.count}</span>
      </h2>
      <ul className="hy-list">{props.children.slice(0, limit)}</ul>
      {!props.all && props.children.length > SHOWN ? (
        <button type="button" className="hy-btn hy-btn--ghost hy-btn--sm w-fit" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? t("showLess") : t("showMore", { n: hidden > 0 ? hidden : props.children.length - SHOWN })}
        </button>
      ) : null}
    </section>
  )
}

function Row(props: { children: ReactNode; actions?: ReactNode; href?: string | null }) {
  return (
    <li className="hy-list__row flex-wrap items-center gap-3">
      <div className="hy-list__body min-w-0">{props.href ? <a href={props.href} className="underline-offset-4 hover:underline">{props.children}</a> : props.children}</div>
      {props.actions}
    </li>
  )
}

function ApprovalNeed(props: { approval: InboxItem; open: boolean; onToggle: () => void }) {
  const { t } = useI18n()
  const { lan } = useApp()
  const { features } = useFeatures()
  const left = useCountdown(props.approval.expires_at)
  return (
    <li className="hy-list__row flex-wrap items-center gap-3" data-testid="need-approval">
      <span className="hy-list__icon hy-list__icon--warning" aria-hidden="true">
        <ShieldCheck />
      </span>
      <div className="hy-list__body min-w-0">
        <b className="break-words">
          <Text value={props.approval.preview} />
        </b>
        <br />
        <span className="hy-meta">{left.expired ? t("expired") : t("expiresIn", { left: formatLeft(left.remainingMs, t) })}</span>
      </div>
      {features.approvals === "on" && !lan ? (
        <button type="button" className="hy-btn hy-btn--sm min-h-12 md:min-h-0" aria-expanded={props.open} onClick={props.onToggle}>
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

function QuickAdd() {
  const { t } = useI18n()
  const { features } = useFeatures()
  const chat = useChat()
  const [text, setText] = useState("")
  const waiting = features.chat !== "on"
  const note = "quick-add-note"
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (waiting || text.trim() === "") return
    if (await chat.send(text, "quick")) setText("")
  }
  return (
    <form className="hy-stack gap-2" onSubmit={(event) => void submit(event)} aria-label={t("quickAdd")}>
      <div className="hy-glass hy-glass--card hy-cell gap-2 p-2">
        <input
          className="hy-input h-12 min-w-0 flex-1 md:h-10"
          aria-label={t("quickAddLabel")}
          placeholder={t("quickAddPlaceholder")}
          maxLength={MAX_LINE}
          value={text}
          disabled={waiting}
          aria-describedby={waiting ? note : undefined}
          onChange={(event) => setText(event.target.value)}
        />
        <button type="submit" className="hy-btn hy-btn--primary hy-btn--icon size-12 md:size-10" disabled={waiting || chat.sending || text.trim() === ""} aria-label={t("send")}>
          <Send aria-hidden="true" />
        </button>
      </div>
      {waiting ? <Waiting feature="chat" id={note} /> : null}
    </form>
  )
}

function TaskRow(props: { item: TodayItem; task: Task | null; hintId: string }) {
  const { t, language, zone } = useI18n()
  const task = props.task
  return (
    <li className="hy-list__row flex-wrap items-center gap-3">
      <div className="hy-list__body min-w-0">
        {props.item.task_id ? (
          <a href={hrefFor("tasks", props.item.task_id)} className="font-medium underline-offset-4 hover:underline">
            <Text value={task?.title ?? props.item.text} />
          </a>
        ) : (
          <b>
            <Text value={props.item.text} />
          </b>
        )}
        {task ? (
          <>
            <br />
            <span className="hy-meta">{formatDue(task, zone, language, t)}</span>
          </>
        ) : null}
      </div>
      {task ? <TaskActions task={task} describedBy={props.hintId} /> : null}
    </li>
  )
}

export function TodayScreen() {
  const { t, language, zone } = useI18n()
  const { today, tasks, inbox, sources, confirmations, lan } = useApp()
  const { features } = useFeatures()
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
        return (
          <>
            {tasks.status === "error" || inbox.status === "error" ? <PartialNote /> : null}
            <QuickAdd />
            <FocusCard focus={focus} waiting={needs.length} onReview={review} />
            <Timeline
              date={data.date}
              zone={zone}
              marks={dayMarks(data, tasks.data?.tasks ?? [], inbox.data)}
            />
            <section ref={needsRef} className="hy-glass hy-glass--card hy-pad--sm hy-stack gap-2 md:p-5" aria-labelledby="needs-title">
              <h2 className="hy-title flex items-center gap-2" id="needs-title">
                <TriangleAlert aria-hidden="true" className="size-4 text-ink-muted" />
                {t("needsYou")}
                <span className="hy-meta hy-num ml-1">{needs.length}</span>
              </h2>
              {needs.length === 0 ? <p className="hy-secondary text-ink-muted">{t("needsNothing")}</p> : null}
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
                    <li key={need.key} className="hy-list__row">
                      <div className="w-full">
                        <ConfirmationCard item={need.item} />
                      </div>
                    </li>
                  ) : need.kind === "source" ? (
                    <li key={need.key} className="hy-list__row flex-wrap items-center gap-3" data-testid="need-source">
                      <span className="hy-list__icon hy-list__icon--warning" aria-hidden="true">
                        <Eye />
                      </span>
                      <div className="hy-list__body min-w-0">
                        <a href={hrefFor("more", "sources")} className="font-medium underline-offset-4 hover:underline">
                          <SourceLine name={need.name} />
                        </a>
                        <br />
                        <span className="hy-meta">{t("blindSpot")}</span>
                      </div>
                    </li>
                  ) : (
                    <li key={need.key} className="hy-list__row flex-wrap items-center gap-3">
                      <span className="hy-list__icon hy-list__icon--warning" aria-hidden="true">
                        <Lightbulb />
                      </span>
                      <div className="hy-list__body min-w-0">
                        <a href={hrefFor("tasks", need.task.id)} className="font-medium underline-offset-4 hover:underline">
                          <Text value={need.task.title} />
                        </a>
                        <br />
                        <span className="hy-meta">{t("suggested")}</span>
                      </div>
                      <TaskActions task={need.task} describedBy={hintId} />
                    </li>
                  ),
                )}
              </ul>
              {inbox.data && inbox.data.more > 0 ? <p className="hy-meta">{t("moreApprovals", { n: inbox.data.more })}</p> : null}
              {lan ? <Waiting feature="lan" /> : features.commands !== "on" && needs.some((n) => n.kind === "proposal") ? (
                <Waiting feature="commands" handle={tasks.data?.tasks.find((x) => x.state === "proposed")?.handle} id={hintId} />
              ) : null}
            </section>
            {overdue.length > 0 ? (
              <Section id="overdue-title" title={t("overdue")} icon={TriangleAlert} count={overdue.length}>
                {overdue.map((item, i) => (
                  <TaskRow key={`o-${i}`} item={item} task={taskFor(tasks.data, item)} hintId={hintId} />
                ))}
              </Section>
            ) : null}
            {dueToday.length > 0 ? (
              <Section id="due-title" title={t("dueToday")} icon={Clock} count={dueToday.length}>
                {dueToday.map((item, i) => (
                  <TaskRow key={`d-${i}`} item={item} task={taskFor(tasks.data, item)} hintId={hintId} />
                ))}
              </Section>
            ) : null}
            {(overdue.length > 0 || dueToday.length > 0) && !lan && features.commands !== "on" && first && needs.every((n) => n.kind !== "proposal") ? (
              <Waiting feature="commands" handle={first.handle} id={hintId} />
            ) : null}
            {calendar.length > 0 ? (
              <Section id="calendar-title" title={t("calendar")} icon={CalendarDays} count={calendar.length}>
                {calendar.map((item, i) => (
                  <Row key={`c-${i}`}>
                    <span className="hy-num mr-3">{formatTime(item.at ?? "", zone, language)}</span>
                    <Text value={item.text} />
                  </Row>
                ))}
              </Section>
            ) : null}
            {stale.length > 0 ? (
              <Section id="stale-title" title={t("stale")} icon={Eye} count={stale.length}>
                {stale.map((item, i) => (
                  <Row key={`s-${i}`} href={item.task_id ? hrefFor("tasks", item.task_id) : null}>
                    <Text value={item.text} />
                  </Row>
                ))}
              </Section>
            ) : null}
            {blind.length > 0 ? (
              <Section id="blind-title" title={t("cannotSee")} icon={TriangleAlert} count={blind.length} all>
                {blind.map((item, i) => (
                  <Row key={`b-${i}`} href={hrefFor("more", "sources")}>
                    <Text value={item.text} />
                    <span className="hy-meta block">{t("blindSpot")}</span>
                  </Row>
                ))}
              </Section>
            ) : null}
          </>
        )
      }}
    </DataView>
  )
}
