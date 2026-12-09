import { CalendarClock, CircleCheck, Clock, Eye, Lightbulb, ShieldCheck, ShieldQuestion, TriangleAlert } from "lucide-react"
import { useState, type ReactNode } from "react"
import { ConfirmationCard } from "@/components/ConfirmationCard"
import type { dayMarks } from "@/components/Timeline"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { AnswerBy, Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { dayWindow } from "@/lib/dayTime"
import { formatDay, formatDue, formatTime } from "@/lib/format"
import { phaseKeys, rowPhases } from "@/lib/phases"
import { hrefFor } from "@/lib/route"
import type { Focus, NeedItem } from "@/lib/today"
import { useCountdown } from "@/lib/useNow"
import { useFeatures } from "@/state/features"
import { btn, card, List, muted, Page, Progress, Row, Section, SectionAction, Stack, Stat, strong, Tag, Tile, toneText, type Tone } from "./ui"

type Told = Exclude<Focus["kind"], "held">

const eyebrows: Record<Told, Key> = { approval: "focusApproval", proposal: "focusProposal", overdue: "overdue", due_today: "dueToday" }
const eyebrowTone: Record<Told, Tone> = { approval: "warning", proposal: "neutral", overdue: "danger", due_today: "neutral" }

/** The one thing first: what it is, by when, how far along, and the one way to act on it. */
function FocusCard({ focus, waiting, onAnswer }: { focus: Focus | null; waiting: number; onAnswer: (id: string) => void }) {
  const { t, zone } = useI18n()
  const { lan } = useApp()
  const { features } = useFeatures()
  const left = useCountdown(focus?.kind === "approval" ? focus.approval.expires_at : "")

  if (focus === null) {
    const something = waiting > 0
    return (
      <section className={`${card} flex items-center gap-3 p-4`} aria-labelledby="focus-title" data-testid="focus-card">
        <Tile icon={something ? TriangleAlert : CircleCheck} tone={something ? "warning" : "positive"} />
        <div className="min-w-0">
          <h2 id="focus-title" className={`text-[16px] font-medium ${strong}`}>
            {something ? t("focusWaitingTitle") : t("todayEmptyTitle")}
          </h2>
          {something ? null : <p className={`text-[14px] ${muted}`}>{t("todayEmptyBody")}</p>}
        </div>
      </section>
    )
  }
  if (focus.kind === "held")
    return (
      <section className={`${card} p-4`} aria-label={t("decisionTitle")} tabIndex={-1} data-testid="focus-card" data-focus="held">
        <ConfirmationCard key={focus.item.id} item={focus.item} />
      </section>
    )

  const task = focus.kind === "approval" ? null : focus.task
  const title = focus.kind === "approval" ? focus.approval.preview : focus.kind === "proposal" ? focus.task.title : (task?.title ?? focus.item.text)
  const Icon = focus.kind === "approval" ? ShieldCheck : focus.kind === "proposal" ? Lightbulb : focus.kind === "overdue" ? TriangleAlert : CalendarClock
  const decides = focus.kind === "approval" && !lan && features.approvals === "on"
  const on = task ? rowPhases(task) : null
  return (
    <section className={`${card} flex flex-col gap-4 p-4 outline-none`} aria-labelledby="focus-title" tabIndex={-1} data-testid="focus-card" data-focus={focus.kind}>
      <div className="flex items-start gap-3">
        <Tile icon={Icon} tone={eyebrowTone[focus.kind]} />
        <div className="min-w-0 flex-1">
          <p className={`text-[14px] font-medium ${toneText[eyebrowTone[focus.kind]]}`}>{t(eyebrows[focus.kind])}</p>
          <h2 id="focus-title" className={`mt-0.5 text-[17px] font-semibold leading-snug tracking-tight ${strong}`}>
            <Text value={title} />
          </h2>
          <p className={`mt-1 text-[14px] ${muted}`}>{focus.kind === "approval" ? <AnswerBy at={focus.approval.expires_at} /> : task ? formatDue(task, zone, t) : null}</p>
        </div>
      </div>
      {on ? <Progress on={on} label={t("rowPhaseLabel", { names: phaseKeys.filter((_, i) => on[i]).map((k) => t(k)).join(", ") || t("phaseNone") })} caption={t(phaseKeys[on.lastIndexOf(true)] ?? "phaseNone")} /> : null}
      {focus.kind === "approval" ? (
        lan ? (
          <Waiting feature="lanApproval" />
        ) : decides ? (
          <button
            type="button"
            className={`${left.expired ? btn.secondary : btn.primary} w-full`}
            aria-label={t("answerFor", { what: focus.approval.preview ?? t("hidden") })}
            onClick={() => onAnswer(focus.approval.id)}
          >
            {t("answer")}
          </button>
        ) : (
          <Waiting feature="approvals" />
        )
      ) : task ? (
        <div className="flex flex-wrap gap-2 [&>*]:flex-1">
          <TaskActions task={task} variant="focus" />
          <a href={hrefFor("tasks", task.id)} className={btn.secondary}>
            {t("openTask")}
          </a>
        </div>
      ) : null}
    </section>
  )
}

function NeedBody({ need, onOpen }: { need: NeedItem; onOpen: () => void }) {
  const { t } = useI18n()
  if (need.kind === "source")
    return (
      <Row
        as="div"
        icon={Eye}
        tone="danger"
        title={need.name ? t("sourceNeedsFixing", { name: need.name }) : t("aSourceNeedsFixing")}
        subtitle={t("blindSpot")}
        href={hrefFor("more", "sources")}
        testId="need-source"
      />
    )
  const Icon = need.kind === "approval" ? ShieldCheck : need.kind === "held" ? ShieldQuestion : Lightbulb
  const title = need.kind === "approval" ? need.approval.preview : need.kind === "held" ? need.item.preview.map((p) => p.text).join("") : need.task.title
  return (
    <Row
      as="div"
      icon={Icon}
      tone={need.kind === "proposal" ? "neutral" : "warning"}
      title={<Text value={title} />}
      subtitle={need.kind === "approval" ? <AnswerBy at={need.approval.expires_at} /> : need.kind === "held" ? <AnswerBy at={need.item.expires_at} /> : t("suggested")}
      onClick={onOpen}
      testId={`need-${need.kind}`}
    />
  )
}

const markKeys = { calendar: "markCalendar", task: "markTask", approval: "markApproval" } as const

export function PhoneToday(props: {
  focus: Focus | null
  needs: NeedItem[]
  rows: NeedItem[]
  date: string
  now: number
  marks: ReturnType<typeof dayMarks>
  overdue: number
  due: number
  stale: number
  top?: ReactNode
  onAnswer: (id: string) => void
  onOpen: (need: NeedItem) => void
}) {
  const { t, zone } = useI18n()
  const { lan, needs: count } = useApp()
  const [open, setOpen] = useState(false)
  const n = count ?? props.needs.length
  const folded = !open && props.rows.length > 1
  const headline = n === 0 ? t("caughtUp") : n === 1 ? t("todaySummaryOne") : t("todaySummaryMany", { n })
  // What is past drops off only when the day shown is today in the owner's zone.
  const isToday = new Intl.DateTimeFormat("en-CA", { timeZone: zone }).format(props.now) === props.date.slice(0, 10)
  // Only the day shown: dues and expiries on other days are not "coming up" today.
  const win = dayWindow(props.date.slice(0, 10), zone)
  const next = props.marks.filter((m) => m.at >= win.start && m.at < win.end && (!isToday || m.at.getTime() >= props.now)).slice(0, 3)
  const watch = [
    { key: "overdue", n: props.overdue, label: t("overdue"), icon: TriangleAlert, tone: "danger" as Tone },
    { key: "due", n: props.due, label: t("dueToday"), icon: Clock, tone: "warning" as Tone },
    { key: "stale", n: props.stale, label: t("goneQuiet"), icon: Eye, tone: "neutral" as Tone },
  ].filter((w) => w.n > 0)

  return (
    <Page title={headline} subtitle={formatDay(props.date, zone)}>
      {props.top}
      <FocusCard focus={props.focus} waiting={props.needs.length} onAnswer={props.onAnswer} />

      {props.rows.length > 0 || lan ? (
        <Section
          title={t("needsYou")}
          count={props.needs.length}
          action={props.rows.length > 1 ? <SectionAction expanded={open} onClick={() => setOpen(!open)}>{open ? t("showLess") : t("showAll")}</SectionAction> : null}
        >
          <Stack open={open} onOpen={() => setOpen(true)} items={props.rows.map((need) => ({ key: need.key, node: <NeedBody need={need} onOpen={() => props.onOpen(need)} /> }))} />
          {lan ? <Waiting feature="lan" /> : null}
        </Section>
      ) : null}

      <Section title={t("comingUp")}>
        {next.length === 0 ? (
          <p className={`${card} px-4 py-3.5 text-[14px] ${muted}`}>{t("nothingLater")}</p>
        ) : (
          <List testId="coming-up">
            {next.map((mark, i) => (
              <Row
                key={mark.key}
                lead={<span className={`w-11 shrink-0 self-start text-[14px] leading-[22px] font-semibold tabular-nums ${mark.kind === "approval" ? toneText.warning : strong}`}>{formatTime(mark.at.toISOString(), zone)}</span>}
                title={<Text value={mark.label} />}
                subtitle={t(markKeys[mark.kind])}
                trailing={i === 0 && isToday ? <Tag>{t("nextUp")}</Tag> : null}
              />
            ))}
          </List>
        )}
      </Section>

      {watch.length > 0 ? (
        <Section title={t("watching")}>
          <div className="grid grid-cols-2 gap-2">
            {watch.map((w) => (
              <Stat key={w.key} href={hrefFor("tasks")} icon={w.icon} tone={w.tone} value={w.n} label={w.label} testId={`watch-${w.key}`} />
            ))}
          </div>
        </Section>
      ) : null}

      {/* "Nothing else" is true only when the list shows everything: not while it is folded to one. */}
      {props.needs.length > 0 && folded ? null : (
        <p className={`pb-2 text-center text-[14px] ${muted}`}>{props.needs.length === 0 ? t("todayEmptyTitle") : t("nothingElse")}</p>
      )}
    </Page>
  )
}
