import { ListChecks, Search, ShieldCheck } from "lucide-react"
import { useState } from "react"
import type { Task } from "@/api/types"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, EmptyState, Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDue } from "@/lib/format"
import { useLayout } from "@/lib/layout"
import { hrefFor } from "@/lib/route"
import { groupTasks, type GroupName } from "@/lib/today"
import { useFeatures } from "@/state/features"
import { kindLabel, stateLabel, TaskDetail } from "./TaskDetail"

const headings: Record<GroupName, Key> = {
  approval: "groupApproval",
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
  { id: "later", label: "groupLater", groups: ["later"] },
]

const badged = new Set(["waiting_user", "waiting_external", "blocked"])

/** The line under a title: due, handle, kind, a state badge for the three tasks-v2 states, and
 * "Prepared". The handle is the only identifier shown. */
function Facts({ task }: { task: Task }) {
  const { t, language, zone } = useI18n()
  return (
    <span className="hy-meta flex flex-wrap items-center gap-x-2 gap-y-1">
      <span>{formatDue(task, zone, language, t)}</span>
      <span className="font-mono">{task.handle}</span>
      <span>{kindLabel(t, task.kind)}</span>
      {badged.has(task.state) ? <Badge tone={task.state === "blocked" ? "danger" : "warning"}>{stateLabel(t, task.state)}</Badge> : null}
      {task.prepared ? <Badge tone="info">{t("prepared")}</Badge> : null}
    </span>
  )
}

function TaskRow({ task, selected, hintId }: { task: Task; selected: boolean; hintId: string }) {
  return (
    <li
      className="hy-glass hy-glass--2 hy-stack gap-2 rounded-lg p-3 aria-[current=true]:outline-2 aria-[current=true]:outline-accent"
      aria-current={selected ? "true" : undefined}
      data-testid="task-row"
    >
      <a href={hrefFor("tasks", task.id)} className="hy-label text-base leading-snug break-words underline-offset-4 hover:underline">
        <Text value={task.title} />
      </a>
      <Facts task={task} />
      <TaskActions task={task} describedBy={hintId} />
    </li>
  )
}

function Body(props: { selected: string | null }) {
  const { t } = useI18n()
  const { tasks, today, inbox, lan } = useApp()
  const { features } = useFeatures()
  const [query, setQuery] = useState("")
  const [filter, setFilter] = useState<Filter>("all")
  const hintId = "tasks-commands-line"

  return (
    <DataView
      resource={tasks}
      isEmpty={(d) => d.tasks.length === 0 && (inbox.data?.items.length ?? 0) === 0}
      empty={<EmptyState icon={ListChecks} title={t("tasksEmptyTitle")} body={t("tasksEmptyBody")} />}
    >
      {(data) => {
        const needle = query.trim().toLowerCase()
        const match = (text: string | null) => needle === "" || (text ?? "").toLowerCase().includes(needle)
        const allowed = filters.find((f) => f.id === filter)?.groups ?? null
        const groups = groupTasks(
          data.tasks.filter((task) => match(task.title)),
          today.data,
          inbox.data === null ? null : { ...inbox.data, items: inbox.data.items.filter((i) => match(i.preview)) },
        ).filter((g) => allowed === null || allowed.includes(g.name))
        const actionable = data.tasks.find((task) => task.state !== "proposed") ?? data.tasks[0]
        return (
          <>
            <div className="hy-glass hy-glass--card hy-pad--sm hy-stack gap-3 md:p-5">
              <div className="hy-search">
                <Search aria-hidden="true" />
                <input
                  className="hy-input h-12 w-full md:h-10"
                  type="search"
                  aria-label={t("tasksSearch")}
                  placeholder={t("tasksSearch")}
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </div>
              <div className="hy-row gap-2" role="group" aria-label={t("tasksFilter")}>
                {filters.map((f) => (
                  <button key={f.id} type="button" className="hy-chip min-h-12 md:min-h-9" aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>
                    {t(f.label)}
                  </button>
                ))}
              </div>
            </div>
            {lan ? <Waiting feature="lan" /> : actionable && features.commands !== "on" ? <Waiting feature="commands" handle={actionable.handle} id={hintId} /> : null}
            {groups.length === 0 ? (
              <EmptyState icon={Search} title={t("noResultsTitle", { q: query.trim() })} body={t("noResultsBody")}>
                <button type="button" className="hy-btn min-h-12 md:min-h-0" onClick={() => { setQuery(""); setFilter("all") }}>
                  {t("clearSearch")}
                </button>
              </EmptyState>
            ) : null}
            {groups.map((group) => (
              <section key={group.name} className="hy-stack gap-2" aria-labelledby={`tg-${group.name}`} data-group={group.name}>
                <h2 className="hy-cells__title flex items-center gap-2" id={`tg-${group.name}`}>
                  {t(headings[group.name])}
                  <span className="hy-meta hy-num">{group.tasks.length + group.approvals.length}</span>
                </h2>
                <ul className="hy-stack gap-2">
                  {group.approvals.map((approval) => (
                    <li key={approval.id} className="hy-glass hy-glass--2 hy-cell gap-3 rounded-lg p-3" data-testid="approval-row">
                      <span className="hy-list__icon hy-list__icon--warning" aria-hidden="true">
                        <ShieldCheck />
                      </span>
                      <span className="hy-grow min-w-0 break-words">
                        <Text value={approval.preview} />
                      </span>
                      <a href={hrefFor("today")} className="hy-btn hy-btn--sm min-h-12 md:min-h-0">
                        {t("review")}
                      </a>
                    </li>
                  ))}
                  {group.tasks.map((task) => (
                    <TaskRow key={task.id} task={task} selected={props.selected === task.id} hintId={hintId} />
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

/** Studio's grouped list, with the detail in a panel beside it on a desktop and pushed on a phone. */
export function TasksScreen({ selected }: { selected: string | null }) {
  const { t } = useI18n()
  const layout = useLayout()
  const wide = layout === "desktop"

  if (selected && !wide) return <TaskDetail id={selected} onPhone />

  return (
    <div className={wide && selected ? "grid items-start gap-4 grid-cols-[minmax(0,1fr)_420px]" : undefined}>
      <div className="hy-stack min-w-0 gap-4">
        <Body selected={selected} />
      </div>
      {wide && selected ? (
        <aside
          aria-label={t("task")}
          className="hy-glass hy-glass--card hy-pad sticky top-6 max-h-[calc(100dvh-3rem)] overflow-y-auto"
        >
          <TaskDetail id={selected} onPhone={false} />
        </aside>
      ) : null}
    </div>
  )
}
