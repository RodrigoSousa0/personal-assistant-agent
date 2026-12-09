import { dueDayOffset } from "@/lib/format"
import type {
  ConfirmationItem,
  Confirmations,
  Inbox,
  InboxItem,
  Sources,
  Task,
  Tasks,
  Today,
  TodayItem,
  TodayKind,
} from "@/api/types"
import { isInstant } from "./dayTime"

// The data rules of Today and Tasks, as plain functions so the tests can pin them.

export type NeedItem =
  | { kind: "approval"; key: string; approval: InboxItem }
  | { kind: "proposal"; key: string; task: Task }
  | { kind: "held"; key: string; item: ConfirmationItem }
  | { kind: "source"; key: string; name: string | null }

/**
 * "Needs you" is built from the sources of truth, not from `/today.waiting`: that list holds at
 * most 8 lines with proposals first, so approvals could fall off it, and APP-2 added the proposals
 * from `/tasks` to it a second time. Approvals first (soonest expiry first), then held changes,
 * then the tasks John suggested.
 */
export function needsYou(
  inbox: Inbox | null,
  tasks: Tasks | null,
  confirmations: Confirmations | null,
  failing: (string | null)[] = [],
  now: number = Date.now(),
): NeedItem[] {
  const approvals = openApprovals(inbox, now)
    .sort((a, b) => a.expires_at.localeCompare(b.expires_at))
    .map((approval): NeedItem => ({ kind: "approval", key: `approval-${approval.id}`, approval }))
  const held = (Array.isArray(confirmations?.items) ? confirmations.items : []).filter((item) => !ended(item.expires_at, now)).map(
    (item): NeedItem => ({ kind: "held", key: `held-${item.id}`, item }),
  )
  const proposals = (Array.isArray(tasks?.tasks) ? tasks.tasks : [])
    .filter((task) => task.state === "proposed")
    .map((task): NeedItem => ({ kind: "proposal", key: `proposal-${task.id}`, task }))
  const sources = failing.map((name, index): NeedItem => ({ kind: "source", key: `source-${index}`, name }))
  return [...approvals, ...held, ...proposals, ...sources]
}

/** True once an instant has passed: an expired approval or held change no longer needs the owner. */
function ended(at: string, now: number): boolean {
  return new Date(at).getTime() <= now
}

function openApprovals(inbox: Inbox | null, now: number): InboxItem[] {
  return (Array.isArray(inbox?.items) ? inbox.items : []).filter((item) => !ended(item.expires_at, now))
}

export type Focus =
  | { kind: "approval"; approval: InboxItem }
  | { kind: "proposal"; task: Task }
  | { kind: "held"; item: ConfirmationItem }
  | { kind: "overdue" | "due_today"; item: TodayItem; task: Task | null }

/** The "Needs you" key of the thing a focus shows, or null when it is not one of the needs. */
export function focusKey(focus: Focus | null): string | null {
  if (focus === null) return null
  if (focus.kind === "approval") return `approval-${focus.approval.id}`
  if (focus.kind === "proposal") return `proposal-${focus.task.id}`
  if (focus.kind === "held") return `held-${focus.item.id}`
  return null
}

/** The focus that shows one need, so a row of "Needs you" opens its decision in the one focus card. */
export function needFocus(need: NeedItem): Focus | null {
  if (need.kind === "approval") return { kind: "approval", approval: need.approval }
  if (need.kind === "proposal") return { kind: "proposal", task: need.task }
  if (need.kind === "held") return { kind: "held", item: need.item }
  return null
}

function section(today: Today | null, kind: "overdue" | "due_today"): TodayItem[] {
  return today?.sections.find((s) => s.kind === kind)?.items ?? []
}

/** The one thing the focus card shows: the approval that expires soonest; else the proposal due
 * soonest; else the first overdue task; else the first due today; else nothing. */
export function pickFocus(inbox: Inbox | null, tasks: Tasks | null, today: Today | null, now: number = Date.now()): Focus | null {
  const approval = openApprovals(inbox, now).sort((a, b) => a.expires_at.localeCompare(b.expires_at))[0]
  if (approval) return { kind: "approval", approval }
  const proposal = (tasks?.tasks ?? [])
    .filter((task) => task.state === "proposed")
    .sort((a, b) => (a.due ?? "9999").localeCompare(b.due ?? "9999"))[0]
  if (proposal) return { kind: "proposal", task: proposal }
  for (const kind of ["overdue", "due_today"] as const) {
    const item = section(today, kind)[0]
    if (item) return { kind, item, task: taskFor(tasks, item) }
  }
  return null
}

export function taskFor(tasks: Tasks | null, item: TodayItem): Task | null {
  return item.task_id === null ? null : (tasks?.tasks.find((t) => t.id === item.task_id) ?? null)
}

// --- Tasks groups -------------------------------------------------------------------------------

export type GroupName = "proposed" | "overdue" | "due_today" | "later" | "no_date"

export interface TaskGroup {
  name: GroupName
  tasks: Task[]
}

const ORDER: GroupName[] = ["proposed", "overdue", "due_today", "later", "no_date"]

/**
 * Each open task is in exactly one group: a proposal under Suggested whatever its due; otherwise
 * Overdue or Due today by the ids the digest lists in `/today`; otherwise Later when it has a due,
 * else No date. Overdue and due today are the digest's own lists, never recomputed here, so the app
 * and the briefing cannot disagree.
 */
export function groupTasks(tasks: Task[], today: Today | null, zone = "Europe/Brussels", now: Date = new Date()): TaskGroup[] {
  const overdue = new Set(section(today, "overdue").map((i) => i.task_id))
  const dueToday = new Set(section(today, "due_today").map((i) => i.task_id))
  // The digest's lists win, so the app and the briefing agree. Only where the server says it cut a
  // list ("and N more") is a task missing from it placed by its own due day, so a past-due task the
  // cap dropped never shows under Later.
  const cut = (kind: TodayKind) => (today?.sections.find((s) => s.kind === kind)?.more ?? 0) > 0
  const byDay = (task: Task): GroupName => {
    if (task.due === null) return "no_date"
    const days = task.due_uncertain ? null : dueDayOffset(task, zone, now)
    if (days !== null && days < 0 && cut("overdue")) return "overdue"
    if (days === 0 && cut("due_today")) return "due_today"
    return "later"
  }
  const groupOf = (task: Task): GroupName =>
    task.state === "proposed" ? "proposed" : overdue.has(task.id) ? "overdue" : dueToday.has(task.id) ? "due_today" : byDay(task)
  return ORDER.map((name) => ({
    name,
    tasks: tasks.filter((task) => groupOf(task) === name),
  })).filter((group) => group.tasks.length > 0)
}

/**
 * The sources that need fixing, one entry each: by name from `/sources` when it is read, else one
 * unnamed entry per line the digest lists. "Needs you" names the blind spot beside what waits.
 */
export function failingSources(sources: Sources | null, today: Today | null): (string | null)[] {
  if (Array.isArray(sources?.sources)) {
    return sources.sources.filter((s) => s.state === "failing").map((s) => s.name)
  }
  return section2(today, "sources").map(() => null)
}

function section2(today: Today | null, kind: string): TodayItem[] {
  return today?.sections.find((s) => s.kind === kind)?.items ?? []
}
