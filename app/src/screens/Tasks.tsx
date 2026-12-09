import { ListChecks, MessageCircle, Search } from "lucide-react"
import { useState } from "react"
import type { Task } from "@/api/types"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, EmptyState, FollowThrough, SegmentedControl, Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { dueDistance, formatDue } from "@/lib/format"
import { useLayout } from "@/lib/layout"
import { rowPhases } from "@/lib/phases"
import { hrefFor, navigate } from "@/lib/route"
import { groupTasks, type GroupName } from "@/lib/today"
import { useChat } from "@/state/chat"
import { useFeatures } from "@/state/features"
import { PhoneTasks } from "@/phone/Tasks"
import { kindLabel, stateLabel, TaskDetail } from "./TaskDetail"

const headings: Record<GroupName, Key> = {
  proposed: "groupProposed",
  overdue: "overdue",
  due_today: "dueToday",
  later: "groupLater",
  no_date: "groupNoDate",
}

type Filter = "all" | "due" | "later"

const filters: { id: Filter; label: Key; groups: GroupName[] | null }[] = [
  { id: "all", label: "filterAll", groups: null },
  { id: "due", label: "dueToday", groups: ["overdue", "due_today"] },
  { id: "later", label: "filterUpcoming", groups: ["later"] },
]

const badged = new Set(["waiting_user", "waiting_external", "blocked"])

/** The due day and how far it is ("by Thu 24 Dec · in 3 days"); a late one in the danger colour. */
function Due({ task }: { task: Task }) {
  const { t, zone } = useI18n()
  const distance = dueDistance(task, zone, t)
  return (
    <span className="hy-num">
      {formatDue(task, zone, t)}
      {distance ? <span className={distance.late ? "jc-due-late" : undefined}>{` · ${distance.text}`}</span> : null}
    </span>
  )
}

/** The kind and, for the three tasks-v2 states, a state badge. "Prepared" is the stage beside the
 * dots ("Options ready"), so it is not a badge too. */
function Kind({ task }: { task: Task }) {
  const { t } = useI18n()
  return (
    <span className="jc-facts">
      <span>{kindLabel(t, task.kind)}</span>
      {badged.has(task.state) ? <Badge tone={task.state === "blocked" ? "danger" : "warning"}>{stateLabel(t, task.state)}</Badge> : null}
    </span>
  )
}

const stripes: Partial<Record<GroupName, string>> = { proposed: "suggestion", overdue: "overdue", due_today: "due" }

function TaskRow({ task, group }: { task: Task; group: GroupName }) {
  const { t } = useI18n()
  return (
    <li
      className="hy-list__row john-row jc-stripe jc-task-cols"
      data-stripe={stripes[group]}
      data-testid="task-row"
    >
      <div className="jc-task-main hy-stack min-w-0 gap-1">
        <a href={hrefFor("tasks", task.id)} className="john-row__title">
          <Text value={task.title} />
        </a>
        <Kind task={task} />
        {task.same_source_as?.[0] ? (
          <a href={hrefFor("tasks", task.same_source_as[0])} className="hy-meta relative z-[1] flex min-h-11 w-fit items-center underline lg:min-h-0" data-testid="same-source">
            {t("sameSource")}
          </a>
        ) : null}
      </div>
      <div className="jc-task-meta jc-facts">
        <Due task={task} />
        <FollowThrough on={rowPhases(task)} proposed={task.state === "proposed"} />
      </div>
      <div className="john-row__actions">
        <TaskActions task={task} />
      </div>
    </li>
  )
}

interface Search {
  query: string
  setQuery: (query: string) => void
  filter: Filter
  setFilter: (filter: Filter) => void
}

