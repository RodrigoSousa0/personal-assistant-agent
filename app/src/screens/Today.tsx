import { ChevronRight, Clock, Eye, Lightbulb, ShieldCheck, ShieldQuestion, TriangleAlert, type LucideIcon } from "lucide-react"
import { motion } from "motion/react"
import { useEffect, useState, type ReactNode } from "react"
import type { Task, TodayItem } from "@/api/types"
import { OpenApproval } from "@/components/ApprovalCard"
import { FocusCard } from "@/components/Focus"
import { dayMarks, Timeline } from "@/components/Timeline"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { AnswerBy, DataView, FollowThrough, PartialNote, SectionTitle, Text } from "@/components/ui"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDay, formatDue, formatTime } from "@/lib/format"
import { InspectorSlot, useHasInspector } from "@/lib/inspector"
import { useLayout } from "@/lib/layout"
import { rowPhases } from "@/lib/phases"
import { hrefFor } from "@/lib/route"
import { failingSources, focusKey, needFocus, needsYou, nextExpiry, pickFocus, taskFor, type NeedItem } from "@/lib/today"
import { useNow } from "@/lib/useNow"
import { useFeatures } from "@/state/features"
import { SetupBanner } from "./Setup"

const SHOWN = 4

/** A glass panel with a heading and its rows: the one section pattern of Today and Tasks. */
function Panel(props: { id: string; title: string; icon: LucideIcon; count?: number; children: ReactNode }) {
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

function Row(props: { children: ReactNode; href?: string | null }) {
  return (
    <li className="hy-list__row john-row items-center">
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

/**
 * One line of "Needs you": what it is and when it must be answered. The whole row opens that same
 * decision in the focus card (on a phone an approval opens in its sheet); the row never carries a
 * second set of Yes/No buttons. A source to fix is a link to Sources.
 */
function NeedRow({ need, onOpen, as: Tag = "li" }: { need: NeedItem; onOpen: () => void; as?: "li" | "div" }) {
  const { t } = useI18n()
  if (need.kind === "source") {
    return (
      <Tag className="hy-list__row john-row jc-stripe items-center gap-3" data-stripe="source" data-testid="need-source">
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
      </Tag>
    )
  }
  const Icon = need.kind === "approval" ? ShieldCheck : need.kind === "held" ? ShieldQuestion : Lightbulb
  const title = need.kind === "approval" ? need.approval.preview : need.kind === "held" ? need.item.preview.map((p) => p.text).join("") : need.task.title
  return (
    <Tag
      className="hy-list__row john-row jc-stripe items-center gap-3"
      data-stripe={need.kind === "proposal" ? "suggestion" : "approval"}
      data-testid={`need-${need.kind}`}
    >
      <span className={`hy-list__icon${need.kind === "proposal" ? "" : " hy-list__icon--warning"}`} aria-hidden="true">
        <Icon />
      </span>
      <div className="hy-list__body min-w-0">
        <button type="button" className="john-row__title" onClick={onOpen}>
          <Text value={title} />
        </button>
        <p>
          {need.kind === "approval" ? (
            <AnswerBy at={need.approval.expires_at} />
          ) : need.kind === "held" ? (
            <AnswerBy at={need.item.expires_at} />
          ) : (
            <span className="hy-meta">{t("suggested")}</span>
          )}
        </p>
      </div>
      {opens}
    </Tag>
  )
}

const PEEK = 10

/**
 * KokonutUI's notification stack, for a phone's "Needs you": the first need in front, two more
 * peeking behind it. A tap on the stack, or "Show all", fans them out into a list; the cards behind
 * are inert while stacked, so a screen reader and the keyboard meet one card and the button.
 */
function NeedStack(props: { needs: NeedItem[]; count: number; onOpen: (need: NeedItem) => void; children?: ReactNode }) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const stacked = !open && props.needs.length > 1
  const behind = Math.min(props.needs.length - 1, 2)
  return (
    <section className="jc-cells" aria-labelledby="needs-title">
      <div className="jc-cells__head">
        <h2 className="jc-cells__title" id="needs-title">
          {t("needsYou")}
          {props.count ? <span className="john-count">{props.count}</span> : null}
        </h2>
        {props.needs.length > 1 ? (
          <button type="button" className="jc-cells__action" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? t("showLess") : t("showAll")}
          </button>
        ) : null}
      </div>
      <ul
        className="jc-stack"
        data-stacked={stacked ? "true" : undefined}
        style={stacked ? { paddingBottom: behind * PEEK } : undefined}
        // A tap on the peeking edge (the cards there are inert, so it lands here) fans the stack out.
        onClick={(event) => {
          if (stacked && event.target === event.currentTarget) setOpen(true)
        }}
      >
        {props.needs.map((need, depth) => {
          const hidden = stacked && depth > 0
          return (
            <motion.li
              key={need.key}
              layout
              className="jc-stack__card"
              style={{ zIndex: props.needs.length - depth }}
              initial={false}
              animate={{ y: stacked ? depth * PEEK : 0, scale: stacked ? 1 - depth * 0.05 : 1, opacity: stacked && depth > 2 ? 0 : 1 }}
              transition={{ type: "spring", stiffness: 420, damping: 38 }}
              aria-hidden={hidden || undefined}
              inert={hidden || undefined}
            >
              <NeedRow need={need} onOpen={() => props.onOpen(need)} as="div" />
            </motion.li>
          )
        })}
      </ul>
      {props.children}
    </section>
  )
}

const markKeys = { calendar: "markCalendar", task: "markTask", approval: "markApproval" } as const

/** The next three timed things of the day, each under its hanging time. The rest of the day is in
 * Tasks and the calendar; Today is a glance, so it ends. */
function ComingUp({ marks, now, date }: { marks: ReturnType<typeof dayMarks>; now: number; date: string }) {
  const { t, language, zone } = useI18n()
  // What is past drops off only when the day shown is today in the owner's zone (en-CA reads YYYY-MM-DD).
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: zone }).format(now) === date.slice(0, 10)
  const next = marks.filter((m) => !today || m.at.getTime() >= now).slice(0, 3)
  // KokonutUI's schedule tray: a quiet frame whose strip names the day, the agenda on a card inside.
  return (
    <section className="jc-tray" aria-labelledby="coming-title">
      <div className="jc-tray__strip">
        <h2 id="coming-title">{t("comingUp")}</h2>
        <span className="hy-num">{formatDay(date, zone, language)}</span>
      </div>
      <div className="jc-tray__card">
        {next.length === 0 ? (
          <p className="hy-secondary px-4 py-4 text-ink-muted">{t("nothingLater")}</p>
        ) : (
          <ul className="hy-list" data-testid="coming-up">
            {next.map((mark, i) => (
              <li key={mark.key} className="jc-agenda" data-kind={mark.kind}>
                <span className="jc-agenda__time hy-num">{formatTime(mark.at.toISOString(), zone, language)}</span>
                <span className="min-w-0 flex-1">
                  <span className="jc-agenda__what">
                    <Text value={mark.label} />
                  </span>
                  <span className="hy-meta">{t(markKeys[mark.kind])}</span>
                </span>
                {i === 0 && today ? <span className="jc-chip">{t("nextUp")}</span> : null}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  )
}

/** Counts that open Tasks: what is late, due and quiet, without listing them here. */
function Watching(props: { overdue: number; due: number; stale: number }) {
  const { t } = useI18n()
  const rows = [
    { key: "overdue", n: props.overdue, label: t("overdue"), icon: TriangleAlert, tone: "danger" },
    { key: "due", n: props.due, label: t("dueToday"), icon: Clock, tone: "warning" },
    { key: "stale", n: props.stale, label: t("goneQuiet"), icon: Eye, tone: undefined },
  ].filter((row) => row.n > 0)
  if (rows.length === 0) return null
  // KokonutUI's metric cards: the number is what a glance reads, the label says what it counts.
  return (
    <section className="jc-cells" aria-labelledby="watching-title">
      <h2 className="jc-cells__title" id="watching-title">
        {t("watching")}
      </h2>
      <div className="jc-metrics">
        {rows.map(({ key, n, label, icon: Icon, tone }) => (
          <a key={key} href={hrefFor("tasks")} className="jc-metric" data-tone={tone} data-testid={`watch-${key}`}>
            <span className="jc-metric__top">
              <Icon aria-hidden="true" />
              {opens}
            </span>
            <span className="jc-metric__n hy-num">{n}</span>
            <span className="jc-metric__label">{label}</span>
          </a>
        ))}
      </div>
    </section>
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
            <p className="hy-meta hy-num">{formatDue(task, zone, language, t)}</p>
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
 * Today. On a phone it is one column. On a desktop the same panels are sorted by who acts (Hyaline
 * Assistant rule 2): what needs the owner on the left ("Needs you" with its decision first, overdue
 * and due today), and the day John watches on the right (the timeline and what went quiet). Two
 * columns from 1280px; one below.
 *
 * One place, one way to decide: the focus card holds the one open decision with its Yes/No, and it
 * heads "Needs you" when it is one of the needs, so the headline's count is the panel's count. Every
 * other need is a one-line row that opens its decision in that same card.
 */
export function TodayScreen() {
  const { t, zone } = useI18n()
  const { today, tasks, inbox, sources, confirmations, lan } = useApp()
  const { features } = useFeatures()
  const layout = useLayout()
  const inspector = useHasInspector()
  const [picked, setPicked] = useState<string | null>(null)
  const [sheet, setSheet] = useState<string | null>(null)

  const now = useNow(15_000, nextExpiry(inbox.data)).getTime()
  const needs = needsYou(inbox.data, tasks.data, confirmations.data, failingSources(sources.data, today.data), now)
  const chosen = needs.find((n) => n.key === picked)
  const auto = pickFocus(inbox.data, tasks.data, today.data, now)
  // A held change outranks a late task: it is a decision with a deadline, like an approval.
  const held = auto === null || auto.kind === "overdue" || auto.kind === "due_today" ? needs.find((n) => n.kind === "held") : undefined
  const focus = (chosen ? needFocus(chosen) : null) ?? (held ? needFocus(held) : null) ?? auto
  const key = focusKey(focus)
  const headed = key !== null && needs.some((n) => n.key === key)
  const rows = needs.filter((n) => n.key !== key)
  const phone = layout === "phone"

  // A row put its decision in the focus card: move the reader there too.
  useEffect(() => {
    if (picked !== null) document.querySelector<HTMLElement>('[data-testid="focus-card"]')?.focus()
  }, [picked])

  const openNeed = (need: NeedItem) => {
    if (need.kind === "approval" && phone && features.approvals === "on" && !lan) setSheet(need.approval.id)
    else setPicked(need.key)
  }

  return (
    <>
      <SetupBanner />
      {sheet !== null ? <OpenApproval actionId={sheet} onClose={() => setSheet(null)} /> : null}
      <DataView resource={today} skeletonRows={3}>
        {(data) => {
          const section = (kind: string) => data.sections.find((s) => s.kind === kind)?.items ?? []
          const cut = (kind: string) => data.sections.find((s) => s.kind === kind)?.more ?? 0
          const overdue = section("overdue")
          const dueToday = section("due_today")
          const stale = section("stale")
          const hintId = "today-commands-line"
          const first = tasks.data?.tasks.find((x) => x.state !== "proposed")

          const partial = tasks.status === "error" || inbox.status === "error" ? <PartialNote /> : null
          const focusCard = headed ? null : <FocusCard focus={focus} waiting={needs.length} onAnswer={setSheet} />
          // One list of the day: the timeline lists calendar starts, dues and expiries in words.
          const glance = <Timeline date={data.date} zone={zone} marks={dayMarks(data, tasks.data?.tasks ?? [], inbox.data, now)} />
          const needsPanel = (
            <Panel id="needs-title" title={t("needsYou")} icon={TriangleAlert} count={needs.length > 0 ? needs.length : undefined}>
              {headed ? <FocusCard focus={focus} waiting={needs.length} inline onAnswer={setSheet} /> : null}
              {needs.length === 0 ? <p className="hy-secondary px-4 pb-4 text-ink-muted">{t("needsNothing")}</p> : null}
              {rows.length > 0 ? (
                <ul className="hy-list">
                  {rows.map((need) => (
                    <NeedRow key={need.key} need={need} onOpen={() => openNeed(need)} />
                  ))}
                </ul>
              ) : null}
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
          const day = (
            <>
              {glance}
              {stalePanel}
            </>
          )

          if (layout === "desktop") {
            return (
              <>
                {partial}
                <div className="hy-stack min-w-0 gap-3">
                  {focusCard}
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
          // A phone (Hyaline AssistantToday): the one thing first and largest, then three short
          // groups that end. Lists live in Tasks; asking John is the tab bar's centre action.
          return (
            <>
              {partial}
              <FocusCard focus={focus} waiting={needs.length} onAnswer={setSheet} />
              {rows.length > 0 || lan ? (
                <NeedStack needs={rows} count={needs.length} onOpen={openNeed}>
                  {lan ? <Waiting feature="lan" /> : null}
                </NeedStack>
              ) : null}
              <ComingUp marks={dayMarks(data, tasks.data?.tasks ?? [], inbox.data, now)} now={now} date={data.date} />
              <Watching overdue={overdue.length} due={dueToday.length} stale={stale.length} />
              <p className="jc-closing">{needs.length === 0 ? t("todayEmptyTitle") : t("nothingElse")}</p>
            </>
          )
        }}
      </DataView>
    </>
  )
}
