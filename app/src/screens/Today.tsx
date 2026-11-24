import {
  CalendarDays,
  ChevronRight,
  Clock,
  Eye,
  Lightbulb,
  Sun,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react"
import type { Tasks, Today as TodayData, TodayKind } from "@/api/types"
import { useResource } from "@/api/useResource"
import { DataView, EmptyState, PartialNote, Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { formatDay, formatTime } from "@/lib/format"
import { useLayout } from "@/lib/layout"
import { hrefFor } from "@/lib/route"

interface Row {
  key: string
  icon: LucideIcon
  tone: "warning" | "info" | "danger" | undefined
  text: string | null
  meta: string | null
  href: string | null
}

interface Group {
  kind: TodayKind
  heading: Key
  rows: Row[]
}

const headings: Record<TodayKind, Key> = {
  waiting: "needsYou",
  due_today: "dueToday",
  overdue: "overdue",
  calendar: "calendar",
  stale: "stale",
  sources: "sources",
}

const icons: Record<TodayKind, LucideIcon> = {
  waiting: TriangleAlert,
  due_today: Clock,
  overdue: TriangleAlert,
  calendar: CalendarDays,
  stale: Eye,
  sources: TriangleAlert,
}

function useGroups(today: TodayData | null, tasks: Tasks | null): Group[] {
  const { t, language, zone } = useI18n()
  const groups: Group[] = (today?.sections ?? []).map((section) => ({
    kind: section.kind,
    heading: headings[section.kind],
    rows: section.items.map((item, index) => ({
      key: `${section.kind}-${index}`,
      icon: icons[section.kind],
      tone:
        section.kind === "waiting" || section.kind === "sources"
          ? "warning"
          : section.kind === "overdue"
            ? "danger"
            : undefined,
      text: item.text,
      meta:
        section.kind === "calendar" && item.at
          ? formatTime(item.at, zone, language)
          : section.kind === "waiting" && item.action_id
            ? t("approveElsewhere")
            : section.kind === "sources"
              ? t("blindSpot")
              : null,
      href: item.task_id
        ? hrefFor("tasks", item.task_id)
        : section.kind === "sources"
          ? hrefFor("more", "sources")
          : null,
    })),
  }))
  // "Needs you" is approvals waiting plus tasks John suggested; it is always the first group.
  const needs = groups.find((g) => g.kind === "waiting")
  const suggested = (tasks?.tasks ?? []).filter((task) => task.state === "proposed")
  if (needs) {
    needs.rows.push(
      ...suggested.map(
        (task): Row => ({
          key: `suggested-${task.id}`,
          icon: Lightbulb,
          tone: "warning",
          text: task.title,
          meta: t("suggested"),
          href: hrefFor("tasks", task.id),
        }),
      ),
    )
  }
  return groups
}

function RowBody({ row }: { row: Row }) {
  return (
    <>
      <span className="font-medium">
        <Text value={row.text} />
      </span>
      {row.meta ? <span className="hy-meta">{row.meta}</span> : null}
    </>
  )
}

function PhoneGroup({ group, empty }: { group: Group; empty: string | null }) {
  const { t } = useI18n()
  return (
    <section className="hy-stack gap-2" aria-labelledby={`g-${group.kind}`}>
      <h2 className="hy-cells__title" id={`g-${group.kind}`}>
        {t(group.heading)}
      </h2>
      <div className="hy-glass hy-glass--card hy-cells">
        {empty ? <p className="hy-cellrow min-h-14 text-ink-muted">{empty}</p> : null}
        {group.rows.map((row) => {
          const Icon = row.icon
          const inner = (
            <>
              <span className="hy-cellrow__icon">
                <Icon aria-hidden="true" className={tone(row.tone)} />
              </span>
              <span className="hy-cellrow__text">
                <RowBody row={row} />
              </span>
              {row.href ? <ChevronRight aria-hidden="true" /> : null}
            </>
          )
          return row.href ? (
            <a key={row.key} href={row.href} className="hy-cellrow min-h-16">
              {inner}
            </a>
          ) : (
            <div key={row.key} className="hy-cellrow min-h-16">
              {inner}
            </div>
          )
        })}
      </div>
    </section>
  )
}

function tone(value: Row["tone"]): string {
  return value === "warning" ? "text-warning" : value === "danger" ? "text-danger" : ""
}

function DigestGroup({ group, empty }: { group: Group; empty: string | null }) {
  const { t } = useI18n()
  return (
    <section className="hy-digest__group" aria-labelledby={`g-${group.kind}`}>
      <h2 className="hy-label" id={`g-${group.kind}`}>
        {t(group.heading)}
      </h2>
      <ul className="hy-list">
        {empty ? (
          <li className="hy-list__row">
            <p className="hy-list__body text-ink-muted">{empty}</p>
          </li>
        ) : null}
        {group.rows.map((row) => {
          const Icon = row.icon
          return (
            <li key={row.key} className="hy-list__row items-center">
              <span
                className={`hy-list__icon${row.tone ? ` hy-list__icon--${row.tone}` : ""}`}
                aria-hidden="true"
              >
                <Icon />
              </span>
              <div className="hy-list__body">
                {row.href ? (
                  <a href={row.href} className="font-medium underline-offset-4 hover:underline">
                    <Text value={row.text} />
                  </a>
                ) : (
                  <b>
                    <Text value={row.text} />
                  </b>
                )}
                {row.meta ? (
                  <>
                    <br />
                    <span className="hy-meta">{row.meta}</span>
                  </>
                ) : null}
              </div>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

export function TodayScreen() {
  const { t, language, zone } = useI18n()
  const layout = useLayout()
  const today = useResource<TodayData>("/today")
  const tasks = useResource<Tasks>("/tasks")
  const groups = useGroups(today.data, tasks.data)
  return (
    <>
      <DataView
        resource={today}
        skeletonRows={3}
        isEmpty={() => groups.every((g) => g.rows.length === 0)}
        empty={<TodayEmpty />}
      >
        {(data) => {
          const needs = groups.find((g) => g.kind === "waiting")
          const count = needs?.rows.length ?? 0
          const problems = groups.find((g) => g.kind === "sources")?.rows.length ?? 0
          const title =
            count === 0
              ? t("todaySummaryNone")
              : count === 1
                ? t("todaySummaryOne")
                : t("todaySummaryMany", { n: count })
          const visible = groups.filter(
            (g) => g.kind === "waiting" || g.rows.length > 0,
          )
          return (
            <>
              {tasks.status === "error" ? <PartialNote /> : null}
              {layout === "desktop" ? (
                <header className="hy-glass hy-glass--card hy-cell px-4 py-3">
                  <span className="hy-msg__mark" aria-hidden="true">
                    <Sun />
                  </span>
                  <div className="hy-grow">
                    <h1 className="hy-title">{title}</h1>
                    <p className="hy-secondary">{formatDay(data.date, zone, language)}</p>
                  </div>
                  <span className="hy-cell hy-meta gap-1.5">
                    <span className={`hy-dot${problems > 0 ? " bg-warning" : ""}`} />
                    {problems > 0
                      ? t(problems === 1 ? "sourcesProblem" : "sourcesProblems", { n: problems })
                      : t("allSourcesWork")}
                  </span>
                </header>
              ) : (
                <header className="px-1">
                  <h1 className="hy-display-sm">{title}</h1>
                </header>
              )}
              {layout === "phone" ? (
                visible.map((g) => (
                  <PhoneGroup
                    key={g.kind}
                    group={g}
                    empty={g.kind === "waiting" && g.rows.length === 0 ? t("todayEmptyTitle") : null}
                  />
                ))
              ) : (
                <div className="hy-glass hy-glass--card max-w-3xl">
                  {visible.map((g) => (
                    <DigestGroup
                      key={g.kind}
                      group={g}
                      empty={g.kind === "waiting" && g.rows.length === 0 ? t("todayEmptyTitle") : null}
                    />
                  ))}
                </div>
              )}
            </>
          )
        }}
      </DataView>
    </>
  )
}

function TodayEmpty() {
  const { t } = useI18n()
  return (
    <>
      <h1 className="hy-display-sm px-1">{t("today")}</h1>
      <EmptyState icon={Sun} title={t("todayEmptyTitle")} body={t("todayEmptyBody")} />
    </>
  )
}
