// Synthetic fixtures for the version-1 API (docs/slices/APP-api-v1.md). Used by the tests and by
// the dev-only `?fixtures` switch; the built app does not contain this file. Type-only imports keep
// it loadable by plain Node for the screenshot script. Every name, quote and number is invented.
import type {
  Agents,
  Me,
  Memory,
  Sources,
  Task,
  TaskDetail,
  TaskKind,
  TaskState,
  Tasks,
  Today,
} from "../types"

export const me: Me = {
  schema: 1,
  app_version: "1.1.0",
  build: "c3c559e94f4a",
  zone: "Europe/Brussels",
  language: "en",
  minimal_replies: false,
  provider: "local",
  run_state: "running",
  approvals_waiting: 1,
  needs_attention: 3,
}

export const today: Today = {
  schema: 1,
  now: "2026-11-24T08:00:00Z",
  date: "2026-11-24",
  sections: [
    {
      kind: "waiting",
      items: [
        {
          text: "Approve moving 'Team sync' to 15:00",
          task_id: null,
          action_id: "act_demo01",
          at: null,
        },
      ],
    },
    {
      kind: "due_today",
      items: [{ text: "Pay the electricity bill", task_id: "obl_bill01", action_id: null, at: null }],
    },
    { kind: "overdue", items: [] },
    {
      kind: "calendar",
      items: [
        { text: "Team sync", task_id: null, action_id: null, at: "2026-11-24T14:00:00Z" },
        { text: "Dentist", task_id: null, action_id: null, at: "2026-11-24T16:30:00Z" },
      ],
    },
    {
      kind: "stale",
      items: [{ text: "Renew the library card", task_id: "obl_card01", action_id: null, at: null }],
    },
    {
      kind: "sources",
      items: [{ text: "Gmail: sign-in expired", task_id: null, action_id: null, at: null }],
    },
  ],
}

function task(
  id: string,
  handle: string,
  state: TaskState,
  kind: TaskKind,
  title: string,
  due: string | null,
  extra: Partial<Task> = {},
): Task {
  return {
    id,
    handle,
    state,
    kind,
    title,
    due,
    due_is: "by",
    due_uncertain: false,
    prepared: false,
    updated_at: "2026-11-23T19:02:11Z",
    ...extra,
  }
}

export const tasks: Tasks = {
  schema: 1,
  tasks: [
    task("obl_trip01", "#3f2a9c", "proposed", "travel", "Christmas trip to Lisbon", "2026-12-24", {
      prepared: true,
    }),
    task("obl_bill01", "#a81d40", "active", "bill", "Pay the electricity bill", "2026-11-24"),
    task("obl_rep01", "#52c7e1", "active", "deadline", "Hand in the project report", "2026-12-06", {
      prepared: true,
    }),
    task("obl_den01", "#0b9e77", "waiting_user", "meeting", "Confirm the dentist time", "2026-11-24T16:30:00Z", {
      due_is: "at",
    }),
    task("obl_grp01", "#7d3cf2", "waiting_external", "meeting", "Group meeting, time not fixed", "2026-12-02", {
      due_uncertain: true,
    }),
    task("obl_card01", "#c44b19", "blocked", "other", "Renew the library card", null),
  ],
  counts: { proposed: 1, active: 2, waiting_user: 1, waiting_external: 1, blocked: 1 },
}

const tripDetail: TaskDetail = {
  schema: 1,
  why: {
    schema: 1,
    id: "obl_trip01",
    state: "proposed",
    title: "Christmas trip to Lisbon",
    due: "by 24 Dec",
    evidence_count: 2,
    first_seen: "2026-11-20T21:14:09Z",
    next_step: "Choose one of the three flights John found.",
    waiting_on: [{ action: "Move a calendar event", state: "awaiting_approval" }],
    revision: 2,
    texts_dropped: true,
  },
  kind: "travel",
  handle: "#3f2a9c",
  evidence: [
    {
      source: "WhatsApp, Family",
      quote: "vamos a Lisboa no Natal?",
      read_at: "2026-11-20T21:14:03Z",
      dropped: false,
    },
    { source: "Gmail", quote: null, read_at: "2026-11-02T09:00:00Z", dropped: true },
  ],
  history: [
    { at: "2026-11-21T08:03:00Z", revision: 2, state: "proposed", reason: "linked" },
    { at: "2026-11-20T21:14:09Z", revision: 1, state: "proposed", reason: "created" },
  ],
  reminders: [{ at: "2026-12-23T07:00:00Z", state: "pending" }],
  preparation: {
    at: "2026-11-21T08:03:00Z",
    text: "Three flights found; the cheapest leaves 23 Dec 18:40.",
  },
  actions: [
    {
      id: "act_demo03",
      label: "Add a calendar event",
      state: "unknown",
      outcome: "unknown",
      at: "2026-11-22T10:05:00Z",
      receipt: null,
    },
    {
      id: "act_demo04",
      label: "Move a calendar event",
      state: "known_not_sent",
      outcome: "known_not_sent",
      at: "2026-11-22T10:09:00Z",
      receipt: null,
    },
  ],
}

function plainDetail(t: Task, reason: string): TaskDetail {
  return {
    schema: 1,
    why: {
      schema: 1,
      id: t.id,
      state: t.state,
      title: t.title,
      due: t.due,
      evidence_count: 1,
      first_seen: "2026-11-19T10:00:00Z",
      next_step: "Waiting for you to look at it.",
      waiting_on: [],
      revision: 1,
      texts_dropped: false,
    },
    kind: t.kind,
    handle: t.handle,
    evidence: [
      {
        source: "Gmail",
        quote: "Reminder: your payment is due soon.",
        read_at: "2026-11-19T10:00:00Z",
        dropped: false,
      },
    ],
    history: [{ at: "2026-11-19T10:00:05Z", revision: 1, state: t.state, reason }],
    reminders: [],
    preparation: null,
    actions: [],
  }
}

