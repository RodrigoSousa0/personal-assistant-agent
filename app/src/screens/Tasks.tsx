import { ChevronRight, ListChecks } from "lucide-react"
import type { Task, TaskState, Tasks } from "@/api/types"
import { useResource } from "@/api/useResource"
import { Badge, DataView, EmptyState, PageTitle, Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { formatDue } from "@/lib/format"
import { useLayout } from "@/lib/layout"
import { hrefFor } from "@/lib/route"
import { TaskDetail, kindLabel } from "./TaskDetail"

type GroupState = TaskState | "other"

const groups: { state: GroupState; heading: Key }[] = [
  { state: "proposed", heading: "groupProposed" },
  { state: "active", heading: "groupActive" },
  { state: "waiting_user", heading: "groupWaitingUser" },
  { state: "waiting_external", heading: "groupWaitingExternal" },
  { state: "blocked", heading: "groupBlocked" },
  { state: "other", heading: "groupOther" },
]

const named = new Set<string>(["proposed", "active", "waiting_user", "waiting_external", "blocked"])

/** A task in a state with no group of its own (for example closed) is shown under "Other", never dropped. */
function inGroup(tasks: Task[], state: GroupState): Task[] {
  return tasks.filter((task) => (state === "other" ? !named.has(task.state) : task.state === state))
}

/** The line under a title: due, handle, kind and "Prepared". The handle is the only identifier shown. */
function Facts({ task }: { task: Task }) {
  const { t, language, zone } = useI18n()
  return (
    <span className="hy-meta flex flex-wrap items-center gap-x-2 gap-y-1">
      <span>{formatDue(task, zone, language, t)}</span>
      <span className="font-mono">{task.handle}</span>
      <span>{kindLabel(t, task.kind)}</span>
      {task.prepared ? <Badge tone="info">{t("prepared")}</Badge> : null}
    </span>
  )
}

function PhoneList({ tasks }: { tasks: Task[] }) {
  const { t } = useI18n()
  return (
    <>
      {groups.map(({ state, heading }) => {
        const rows = inGroup(tasks, state)
        if (rows.length === 0) return null
        return (
          <section key={state} className="hy-stack gap-2" aria-labelledby={`tg-${state}`}>
            <h2 className="hy-cells__title" id={`tg-${state}`}>
              {t(heading)}
            </h2>
            <div className="hy-glass hy-glass--card hy-cells">
              {rows.map((task) => (
                <a key={task.id} href={hrefFor("tasks", task.id)} className="hy-cellrow min-h-16 py-2">
                  <span className="hy-cellrow__text">
                    <span className="font-medium">
                      <Text value={task.title} />
                    </span>
                    <Facts task={task} />
                  </span>
                  <ChevronRight aria-hidden="true" />
                </a>
              ))}
            </div>
          </section>
        )
      })}
    </>
  )
}

function Board({ tasks, selected }: { tasks: Task[]; selected: string | null }) {
  const { t } = useI18n()
  // With a detail pane open there is no room for five lanes side by side: stack them.
  return (
    <div className={selected ? "hy-board grid-flow-row" : "hy-board"}>
      {groups.map(({ state, heading }) => {
        const rows = inGroup(tasks, state)
        if (rows.length === 0) return null
        return (
          <section key={state} className="hy-glass hy-glass--card hy-lane" aria-labelledby={`tg-${state}`}>
            <div className="hy-lane__head">
              <h2 id={`tg-${state}`}>{t(heading)}</h2>
              <span className="hy-meta hy-num">{rows.length}</span>
            </div>
            {rows.map((task) => (
              <a
                key={task.id}
                href={hrefFor("tasks", task.id)}
                aria-current={selected === task.id ? "true" : undefined}
                className="hy-glass hy-glass--2 hy-ticket cursor-pointer aria-[current=true]:outline-2 aria-[current=true]:outline-accent"
              >
                <p className="hy-label">
                  <Text value={task.title} />
                </p>
                <Facts task={task} />
              </a>
            ))}
          </section>
        )
      })}
    </div>
  )
}

export function TasksScreen({ selected }: { selected: string | null }) {
  const { t } = useI18n()
  const layout = useLayout()
  const resource = useResource<Tasks>("/tasks")
  const wide = layout === "desktop"

  // Phone and tablet push the detail as its own screen; desktop keeps the board and a detail pane.
  if (selected && !wide) return <TaskDetail id={selected} onPhone />

  return (
    <>
      <PageTitle>{t("tasksTitle")}</PageTitle>
      <div className={wide && selected ? "grid items-start gap-4 grid-cols-[minmax(0,1fr)_420px]" : undefined}>
        <div className="min-w-0">
          <DataView
            resource={resource}
            isEmpty={(data) => data.tasks.length === 0}
            empty={<EmptyState icon={ListChecks} title={t("tasksEmptyTitle")} body={t("tasksEmptyBody")} />}
          >
            {(data) => (wide ? <Board tasks={data.tasks} selected={selected} /> : <PhoneList tasks={data.tasks} />)}
          </DataView>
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
    </>
  )
}
