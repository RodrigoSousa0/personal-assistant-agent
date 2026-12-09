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
  /** What the supervisor last found of the local model; absent before this field existed. */
  model?: "resident" | "loading" | "unavailable" | null
  /** `fixture`: synthetic data and no Google; `personal`: the owner's own accounts. */
  mode?: "fixture" | "personal"
  approvals_waiting: number
  needs_attention: number
  /** From H2a: the calling session's interface and origin. Absent on a server before H2a. */
  interface?: "app" | "terminal"
  origin?: "loopback" | "lan"
  /** Gap G1 (not built yet): the route groups the server registered. When present it wins. */
  features?: string[]
}

/** The four AD-38 route groups the app switches on (see api/harness.ts). */
export type Feature = "chat" | "commands" | "confirmations" | "approvals"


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
  /** Items the server cut from this section (absent from older servers). */
  more?: number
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
  /** SF-c: the other open or proposed tasks that cite the same message. Absent on an older server. */
  same_source_as?: string[]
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
  /** SF-d: the hash of the change, the one the approval card shows. Absent on an older server. */
  payload_hash?: string
}

/** What `GET /tasks/{id}/trail` carries that the app reads: the closure the task waits for (SF-a). */
export type Closure =
  | "booking_confirmation"
  | "payment_match"
  | "calendar_readback"
  | "submission_receipt"
  | "owner_verified"

export interface TaskTrail {
  awaiting?: Closure | null
}

export interface TaskDetail {
  schema: 1
  why: Why
  kind: TaskKind
  handle: string
  evidence: Evidence[]
  history: HistoryEntry[]
  reminders: Reminder[]
  preparation: { at: string; text: string | null; options: FlightOption[] } | null
  actions: TaskAction[]
}

/** A typed flight option John read (observed web data, cheapest first, at most five). The free
 * text is null under minimal replies; there is no link, because nothing is booked. */
export interface FlightOption {
  provider: string | null
  from: string
  to: string
  departure_at: string
  arrival_at: string
  price: { minor: number; currency: string }
  stops: number
  duration_minutes: number
  baggage: string | null
  fare_conditions: string | null
  observed_at: string
  availability_uncertain: boolean
}

/** Where a memory item came from: the server's code-written label (null under minimal replies)
 * and the source's date (null for a source that is gone). */
export interface MemorySource {
  label: string | null
  at: string | null
}

export interface MemoryNote {
  id: string
  kind: string
  text: string | null
  /** One stored bit, flipped by Keep and Let John manage: "owner" is kept, "derived" John manages. */
  source: "owner" | "derived"
  /** null until the note was used after it was saved or last changed. */
  last_used_at: string | null
  created_at: string
  updated_at: string
  /** A saved language preference: `text` is then a bare language code ("en"), named by the app. */
  language: boolean
  sources: MemorySource[]
}

/** A current temporal fact. `valid_from` and `valid_to` are an instant or a `YYYY-MM-DD` date. */
export interface MemoryFact {
  id: string
  subject: string | null
  predicate: string
  value: string | null
  valid_from: string | null
  valid_to: string | null
  valid_label: string | null
  status: "supported" | "uncertain" | "conflict" | "missing"
  authority: string
  observed_at: string
  sources: MemorySource[]
  superseded_count: number
}

export type DigestKind = "person" | "preference" | "plan" | "owner_fact"
export type Relation = "family" | "partner" | "friend" | "colleague" | "client" | "neighbour" | "other"

/** A line John wrote from the owner's chats and emails (the digest). */
export interface MemoryDigest {
  id: string
  kind: DigestKind
  text: string | null
  relation: Relation | null
  when: string | null
  with_whom: string | null
  /** A person only: their role or how the owner knows them, as the messages said it. */
  about: string | null
  /** Short ids of the other lines that share a source message with this one (structure, never names). */
  linked: string[]
  from_owner: boolean
  /** The provider of the line's sources (`gmail`, `whatsapp`, ...); null when they mix or are gone. */
  provider: string | null
  recorded_at: string
  sources: MemorySource[]
}

