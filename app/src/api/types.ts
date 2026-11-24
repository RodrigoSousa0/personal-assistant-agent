// Types for the John AI app API, version 1. Derived from docs/slices/APP-api-v1.md; untrusted text
// fields are `string | null` because minimal replies hide them.

export type TaskState =
  | "proposed"
  | "active"
  | "waiting_user"
  | "waiting_external"
  | "blocked"
  | "closed"
  | "cancelled"

export type TaskKind = "travel" | "bill" | "deadline" | "meeting" | "other"

export interface Me {
  schema: 1
  app_version: string
  build: string
  zone: string
  language: "en" | "pt" | null
  minimal_replies: boolean
  provider: "local" | "anthropic"
  run_state: string
  approvals_waiting: number
  needs_attention: number
}

export type TodayKind = "waiting" | "due_today" | "overdue" | "calendar" | "stale" | "sources"

export interface TodayItem {
  text: string | null
  task_id: string | null
  action_id: string | null
  at: string | null
}

export interface TodaySection {
  kind: TodayKind
  items: TodayItem[]
}

export interface Today {
  schema: 1
  now: string
  date: string
  sections: TodaySection[]
}

export interface Task {
  id: string
  handle: string
  state: TaskState
  kind: TaskKind
  title: string | null
  due: string | null
  due_is: "by" | "at"
  due_uncertain: boolean
  prepared: boolean
  updated_at: string
}

export interface Tasks {
  schema: 1
  tasks: Task[]
  counts: Record<"proposed" | "active" | "waiting_user" | "waiting_external" | "blocked", number>
}

export interface Why {
  schema: 1
  id: string
  state: TaskState
  title: string | null
  due: string | null
  evidence_count: number
  first_seen: string | null
  next_step: string | null
  waiting_on: { action: string; state: string }[]
  revision: number
  texts_dropped: boolean
}

export interface Evidence {
  source: string
  quote: string | null
  read_at: string
  dropped: boolean
}

export interface HistoryEntry {
  at: string
  revision: number
  state: string
  reason: string
}

export interface Reminder {
  at: string
  state: "pending" | "done" | "cancelled" | "held"
}

export interface TaskAction {
  id: string
  label: string
  state: string
  outcome: "confirmed" | "known_not_sent" | "unknown" | null
  at: string
  receipt: string | null
}

export interface TaskDetail {
  schema: 1
  why: Why
  kind: TaskKind
  handle: string
  evidence: Evidence[]
  history: HistoryEntry[]
  reminders: Reminder[]
  preparation: { at: string; text: string | null } | null
  actions: TaskAction[]
}

export interface MemoryNote {
  id: string
  kind: string
  text: string | null
  source: "owner" | "derived"
  pinned: boolean
  last_used_at: string | null
  created_at: string
}

export interface Memory {
  schema: 1
  notes: MemoryNote[]
  facts: { label: string; count: number }[]
  skills: { name: string; state: string; learned_at: string | null }[]
  conversation_turns: number
}

export interface AgentRun {
  id: string
  role: string
  task_id: string | null
  started_at: string
  calls_used: number | null
  calls_cap: number | null
  seconds: number | null
  seconds_cap: number | null
  outcome: string | null
  provider: "local" | "anthropic" | null
}

export interface Agents {
  schema: 1
  runs: AgentRun[]
  roles: { role: string; runs_today: number }[]
}

export interface Source {
  name: string
  state: "ok" | "paused" | "failing" | "off"
  last_sync_at: string | null
  next_due_at: string | null
  problem: string | null
  fix: string | null
}

export interface Sources {
  schema: 1
  sources: Source[]
}
