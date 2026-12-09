// Synthetic fixtures for the version-1 API (docs/slices/APP-api-v1.md). Used by the tests and by
// the dev-only `?fixtures` switch; the built app does not contain this file. Type-only imports keep
// it loadable by plain Node for the screenshot script. Every name, quote and number is invented.
import type {
  Agents,
  Devices,
  FlightOption,
  Me,
  Memory,
  Pairing,
  Sources,
  Status,
  Task,
  TaskDetail,
  TaskKind,
  TaskState,
  Tasks,
  Today,
} from "../types"

export const devices: Devices = {
  schema: 1,
  devices: [
    { id: "dev_phone01", label: "Pixel in the kitchen", paired_at: "2026-11-20T18:02:00Z", last_seen_at: "2026-11-24T07:40:00Z" },
    { id: "dev_tablet01", label: "Old tablet", paired_at: "2026-11-02T09:15:00Z", last_seen_at: null },
  ],
}

// The QR address of AD-39: a private address and a fragment the browser never sends. The secret is
// the shared test vector's (32 bytes of 0x01), never a real one.
export const pairing: Pairing = {
  schema: 1,
  url: "http://192.168.1.20:8765/pair#c=ABC123&s=AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE",
  expires_at: "2026-11-24T08:05:00Z",
}

export const me: Me = {
  schema: 1,
  app_version: "2.6.2",
  build: "c3c559e94f4a",
  zone: "Europe/Brussels",
  language: "en",
  minimal_replies: false,
  provider: "local",
  run_state: "running",
  model: "resident",
  mode: "personal",
  approvals_waiting: 1,
  needs_attention: 3,
  interface: "app",
  origin: "loopback",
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
        { text: "Team sync", task_id: null, action_id: null, at: "2026-11-24T13:00:00Z" },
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
    // The dentist and the group meeting came from one message, so each points at the other (SF-c).
    task("obl_den01", "#0b9e77", "waiting_user", "meeting", "Confirm the dentist time", "2026-11-24T16:30:00Z", {
      due_is: "at",
      same_source_as: ["obl_grp01"],
    }),
    task("obl_grp01", "#7d3cf2", "waiting_external", "meeting", "Group meeting, time not fixed", "2026-12-02", {
      due_uncertain: true,
      same_source_as: ["obl_den01"],
    }),
    task("obl_card01", "#c44b19", "blocked", "other", "Renew the library card", null),
  ],
  counts: { proposed: 1, active: 2, waiting_user: 1, waiting_external: 1, blocked: 1 },
}

