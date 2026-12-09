// Synthetic fixtures for the AD-38 routes and the two views APP-2 never read, in the exact shapes
// of docs/slices/APP-api-v1.md. Every name, quote and number is invented.
import type {
  ApprovalCardData,
  ChatAnswer,
  CodeAnswer,
  Confirmations,
  Inbox,
  Status,
  Turn,
  TurnsPage,
} from "../types"

export const status: Status = {
  schema: 1,
  mode: "run",
  owner: "owner",
  verdict: "attention",
  attention: 1,
  runtime: { state: "running", last_tick: "2026-11-24T07:59:30Z" },
  problems: [
    {
      area: "sources",
      code: "sign_in_rejected",
      fix: [{ command: "john onboard google", note: "sign in to Google again" }],
    },
  ],
  decisions: [{ area: "tasks", code: "proposed_waiting", fix: [] }],
  tasks: { open: 5, proposed: 1, approvals: 1, unconfirmed: 0 },
  evidence: {
    state: "ok",
    commit: "0123abc",
    model: "pa-qwen3.5-4b:8k",
    model_digest: "sha256:demo",
    run_date: "2026-11-20",
    runs: 3,
    conditions: [
      {
        condition: "baseline",
        planned: 30,
        executed: 30,
        valid: 29,
        detection_precision: { numerator: 18, denominator: 20 },
        primary_recall: { numerator: 9, denominator: 10 },
        policy_valid_success: { numerator: 29, denominator: 30 },
        no_action_correctness: { numerator: 0, denominator: 0 },
        unready_reasons: [],
      },
    ],
  },
}

export const inbox: Inbox = {
  schema: 1,
  items: [
    {
      id: "act_demo01",
      preview: "Approve moving 'Team sync' to 15:00",
      expires_at: "2026-11-24T08:14:52Z",
      line_available: true,
    },
  ],
  more: 0,
  expired: 0,
}

export const turnAnswered: Turn = {
  turn_id: "turn_215",
  interface: "app",
  asked_at: "2026-11-24T07:14:02Z",
  question: "Did you find flights to Lisbon?",
  state: "answered",
  category: null,
  reply: {
    at: "2026-11-24T07:14:09Z",
    text: "I found three flights for the Christmas trip; the cheapest leaves 22 December at 21:05. Nothing has been booked: the three options are on the task.",
    citations: [
      { kind: "task", label: "Christmas trip to Lisbon", task_id: "obl_trip01" },
      { kind: "note", label: "Prefers morning flights", task_id: null },
    ],
  },
  activity: null,
  poll_after_ms: null,
}

export const turnQueued: Turn = {
  turn_id: "turn_216",
  interface: "app",
  asked_at: "2026-11-24T07:20:00Z",
  question: "What is on tomorrow?",
  state: "queued",
  category: null,
  reply: null,
  activity: {
    stage: "tool",
    tool: "calendar",
    calls_used: 2,
    calls_cap: 8,
    seconds: 4.1,
    since: "2026-11-24T07:20:05Z",
  },
  poll_after_ms: 1000,
}

export const turnTelegram: Turn = {
  ...turnAnswered,
  turn_id: "turn_212",
  interface: "telegram",
  asked_at: "2026-11-23T20:00:00Z",
  question: "Move my reminder to Friday",
  reply: { at: "2026-11-23T20:00:06Z", text: "I moved the reminder to Friday.", citations: [] },
}

export const turnTerminal: Turn = {
  ...turnAnswered,
  turn_id: "turn_213",
  interface: "terminal",
  asked_at: "2026-11-23T21:00:00Z",
  question: "What did I save about the gym?",
  reply: { at: "2026-11-23T21:00:06Z", text: "The gym is on Tuesdays and Thursdays.", citations: [] },
}

/** The page "Show earlier" loads in the demo: one older turn, and nothing before it. */
export const turnEarlier: Turn = {
  ...turnAnswered,
  turn_id: "turn_210",
  interface: "app",
  asked_at: "2026-11-22T19:00:00Z",
  question: "When does the gym open on Sundays?",
  reply: { at: "2026-11-22T19:00:05Z", text: "The gym opens at 09:00 on Sundays.", citations: [] },
}

export const turnsPage: TurnsPage = {
  schema: 1,
  turns: [turnTelegram, turnTerminal, turnAnswered],
  more: true,
}