// The active report task has a preparation and a confirmed calendar move, so every phase is lit.
const reportTask = tasks.tasks.find((t) => t.id === "obl_rep01") as Task
const reportDetail: TaskDetail = {
  ...plainDetail(reportTask, "created"),
  preparation: { at: "2026-11-21T08:03:00Z", text: "Two work blocks are booked before the due date." },
  actions: [
    {
      id: "act_demo02",
      label: "Move a calendar event",
      state: "confirmed",
      outcome: "confirmed",
      at: "2026-11-22T10:00:00Z",
      receipt: "read back from Google Calendar",
    },
  ],
}

export const taskDetails: Record<string, TaskDetail> = {
  obl_trip01: tripDetail,
  obl_rep01: reportDetail,
  ...Object.fromEntries(
    tasks.tasks
      .filter((t) => t.id !== "obl_trip01" && t.id !== "obl_rep01")
      .map((t) => [t.id, plainDetail(t, "created")]),
  ),
}

export const memory: Memory = {
  schema: 1,
  notes: [
    {
      id: "n3",
      kind: "profile",
      text: "Lives in Kortrijk",
      source: "owner",
      pinned: true,
      last_used_at: "2026-11-24T07:58:00Z",
      created_at: "2026-11-02T10:11:00Z",
    },
    {
      id: "n4",
      kind: "profile",
      text: "Prefers morning flights",
      source: "derived",
      pinned: false,
      last_used_at: null,
      created_at: "2026-11-05T18:30:00Z",
    },
    {
      id: "n7",
      kind: "note",
      text: "Gym is on Tuesdays and Thursdays at 18:00",
      source: "owner",
      pinned: false,
      last_used_at: "2026-11-21T08:03:00Z",
      created_at: "2026-11-09T12:00:00Z",
    },
    {
      id: "n9",
      kind: "note",
      text: "Mum's birthday is on 3 January",
      source: "derived",
      pinned: false,
      last_used_at: null,
      created_at: "2026-11-12T20:00:00Z",
    },
  ],
  facts: [{ label: "Travel preferences", count: 3 }],
  skills: [
    { name: "trip-preps", state: "on", learned_at: "2026-11-12T09:00:00Z" },
    { name: "bill-reminders", state: "off", learned_at: null },
  ],
  conversation_turns: 214,
}

export const agents: Agents = {
  schema: 1,
  runs: [
    ["ep_01", "specialist", "obl_trip01", "2026-11-21T08:02:51Z", 3, 14.2, "completed", "local"],
    ["ep_02", "triage", null, "2026-11-21T08:00:10Z", 1, 1.1, "completed", "local"],
    ["ep_03", "digest", null, "2026-11-21T07:58:00Z", 2, 6.8, "completed", "local"],
    ["ep_04", "chat", null, "2026-11-20T21:20:00Z", 8, 120, "budget_exhausted", "anthropic"],
    ["ep_05", "briefer", null, "2026-11-20T07:00:00Z", 2, 9.4, "completed", "local"],
    ["ep_06", "owner_facts", null, "2026-11-19T18:00:00Z", 1, 2.2, "completed", "local"],
    ["ep_07", "skill_learner", null, "2026-11-12T09:00:00Z", 4, 31, "failed", "local"],
  ].map(([id, role, task, at, calls, seconds, outcome, provider]) => ({
    id: id as string,
    role: role as string,
    task_id: task as string | null,
    started_at: at as string,
    calls_used: calls as number,
    calls_cap: 8,
    seconds: seconds as number,
    seconds_cap: 120,
    outcome: outcome as string,
    provider: provider as "local" | "anthropic",
  })),
  roles: [
    { role: "triage", runs_today: 12 },
    { role: "specialist", runs_today: 1 },
  ],
}

export const sources: Sources = {
  schema: 1,
  sources: [
    {
      name: "Calendar",
      state: "ok",
      last_sync_at: "2026-11-24T07:55:00Z",
      next_due_at: "2026-11-24T08:00:00Z",
      problem: null,
      fix: null,
    },
    {
      name: "Gmail",
      state: "failing",
      last_sync_at: "2026-11-23T18:00:00Z",
      next_due_at: null,
      problem: "Gmail: sign-in expired",
      fix: "Run john setup gmail on this computer to sign in again.",
    },
    {
      name: "Telegram",
      state: "paused",
      last_sync_at: "2026-11-22T10:00:00Z",
      next_due_at: null,
      problem: null,
      fix: null,
    },
  ],
}

export interface Routed {
  status: number
  body: unknown
}

const notFound: Routed = {
  status: 404,
  body: { schema: 1, error: { category: "invalid_input", message: "Not found." } },
}

/** The same answers the server gives, for tests and the dev-only `?fixtures` switch. */
export function fixtureRoute(method: string, path: string): Routed {
  if (path === "/session") return { status: 204, body: null }
  if (method !== "GET") return notFound
  const clean = path.split("?")[0] ?? path
  const detail = /^\/tasks\/([^/]+)$/.exec(clean)
  if (detail) {
    const found = taskDetails[decodeURIComponent(detail[1] ?? "")]
    return found ? { status: 200, body: found } : notFound
  }
  const table: Record<string, unknown> = {
    "/me": me,
    "/today": today,
    "/tasks": tasks,
    "/memory": memory,
    "/agents": agents,
    "/sources": sources,
  }
  const body = table[clean]
  return body === undefined ? notFound : { status: 200, body }
}
