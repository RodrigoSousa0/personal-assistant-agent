import { CircleDot, Flag, Plane, Receipt, Search, Users, type LucideIcon } from "lucide-react"
import type { ReactNode } from "react"
import type { Task, TaskKind } from "@/api/types"
import { Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { formatDue } from "@/lib/format"
import { kindLabel, stateLabel } from "@/lib/labels"
import { hrefFor } from "@/lib/route"
import type { GroupName } from "@/lib/today"
import { btn, Empty, List, Page, Row, SearchField, Section, Segmented, toneText, type Tone } from "./ui"

export const kindIcons: Record<TaskKind, LucideIcon> = { travel: Plane, bill: Receipt, deadline: Flag, meeting: Users, other: CircleDot }

const headings: Record<GroupName, Key> = { proposed: "groupProposed", overdue: "overdue", due_today: "dueToday", later: "groupLater", no_date: "groupNoDate" }
const groupTone: Partial<Record<GroupName, Tone>> = { overdue: "danger", due_today: "warning" }

/** What blocks a task beats "Prepared": one coloured word leads the row's second line. */
export function taskStatus(task: Task, t: ReturnType<typeof useI18n>["t"]): { tone: Tone; text: string } | null {
  if (task.state === "blocked") return { tone: "danger", text: stateLabel(t, task.state) }
  if (task.state === "waiting_user" || task.state === "waiting_external") return { tone: "warning", text: stateLabel(t, task.state) }
  if (task.prepared) return { tone: "info", text: t("prepared") }
  return null
}

function TaskRow({ task, group }: { task: Task; group: GroupName }) {
  const { t, language, zone } = useI18n()
  const status = taskStatus(task, t)
  return (
    <Row
      testId="task-row"
      href={hrefFor("tasks", task.id)}
      icon={kindIcons[task.kind] ?? CircleDot}
      tone={groupTone[group] ?? "neutral"}
      title={<Text value={task.title} />}
      subtitle={
        <>
          {status ? <span className={`font-medium ${toneText[status.tone]}`}>{status.text} · </span> : null}
          {formatDue(task, zone, language, t)} · {kindLabel(t, task.kind)}
        </>
      }
    />
  )
}

export function PhoneTasks<F extends string>(props: {
  total: number
  groups: { name: GroupName; tasks: Task[] }[]
  query: string
  onQuery: (q: string) => void
  filter: F
  filters: { value: F; label: string }[]
  onFilter: (f: F) => void
  onClear: () => void
  waiting: ReactNode
}) {
  const { t } = useI18n()
  return (
    <Page title={t("tasksTitle")} subtitle={t("tasksOpen", { n: props.total })}>
      <div className="flex flex-col gap-3">
        <SearchField id="tasks-search" label={t("tasksSearch")} placeholder={t("tasksSearchHint")} value={props.query} onChange={props.onQuery} />
        <Segmented label={t("tasksFilter")} value={props.filter} options={props.filters} onChange={props.onFilter} />
      </div>
      {props.groups.length === 0 ? (
        <Empty icon={Search} title={t("noResultsTitle", { q: props.query.trim() })} body={t("noResultsBody")}>
          <button type="button" className={btn.secondary} onClick={props.onClear}>
            {t("clearSearch")}
          </button>
        </Empty>
      ) : null}
      {props.groups.map((group) => (
        <div key={group.name} data-group={group.name}>
          <Section title={t(headings[group.name])} count={group.tasks.length}>
            <List>
              {group.tasks.map((task) => (
                <TaskRow key={task.id} task={task} group={group.name} />
              ))}
            </List>
          </Section>
        </div>
      ))}
      {props.waiting}
    </Page>
  )
}