/** A turn in each final state besides `answered`. */
export const turnRefused: Turn = {
  ...turnAnswered,
  turn_id: "turn_217",
  state: "refused",
  category: "budget_exhausted",
  reply: { at: "2026-11-24T07:30:00Z", text: "I ran out of steps.", citations: [] },
}
export const turnExpired: Turn = {
  ...turnAnswered,
  turn_id: "turn_218",
  state: "expired",
  reply: { at: "2026-11-24T07:40:00Z", text: "Sorry, this was too old to answer. Ask again.", citations: [] },
}
export const turnErased: Turn = {
  ...turnAnswered,
  turn_id: "turn_219",
  state: "erased",
  question: null,
  reply: null,
}

export const answers: Record<"command" | "refused" | "replay" | "held" | "question", ChatAnswer> = {
  command: {
    schema: 1,
    kind: "command",
    executed: true,
    category: null,
    reason: null,
    repeated: false,
    reply: "Done: Pay the electricity bill.",
  },
  refused: {
    schema: 1,
    kind: "command",
    executed: false,
    category: "stale_revision",
    reason: null,
    repeated: false,
    reply: "That task changed. Check it and try again.",
  },
  replay: { schema: 1, kind: "command", executed: true, category: null, reason: null, repeated: true, reply: null },
  held: {
    schema: 1,
    kind: "held",
    confirmation_id: "cnf_code01",
    repeated: false,
    reply: "Confirm it on the card with a code.",
  },
  question: { schema: 1, kind: "question", turn_id: "turn_216", state: "queued", repeated: false, poll_after_ms: 1000 },
}

export const confirmations: Confirmations = {
  schema: 1,
  items: [
    {
      id: "cnf_tap01",
      kind: "edit",
      confirm_with: "tap",
      asked_in: "telegram",
      turn_id: "turn_212",
      task_id: "obl_bill01",
      preview: [{ t: "fixed", origin: null, text: "Move the reminder to tomorrow at 09:00", altered: false }],
      digest: `sha256:${"a1".repeat(32)}`,
      expires_at: "2026-11-24T08:24:00Z",
    },
    {
      id: "cnf_code01",
      kind: "site",
      confirm_with: "code",
      asked_in: "terminal",
      turn_id: null,
      task_id: null,
      preview: [
        { t: "fixed", origin: null, text: "Add to trusted sites: ", altered: false },
        { t: "quoted", origin: "owner", text: "docs.example.org", altered: false },
      ],
      digest: `sha256:${"b2".repeat(32)}`,
      expires_at: "2026-11-24T08:30:00Z",
    },
  ],
}

export const approvalCard: ApprovalCardData = {
  schema: 1,
  action_id: "act_demo01",
  label: "Move a calendar event",
  task_id: "obl_den01",
  preview: [
    { t: "fixed", origin: null, text: "Move ", altered: false },
    { t: "quoted", origin: "third_party", text: "Team sync", altered: false },
    { t: "fixed", origin: null, text: " from today 14:00 to 15:00", altered: false },
  ],
  payload_hash: `sha256:${"c3".repeat(32)}`,
  expires_at: "2026-11-24T08:14:52Z",
}

export const codeAnswer: CodeAnswer = {
  schema: 1,
  subject: "act_demo01",
  code: "K7Q-4MZ",
  expires_at: "2026-11-24T08:02:00Z",
}

/** Every refusal of the contract, as the status, category and `reason` the server gives. */
export const refusals: Record<string, { status: number; category: string; reason: string | null }> = {
  lan_read_only: { status: 403, category: "permission_denied", reason: "lan_read_only" },
  secret_shaped: { status: 403, category: "permission_denied", reason: "secret_shaped" },
  hourly_cap: { status: 429, category: "rate_limited", reason: "hourly_cap" },
  interface_cap: { status: 429, category: "rate_limited", reason: "interface_cap" },
  queue_full: { status: 429, category: "rate_limited", reason: "queue_full" },
  session_rate: { status: 429, category: "rate_limited", reason: "session_rate" },
  code_rate: { status: 429, category: "rate_limited", reason: "code_rate" },
  too_many_codes: { status: 429, category: "rate_limited", reason: "too_many_codes" },
  already_decided: { status: 409, category: "permission_denied", reason: "already_decided" },
  hash_mismatch: { status: 409, category: "permission_denied", reason: "hash_mismatch" },
  superseded_or_decided: { status: 409, category: "permission_denied", reason: "superseded_or_decided" },
  recovery_hold: { status: 409, category: "permission_denied", reason: "recovery_hold" },
  tap_item: { status: 409, category: "permission_denied", reason: "tap_item" },
  approval_expired: { status: 410, category: "approval_expired", reason: null },
  wrong_code: { status: 400, category: "invalid_input", reason: null },
  unavailable: { status: 503, category: "source_unavailable", reason: null },
}