export interface Memory {
  schema: 2
  notes: MemoryNote[]
  facts: MemoryFact[]
  digest: MemoryDigest[]
  /** How many digest lines are stored; `digest` carries at most 500. */
  digest_total: number
  skills: { name: string; state: string; learned_at: string | null }[]
  learning: "on" | "off" | "paused" | "frozen"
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

// --- status and inbox: the `john status --json` and `john inbox --json` shapes (schema 1) ---

export interface StatusFix {
  command: string | null
  note: string | null
}

export interface StatusRow {
  area: string
  code: string
  fix: StatusFix[]
}

export interface Status {
  schema: 1
  mode: string
  owner: string
  verdict: "ok" | "decisions" | "attention"
  attention: number
  runtime: { state: string; last_tick: string | null }
  problems: StatusRow[]
  decisions: StatusRow[]
  notes?: StatusRow[] // what the app did not check here: neutral, never a problem
  tasks: Record<string, number>
  evidence?: StatusEvidence // always sent since H6-c; optional so older fixtures still type-check
}

/** A fraction with denominator 0 is undefined: show "n/a", never 0 percent. */
export interface Fraction {
  numerator: number
  denominator: number
}

export interface ConditionEvidence {
  condition: string
  planned: number
  executed: number
  valid: number
  detection_precision: Fraction
  primary_recall: Fraction
  policy_valid_success: Fraction
  no_action_correctness: Fraction
  unready_reasons: string[]
}

/** The published development evaluation (H6-c), read by the same strict reader as `john status`. */
export type StatusEvidence =
  | { state: "not_run" }
  | { state: "source_unavailable"; category: "source_unavailable" }
  | {
      state: "ok"
      commit: string
      model: string
      model_digest: string
      run_date: string
      runs: number
      conditions: ConditionEvidence[]
    }

export interface InboxItem {
  id: string
  preview: string | null
  expires_at: string
  line_available: boolean
}

export interface Inbox {
  schema: 1
  items: InboxItem[]
  more: number
  expired: number
}

// --- AD-38: previews, chat, confirmations, approvals ---

export interface PreviewPart {
  t: "fixed" | "quoted"
  origin: "third_party" | "model" | "owner" | null
  text: string
  altered: boolean
}

export type Interface = "telegram" | "terminal" | "app"

// `stopped`: the owner sent /stop; the reply is the fixed line, the category null (AD-38 H3).
export type TurnState = "queued" | "answered" | "refused" | "expired" | "stopped" | "erased"

export interface Citation {
  kind: "task" | "note" | "message" | "fact" | "reference" | "tool"
  label: string | null
  task_id: string | null
}

export interface Activity {
  stage: "waiting" | "model" | "tool" | "writing"
  tool: string | null
  calls_used: number | null
  calls_cap: number | null
  seconds: number | null
  since: string | null
}

export interface Turn {
  turn_id: string
  interface: Interface
  asked_at: string
  question: string | null
  state: TurnState
  category: string | null
  reply: { at: string; text: string; citations: Citation[] } | null
  activity?: Activity | null
  poll_after_ms?: number | null
}

export interface TurnsPage {
  schema: 1
  turns: Turn[]
  more: boolean
}

export interface CommandAnswer {
  schema: 1
  kind: "command"
  executed: boolean
  category: string | null
  reason: string | null
  repeated: boolean
  reply: string | null
}

export interface HeldAnswer {
  schema: 1
  kind: "held"
  confirmation_id: string
  repeated: boolean
  reply: string | null
}

export interface QuestionAnswer {
  schema: 1
  kind: "question"
  turn_id: string
  state: TurnState
  repeated: boolean
  poll_after_ms: number | null
}

export type ChatAnswer = CommandAnswer | HeldAnswer | QuestionAnswer

export interface ConfirmationItem {
  id: string
  kind: string
  confirm_with: "tap" | "code"
  asked_in: Interface
  turn_id: string | null
  task_id: string | null
  preview: PreviewPart[]
  digest: string
  expires_at: string
}

export interface Confirmations {
  schema: 1
  items: ConfirmationItem[]
}

export interface ApprovalCardData {
  schema: 1
  action_id: string
  label: string
  task_id: string | null
  preview: PreviewPart[]
  payload_hash: string
  expires_at: string
}

export interface CodeAnswer {
  schema: 1
  subject: string
  code: string
  expires_at: string
}

export interface ApprovalAnswer {
  schema: 1
  action_id: string
  state: "ready" | "denied"
  repeated: boolean
  reply: string | null
}

export interface ConfirmAnswer {
  schema: 1
  id: string
  outcome: "done" | "approved" | "declined"
  repeated: boolean
  reply: string | null
}

// --- paired phones (AD-39), loopback only ---------------------------------------------------

export interface PairedDevice {
  id: string
  label: string
  paired_at: string
  last_seen_at: string | null
}

export interface Devices {
  schema: 1
  devices: PairedDevice[]
  /** The private address the phone listener serves on, or null while it is off. */
  address?: string | null
}

/** `POST /devices/pairing`: the QR address (secret in its fragment) and when the code expires. */
export interface Pairing {
  schema: 1
  url: string
  expires_at: string
}
