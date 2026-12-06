import { ListChecks, MessageCircle, MousePointerClick, Search, ShieldCheck } from "lucide-react"
import { useState } from "react"
import type { Task } from "@/api/types"
import { TaskActions } from "@/components/TaskActions"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, EmptyState, FollowThrough, SegmentedControl, Sheet, Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDue } from "@/lib/format"
import { InspectorSlot, useHasInspector } from "@/lib/inspector"
import { useLayout } from "@/lib/layout"
import { rowPhases } from "@/lib/phases"
import { hrefFor, navigate } from "@/lib/route"
import { groupTasks, type GroupName } from "@/lib/today"
import { useChat } from "@/state/chat"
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

/** The line under a title: due, kind, a state badge for the three tasks-v2 states, and "Prepared".
 * The hash handle is shown only where a command needs it (the commands line). */
function Facts({ task }: { task: Task }) {
  const { t, language, zone } = useI18n()
  return (
    <span className="jc-facts">
      <FollowThrough on={rowPhases(task)} />
      <span className="jc-mono">{formatDue(task, zone, language, t)}</span>
      <span>{kindLabel(t, task.kind)}</span>
      {badged.has(task.state) ? <Badge tone={task.state === "blocked" ? "danger" : "warning"}>{stateLabel(t, task.state)}</Badge> : null}
      {task.prepared ? <Badge tone="info">{t("prepared")}</Badge> : null}
    </span>
  )
}

const stripes: Partial<Record<GroupName, string>> = { proposed: "suggestion", overdue: "overdue", due_today: "due" }

function TaskRow({ task, selected, hintId, group }: { task: Task; selected: boolean; hintId: string; group: GroupName }) {
  const { t } = useI18n()
  return (
    <li
      className="hy-list__row john-row jc-stripe flex-wrap items-center gap-x-4 gap-y-2"
      aria-current={selected ? "true" : undefined}
      data-stripe={stripes[group]}
      data-testid="task-row"
    >
      <div className="hy-stack min-w-0 flex-1 basis-56 gap-1.5">
        <a href={hrefFor("tasks", task.id)} className="john-row__title">
          <Text value={task.title} />
        </a>
        <Facts task={task} />
        {task.same_source_as?.[0] ? (
          <a href={hrefFor("tasks", task.same_source_as[0])} className="hy-meta underline" data-testid="same-source">
            {t("sameSource")}
          </a>
        ) : null}
      </div>
      <div className="john-row__actions">
        <TaskActions task={task} describedBy={hintId} />
      </div>
    </li>
  )
}

function Body(props: { selected: string | null }) {
  const { t } = useI18n()
  const { tasks, today, inbox, lan } = useApp()
  const { features } = useFeatures()
  const chat = useChat()
  const [query, setQuery] = useState("")
  const [filter, setFilter] = useState<Filter>("all")
  const hintId = "tasks-commands-line"

  return (
    <DataView
      resource={tasks}
      isEmpty={(d) => d.tasks.length === 0 && (inbox.data?.items.length ?? 0) === 0}
      empty={
        <EmptyState icon={ListChecks} title={t("tasksEmptyTitle")} body={t("tasksEmptyBody")}>
          <button
            type="button"
            className="hy-btn min-h-12 md:min-h-10"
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
        const groups = groupTasks(
          data.tasks.filter((task) => match(task.title)),
          today.data,
          inbox.data === null ? null : { ...inbox.data, items: inbox.data.items.filter((i) => match(i.preview)) },
        ).filter((g) => allowed === null || allowed.includes(g.name))
        const actionable = data.tasks.find((task) => task.state !== "proposed") ?? data.tasks[0]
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
                      className="hy-input h-12 w-full md:h-9"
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
              {lan ? <Waiting feature="lan" /> : actionable && features.commands !== "on" ? <Waiting feature="commands" handle={actionable.handle} id={hintId} /> : null}
            </div>
            {groups.length === 0 ? (
              <EmptyState icon={Search} title={t("noResultsTitle", { q: query.trim() })} body={t("noResultsBody")}>
                <button type="button" className="hy-btn min-h-12 md:min-h-10" onClick={() => { setQuery(""); setFilter("all") }}>
                  {t("clearSearch")}
                </button>
              </EmptyState>
            ) : null}
            {groups.map((group) => (
              <section key={group.name} className="hy-glass hy-glass--card john-panel" aria-labelledby={`tg-${group.name}`} data-group={group.name}>
                <div className="jc-panel-head">
                  <h2 className="hy-title john-section-title" id={`tg-${group.name}`}>
                    <span className="min-w-0">{t(headings[group.name])}</span>
                    <span className="john-count">{group.tasks.length + group.approvals.length}</span>
                  </h2>
                </div>
                <ul className="hy-list">
                  {group.approvals.map((approval) => (
                    <li key={approval.id} className="hy-list__row john-row jc-stripe items-center gap-3" data-stripe="approval" data-testid="approval-row">
                      <span className="hy-list__icon hy-list__icon--warning" aria-hidden="true">
                        <ShieldCheck />
                      </span>
                      <span className="john-row__title min-w-0 flex-1">
                        <Text value={approval.preview} />
                      </span>
                      <a href={hrefFor("today")} className="hy-btn hy-btn--sm john-row__actions min-h-12 md:min-h-8">
                        {t("openInToday")}
                      </a>
                    </li>
                  ))}
                  {group.tasks.map((task) => (
                    <TaskRow key={task.id} task={task} selected={props.selected === task.id} hintId={hintId} group={group.name} />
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

/** The inspector with nothing picked yet: it holds its place, so picking a task never reflows the
 * list, and it says what will appear. */
function PickATask() {
  const { t } = useI18n()
  return (
    <div className="hy-stack items-start gap-3 p-5" data-testid="detail-empty">
      <span className="hy-empty__icon" aria-hidden="true">
        <MousePointerClick />
      </span>
      <p className="hy-secondary max-w-[40ch] text-pretty">{t("pickTask")}</p>
    </div>
  )
}

/**
 * Tasks as list and detail side by side (OpenCode's session list, VectorLab Split Pane). From 1280px
 * the detail is the inspector, so choosing a task updates it and never moves the list; from 1024px
 * it is a slide-over sheet (Escape closes it); on a phone and a tablet a task is a pushed screen with
 * a way back.
 */
export function TasksScreen({ selected }: { selected: string | null }) {
  const { t } = useI18n()
  const layout = useLayout()
  const inspector = useHasInspector()
  const desktop = layout === "desktop"

  if (selected && !desktop) return <TaskDetail id={selected} onPhone />

  return (
    <>
      <div className="hy-stack min-w-0 gap-3">
        <Body selected={selected} />
      </div>
      {desktop && inspector ? (
        <InspectorSlot>
          {selected ? (
            <aside key={selected} aria-label={t("task")} className="jc-pane john-sheet-in">
              <TaskDetail id={selected} onPhone={false} />
            </aside>
          ) : (
            <PickATask />
          )}
        </InspectorSlot>
      ) : null}
      {desktop && !inspector && selected ? (
        <Sheet label={t("task")} onClose={() => navigate(hrefFor("tasks"))} testId="task-sheet">
          <TaskDetail id={selected} onPhone={false} />
        </Sheet>
      ) : null}
    </>
  )
}