function Body({ query, setQuery, filter, setFilter }: Search) {
  const { t, zone } = useI18n()
  const { tasks, today, lan } = useApp()
  const { features } = useFeatures()
  const chat = useChat()
  const phone = useLayout() === "phone"

  return (
    <DataView
      resource={tasks}
      isEmpty={(d) => d.tasks.length === 0}
      empty={
        <EmptyState icon={ListChecks} title={t("tasksEmptyTitle")} body={t("tasksEmptyBody")}>
          <button
            type="button"
            className="hy-btn min-h-12 lg:min-h-10"
            onClick={() => {
              chat.requestFocus()
              navigate(hrefFor("chat"))
            }}
          >
            <MessageCircle aria-hidden="true" />
            {t("tasksEmptyAction")}
          </button>
        </EmptyState>
      }
    >
      {(data) => {
        const needle = query.trim().toLowerCase()
        const match = (text: string | null) => needle === "" || (text ?? "").toLowerCase().includes(needle)
        const allowed = filters.find((f) => f.id === filter)?.groups ?? null
        const groups = groupTasks(data.tasks.filter((task) => match(task.title)), today.data, zone).filter((g) => allowed === null || allowed.includes(g.name))
        const actionable = data.tasks.find((task) => task.state !== "proposed") ?? data.tasks[0]
        const waiting = lan ? <Waiting feature="lan" /> : actionable && features.commands !== "on" ? <Waiting feature="commands" handle={actionable.handle} /> : null
        if (phone)
          return (
            <PhoneTasks
              total={data.tasks.length}
              groups={groups}
              query={query}
              onQuery={setQuery}
              filter={filter}
              filters={filters.map((f) => ({ value: f.id, label: t(f.label) }))}
              onFilter={setFilter}
              onClear={() => {
                setQuery("")
                setFilter("all")
              }}
              waiting={waiting}
            />
          )
        return (
          <>
            <div className="hy-stack gap-2.5">
              <div className="flex flex-wrap items-end gap-2">
                <div className="hy-stack min-w-0 flex-1 basis-60 gap-1">
                  <label className="john-subhead" htmlFor="tasks-search">
                    {t("tasksSearch")}
                  </label>
                  <div className="hy-search">
                    <Search aria-hidden="true" />
                    <input
                      id="tasks-search"
                      className="hy-input h-11 w-full md:h-9"
                      type="search"
                      placeholder={t("tasksSearchHint")}
                      autoComplete="off"
                      value={query}
                      onChange={(event) => setQuery(event.target.value)}
                    />
                  </div>
                </div>
                <SegmentedControl label={t("tasksFilter")} value={filter} onChange={setFilter} options={filters.map((f) => ({ value: f.id, label: t(f.label) }))} />
              </div>
              {waiting}
            </div>
            {groups.length === 0 ? (
              <EmptyState icon={Search} title={t("noResultsTitle", { q: query.trim() })} body={t("noResultsBody")}>
                <button type="button" className="hy-btn min-h-12 lg:min-h-10" onClick={() => { setQuery(""); setFilter("all") }}>
                  {t("clearSearch")}
                </button>
              </EmptyState>
            ) : null}
            {groups.map((group) => (
              <section key={group.name} className="hy-glass hy-glass--card john-panel" aria-labelledby={`tg-${group.name}`} data-group={group.name}>
                <div className="jc-panel-head">
                  <h2 className="hy-title john-section-title" id={`tg-${group.name}`}>
                    <span className="min-w-0">{t(headings[group.name])}</span>
                    <span className="john-count">{group.tasks.length}</span>
                  </h2>
                </div>
                <ul className="hy-list">
                  {group.tasks.map((task) => (
                    <TaskRow key={task.id} task={task} group={group.name} />
                  ))}
                </ul>
              </section>
            ))}
          </>
        )
      }}
    </DataView>
  )
}

/**
 * Tasks: the list is the page and a task is its sub-page, on every screen size (VectorLab List +
 * Detail). A picked task opens in the centre column at reading width with a way back to the list,
 * so the detail never squeezes into a side rail; the route stays `#/tasks/<id>`.
 */
export function TasksScreen({ selected }: { selected: string | null }) {
  // Held here, not in Body, so the search and filter survive opening a task and coming back.
  const [query, setQuery] = useState("")
  const [filter, setFilter] = useState<Filter>("all")
  if (selected) return <TaskDetail id={selected} />
  return (
    <div className="hy-stack min-w-0 gap-3">
      <Body query={query} setQuery={setQuery} filter={filter} setFilter={setFilter} />
    </div>
  )
}