function flight(
  departure_at: string,
  arrival_at: string,
  minor: number,
  stops: number,
  provider: string,
  baggage: string,
  availability_uncertain: boolean,
): FlightOption {
  return {
    provider,
    from: "BRU",
    to: "LIS",
    departure_at,
    arrival_at,
    price: { minor, currency: "EUR" },
    stops,
    duration_minutes: (Date.parse(arrival_at) - Date.parse(departure_at)) / 60000,
    baggage,
    fare_conditions: "Changes for a fee, no refund",
    observed_at: "2026-11-21T08:02:00Z",
    availability_uncertain,
  }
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
    next_step: "Look at the three flights John found and book the one you like yourself.",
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
    text: "Three flights found, nothing booked:\n1. Brussels to Lisbon, 22 Dec 21:05, one stop, EUR 96\n2. Brussels to Lisbon, 23 Dec 18:40, direct, EUR 112\n3. Brussels to Lisbon, 23 Dec 07:15, direct, EUR 128",
    // The typed options in the server's shape: cheapest first, no link (nothing is booked).
    options: [
      flight("2026-12-22T20:05:00Z", "2026-12-23T01:35:00Z", 9600, 1, "Synthetic Air", "Personal item only", false),
      flight("2026-12-23T17:40:00Z", "2026-12-23T20:30:00Z", 11200, 0, "Demo Wings", "Cabin bag 10 kg", true),
      flight("2026-12-23T06:15:00Z", "2026-12-23T09:05:00Z", 12800, 0, "Demo Wings", "Cabin bag 10 kg", true),
    ],
  },
  actions: [
    {
      id: "act_demo03",
      label: "Add a calendar event",
      state: "unknown",
      outcome: "unknown",
      at: "2026-11-22T10:05:00Z",
      receipt: null,
      payload_hash: `sha256:${"a1".repeat(32)}`,
    },
    {
      id: "act_demo04",
      label: "Move a calendar event",
      state: "known_not_sent",
      outcome: "known_not_sent",
      at: "2026-11-22T10:09:00Z",
      receipt: null,
      payload_hash: `sha256:${"b2".repeat(32)}`,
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
  preparation: { at: "2026-11-21T08:03:00Z", text: "Two work blocks are booked before the due date.", options: [] },
  actions: [
    {
      id: "act_demo02",
      label: "Move a calendar event",
      state: "confirmed",
      outcome: "confirmed",
      at: "2026-11-22T10:00:00Z",
      receipt: "read back from Google Calendar",
      payload_hash: `sha256:${"d4".repeat(32)}`,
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
  schema: 2,
  notes: [
    {
      id: "n3",
      kind: "profile",
      text: "Lives in Kortrijk",
      source: "owner",
      last_used_at: "2026-11-24T07:58:00Z",
      language: false,
      created_at: "2026-11-02T10:11:00Z",
      updated_at: "2026-11-02T10:11:00Z",
      sources: [],
    },
    {
      id: "n4",
      kind: "profile",
      text: "Prefers morning flights",
      source: "derived",
      last_used_at: null,
      language: false,
      created_at: "2026-11-05T18:30:00Z",
      updated_at: "2026-11-05T18:30:00Z",
      sources: [{ label: "your message in the app", at: "2026-11-05T18:29:40Z" }],
    },
    {
      id: "n7",
      kind: "note",
      text: "Gym is on Tuesdays and Thursdays at 18:00",
      source: "owner",
      last_used_at: "2026-11-21T08:03:00Z",
      language: false,
      created_at: "2026-11-09T12:00:00Z",
      updated_at: "2026-11-14T09:30:00Z",
      sources: [{ label: "your message in Telegram", at: "2026-11-09T11:59:20Z" }],
    },
    {
      id: "n9",
      kind: "note",
      text: "Mum's birthday is on 3 January",
      source: "derived",
      last_used_at: null,
      language: false,
      created_at: "2026-11-12T20:00:00Z",
      updated_at: "2026-11-12T20:00:00Z",
      sources: [
        { label: "your WhatsApp message", at: "2026-11-12T19:58:00Z" },
        { label: "a source that is gone", at: null },
      ],
    },
  ],
  facts: [
    {
      id: "f1",
      subject: "Alex",
      predicate: "location",
      value: "Kortrijk",
      valid_from: "2026-09-01",
      valid_to: null,
      valid_label: null,
      status: "supported",
      authority: "owner",
      observed_at: "2026-11-02T10:10:30Z",
      sources: [{ label: "your message in the app", at: "2026-11-02T10:10:30Z" }],
      superseded_count: 1,
    },
    {
      id: "f2",
      subject: "Alex",
      predicate: "preference.travel.max_price",
      value: "120.00 EUR",
      valid_from: "2026-11-15T21:00:00Z",
      valid_to: null,
      valid_label: null,
      status: "supported",
      authority: "owner",
      observed_at: "2026-11-15T20:58:00Z",
      sources: [{ label: "your message in Telegram", at: "2026-11-15T20:58:00Z" }],
      superseded_count: 1,
    },
    {
      id: "f3",
      subject: "Christmas trip",
      predicate: "obligation.travel.destination",
      value: "LIS",
      valid_from: "2026-12-20",
      valid_to: "2026-12-28",
      valid_label: null,
      status: "uncertain",
      authority: "source",
      observed_at: "2026-11-18T19:12:00Z",
      sources: [{ label: "a contact's WhatsApp message", at: "2026-11-18T19:12:00Z" }],
      superseded_count: 0,
    },
  ],
  digest: [
    {
      id: "d1",
      kind: "person",
      text: "Lotte",
      relation: "colleague",
      when: null,
      with_whom: null,
      about: "Works in the same lab",
      linked: [],
      from_owner: false,
      provider: "whatsapp",
      recorded_at: "2026-11-19T21:00:00Z",
      sources: [{ label: "a contact's WhatsApp message", at: "2026-11-19T18:40:00Z" }],
    },
    {
      id: "d2",
      kind: "plan",
      text: "Dinner at Mum's on Sunday",
      relation: null,
      when: "Sunday",
      with_whom: "Mum",
      about: null,
      linked: [],
      from_owner: true,
      provider: "whatsapp",
      recorded_at: "2026-11-20T21:00:00Z",
      sources: [{ label: "your WhatsApp message", at: "2026-11-20T17:05:00Z" }],
    },
    {
      id: "d3",
      kind: "preference",
      text: "Takes the train rather than the bus for short trips",
      relation: null,
      when: null,
      with_whom: null,
      about: null,
      linked: [],
      from_owner: true,
      provider: "whatsapp",
      recorded_at: "2026-11-21T21:00:00Z",
      sources: [{ label: "your WhatsApp message", at: "2026-11-21T08:15:00Z" }],
    },
  ],
  digest_total: 3,
  skills: [
    { name: "trip-preps", state: "on", learned_at: "2026-11-12T09:00:00Z" },
    { name: "bill-reminders", state: "off", learned_at: null },
  ],
  learning: "on",
}

export const agents: Agents = {
  schema: 1,
  runs: [
    ["ep_01", "specialist", "obl_trip01", "2026-11-24T07:42:51Z", 3, 14.2, "completed", "local"],
    ["ep_02", "triage", null, "2026-11-24T07:40:10Z", 1, 1.1, "completed", "local"],
    ["ep_03", "digest", null, "2026-11-24T07:38:00Z", 2, 6.8, "completed", "local"],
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
  // The day's counts are the runs above that started on 24 Nov, the fixtures' today.
  roles: [
    { role: "specialist", runs_today: 1 },
    { role: "triage", runs_today: 1 },
    { role: "digest", runs_today: 1 },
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
      fix: "Run john onboard google on this computer to sign in again.",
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

export * from "./ad38"
import {
  answers,
  approvalCard,
  codeAnswer,
  confirmations,
  inbox,
  status,
  turnAnswered,
  turnEarlier,
  turnsPage,
} from "./ad38"
import { DEVICE_KEY, readDevice, writeDevice } from "../device"
import { buildSeed, type Seed } from "./seed"
import { fixtureQuestion, fixtureTurn, freshTurns, newFixtureConversation, toolAnswer, toolHeld } from "./tools"
export { toolAnswer, toolHeld } from "./tools"
import { setupHeld, setupProvider, setupRoute } from "./setup"

export { resetSetupFixtures, setupHeld } from "./setup"

// The chat, confirmation and approval routes answer 404 here, like a server that has only the
// AD-38 contract (H0): every control that needs one shows its waiting state. Tests override them.

export interface Routed {
  status: number
  body: unknown
}

const notFound: Routed = {
  status: 404,
  body: { schema: 1, error: { category: "invalid_input", message: "Not found." } },
}

// `?fixtures=all` (dev only, for looking at the screens): every AD-38 route answers, with the dates
// moved to now so countdowns and the day's timeline are live. Plain `?fixtures` is the H0-only server.
function liveMode(): boolean {
  if (import.meta.env.MODE === "demo") return true
  return typeof window !== "undefined" && new URLSearchParams(window.location.search).get("fixtures") === "all"
}

function live<T>(value: T): T {
  const now = Date.now()
  const day = new Date(now).toISOString().slice(0, 10)
  const soon = (minutes: number) => new Date(now + minutes * 60_000).toISOString().replace(/\.\d+Z$/, "Z")
  // One clock: the digest's "now" (the status bar's "updated") and John's last tick are the real
  // now, like the greeting and the countdowns.
  return JSON.parse(
    JSON.stringify(value)
      .replaceAll("2026-11-24T08:00:00Z", soon(0))
      .replaceAll("2026-11-24T07:59:30Z", soon(-0.5))
      .replaceAll("2026-11-24T08:14:52Z", soon(14))
      .replaceAll("2026-11-24T08:24:00Z", soon(22))
      .replaceAll("2026-11-24T08:30:00Z", soon(28))
      .replaceAll("2026-11-24T08:02:00Z", soon(2))
      .replaceAll("2026-11-24T08:05:00Z", soon(5))
      .replaceAll("2026-11-24", day),
  ) as T
}

/** The status counts come from the same seed Today, Tasks and the inbox show, so they agree. */
function statusFor(seed: Seed): Status {
  const proposed = seed.tasks.tasks.filter((t) => t.state === "proposed").length
  return {
    ...live(status),
    tasks: { ...status.tasks, open: seed.tasks.tasks.length - proposed, proposed, approvals: seed.inbox.items.length },
  }
}

/** The rich sample set (seed.ts) on the live clock, built from the small fixtures moved to now. */
function seeded(): Seed {
  return buildSeed(
    Date.now(),
    live({ today, tasks, taskDetails, inbox, confirmations, approvalCard, memory, agents, sources, devices }),
  )
}

/** The trail's one field the app reads (SF-a): what an open task waits for, `null` once it ended. */
function trailBody(detail: TaskDetail): unknown {
  const open = detail.why.state !== "closed" && detail.why.state !== "cancelled"
  const awaiting = !open ? null : detail.kind === "travel" ? "booking_confirmation" : "owner_verified"
  return { schema: 1, id: detail.why.id, state: detail.why.state, kind: detail.kind, awaiting }
}

// `?fixtures=all&phone` (dev only): the app as a paired phone sees it, a `lan` origin with a
// device kept, so the phone screens can be checked in a narrow browser window.
const FIXTURE_PHONE = "dev_fixture_phone"

function phoneMode(): boolean {
  if (typeof window === "undefined" || import.meta.env.MODE === "demo") return false
  const on = new URLSearchParams(window.location.search).has("phone")
  if (on && readDevice() === null) writeDevice(FIXTURE_PHONE, new Uint8Array(32).fill(7))
  // Leaving phone mode drops the fixture device, never a real one.
  if (!on && readDevice()?.id === FIXTURE_PHONE) window.localStorage.removeItem(DEVICE_KEY)
  return on
}

function liveRoute(method: string, path: string, body: unknown): Routed | null {
  const clean = path.split("?")[0] ?? path
  const ok = (data: unknown): Routed => ({ status: 200, body: live(data) })
  if (method === "GET") {
    if (clean === "/me") {
      return ok({ ...me, provider: setupProvider(), origin: phoneMode() ? "lan" : me.origin, features: ["chat", "commands", "confirmations", "approvals"] })
    }
    if (clean === "/chat/turns") {
      // "Show earlier" asks with `before=`: the one older page is the last, so the list ends.
      if (path.includes("before=")) return ok({ ...turnsPage, turns: [turnEarlier], more: false })
      const turns = freshTurns()
      return ok(turns === null ? turnsPage : { ...turnsPage, turns, more: false })
    }
    const sent = fixtureTurn(clean.replace("/chat/turns/", ""))
    if (sent) return ok(sent)
    if (/^\/chat\/turns\/turn_216$/.test(clean)) return ok({ ...turnAnswered, turn_id: "turn_216", question: "What is on tomorrow?" })
    const seed = seeded()
    if (clean === "/confirmations") return { status: 200, body: { ...seed.confirmations, items: [...seed.confirmations.items, ...setupHeld, ...toolHeld] } }
    const card = /^\/approvals\/([^/]+)$/.exec(clean)
    if (card) {
      const found = seed.approvalCards[decodeURIComponent(card[1] ?? "")]
      return found ? { status: 200, body: found } : notFound
    }
    const detail = /^\/tasks\/([^/]+)$/.exec(clean)
    if (detail) {
      const found = seed.taskDetails[decodeURIComponent(detail[1] ?? "")]
      return found ? { status: 200, body: found } : notFound
    }
    const trail = /^\/tasks\/([^/]+)\/trail$/.exec(clean)
    if (trail) {
      const found = seed.taskDetails[decodeURIComponent(trail[1] ?? "")]
      return found ? { status: 200, body: trailBody(found) } : notFound
    }
    const table: Record<string, unknown> = {
      "/today": seed.today,
      "/tasks": seed.tasks,
      "/inbox": seed.inbox,
      "/agents": seed.agents,
      "/sources": seed.sources,
      "/memory": seed.memory,
      "/devices": seed.devices,
      "/status": statusFor(seed),
    }
    return table[clean] !== undefined ? { status: 200, body: table[clean] } : null
  }
  if (method === "POST") {
    if (clean === "/chat/messages") {
      const text = (body as { text?: string } | null)?.text ?? ""
      if (text.trim() === "/new") newFixtureConversation()
      const task = /^\/(done|accept|dismiss|snooze|memory (forget|pin|unpin))/.test(text)
      return ok(toolAnswer(text) ?? (task ? answers.command : text.startsWith("/") ? { ...answers.command, reply: "Done." } : fixtureQuestion(text)))
    }
    if (clean.endsWith("/code")) return ok(codeAnswer)
    if (clean.startsWith("/approvals/")) return ok({ schema: 1, action_id: "act_demo01", state: "ready", repeated: false, reply: "Approved." })
    if (clean.startsWith("/confirmations/")) return ok({ schema: 1, id: "cnf", outcome: "done", repeated: false, reply: "Done." })
    if (clean === "/devices/pairing") return ok(pairing)
    if (clean === "/pair") return ok({ schema: 1, device_id: "dev_new01", token: "tok_fixture" })
  }
  if (method === "DELETE" && clean.startsWith("/devices/")) return { status: 204, body: null }
  return null
}

/** The same answers the server gives, for tests and the dev-only `?fixtures` switch. */
export function fixtureRoute(method: string, path: string, payload?: unknown): Routed {
  if (path === "/session") return { status: 204, body: null }
  // APP-7: the setup routes answer in both modes, so their screens work against the plain fixtures.
  const setup = setupRoute(method, path, payload, liveMode())
  if (setup) return setup
  if (liveMode()) {
    const routed = liveRoute(method, path, payload)
    if (routed) return routed
  }
  if (method !== "GET") return notFound
  const clean = path.split("?")[0] ?? path
  const detail = /^\/tasks\/([^/]+)$/.exec(clean)
  if (detail) {
    const found = taskDetails[decodeURIComponent(detail[1] ?? "")]
    return found ? { status: 200, body: found } : notFound
  }
  const trail = /^\/tasks\/([^/]+)\/trail$/.exec(clean)
  if (trail) {
    const found = taskDetails[decodeURIComponent(trail[1] ?? "")]
    return found ? { status: 200, body: trailBody(found) } : notFound
  }
  const table: Record<string, unknown> = {
    "/me": { ...me, provider: setupProvider() },
    "/today": today,
    "/tasks": tasks,
    "/memory": memory,
    "/agents": agents,
    "/sources": sources,
    "/status": status,
    "/inbox": inbox,
    "/devices": devices,
  }
  const body = table[clean]
  return body === undefined ? notFound : { status: 200, body }
}
