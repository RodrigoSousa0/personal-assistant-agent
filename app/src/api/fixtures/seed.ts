// The rich sample data of `?fixtures=all` (dev only) and the demo bundle: enough tasks, approvals,
// memory and runs to look at every screen at a realistic size, in English and Dutch.
// Every name, quote and number is invented. All dates are built from the real clock, so the day's
// timeline, the countdowns and "overdue" stay true whenever the screens are opened. The tests pin
// the small fixtures in `index.ts`; this set only extends them (the base entries come first,
// unchanged), so a test that reads the live mode still finds the entries it knows.
import type {
  Agents,
  ApprovalCardData,
  Confirmations,
  Devices,
  Evidence,
  Inbox,
  Memory,
  Sources,
  Task,
  TaskAction,
  TaskDetail,
  TaskKind,
  TaskState,
  Tasks,
  Today,
  TodayItem,
} from "../types"

export interface SeedBase {
  today: Today
  tasks: Tasks
  taskDetails: Record<string, TaskDetail>
  inbox: Inbox
  confirmations: Confirmations
  approvalCard: ApprovalCardData
  memory: Memory
  agents: Agents
  sources: Sources
  devices: Devices
}

export interface Seed extends SeedBase {
  approvalCards: Record<string, ApprovalCardData>
}

type Act = [label: string, outcome: TaskAction["outcome"], receipt?: string]

interface Spec {
  id: string
  state: TaskState
  kind: TaskKind
  title: string
  /** Days from today for a date-only due, or [days, hour, minute] (Brussels) for an instant. */
  due: number | [number, number, number] | null
  uncertain?: boolean
  quote: [source: string, text: string | null, daysAgo: number]
  more?: [source: string, text: string | null, daysAgo: number][]
  prep?: string
  next?: string
  acts?: Act[]
  reminders?: [days: number, state: "pending" | "done" | "cancelled" | "held"][]
  snoozed?: boolean
}

// Open tasks: every state and kind, short and long titles, three languages.
const openSpecs: Spec[] = [
  { id: "obl_s01", state: "proposed", kind: "travel", title: "Weekend in Ghent with the cousins", due: 12, quote: ["WhatsApp, Cousins", "zullen we in januari een weekend naar Gent?", 2], prep: "Two hotels near the Korenmarkt have rooms for that weekend.", next: "Track it, and John looks at train times." },
  { id: "obl_s02", state: "proposed", kind: "other", title: "Antwoord aan de buren over de haag", due: null, quote: ["WhatsApp, Buren", "Mogen we de haag volgende week snoeien? Laat je iets weten?", 1] },
  { id: "obl_s03", state: "proposed", kind: "bill", title: "Pay the gym fee", due: 3, quote: ["Gmail", "Your December membership fee is due.", 1] },
  { id: "obl_s04", state: "proposed", kind: "meeting", title: "Coffee with Sam about the internship", due: 2, uncertain: true, quote: ["Telegram, Sam", "coffee one of these days? want to hear about the internship", 0] },
  { id: "obl_a01", state: "active", kind: "bill", title: "Water bill, second reminder", due: -2, quote: ["Gmail", "Second reminder: your water bill is overdue.", 9], more: [["Gmail", null, 30]], reminders: [[-3, "done"], [-1, "done"]] },
  { id: "obl_a02", state: "active", kind: "deadline", title: "Submit the statistics assignment (part 2: regression, residual plots and a one-page discussion of the outliers)", due: 1, quote: ["Gmail, Course", "Part 2 is due tomorrow at noon. Include the residual plots.", 6], prep: "The data file and last week's notes are in one folder; the plots still need the outliers marked.", next: "Finish the discussion page; John reminds you at 09:00.", reminders: [[1, "pending"]] },
  { id: "obl_a03", state: "active", kind: "deadline", title: "Hand in the internship report", due: 5, quote: ["Gmail, School", "The internship report is due by Friday.", 4], acts: [["Add two work blocks to the calendar", "confirmed", "read back from Google Calendar"]] },
  { id: "obl_a04", state: "active", kind: "other", title: "Return the drill to Lotte", due: -5, quote: ["WhatsApp, Lotte", "heb je de boormachine nog nodig?", 12], snoozed: true },
  { id: "obl_a05", state: "active", kind: "bill", title: "Car insurance renewal", due: 9, quote: ["Gmail", "Your policy renews on the 15th. Reply to change your cover.", 3], prep: "This year's price is 6% higher; last year's cover is unchanged.", acts: [["Send the renewal question to the insurer", "known_not_sent"]] },
  { id: "obl_a06", state: "active", kind: "meeting", title: "Parent evening at school", due: [1, 19, 0], quote: ["Gmail, School", "Parent evening is tomorrow from 19:00 in room 2.14.", 5], acts: [["Add a calendar event", "unknown"]] },
  { id: "obl_a07", state: "active", kind: "other", title: "Fiets naar de herstelling brengen", due: 4, quote: ["Telegram, Fietsenmaker", "Je kan de fiets donderdag binnenbrengen.", 2] },
  { id: "obl_a08", state: "active", kind: "deadline", title: "Tax return", due: 20, quote: ["Gmail", "Your tax return is ready to check online.", 10], prep: "Last year's return and this year's pay slips are listed; two receipts are missing." },
  { id: "obl_a09", state: "active", kind: "other", title: "Buy a present for Mum", due: 28, quote: ["WhatsApp, Family", "don't forget Mum's present!", 7] },
  { id: "obl_a10", state: "active", kind: "travel", title: "Train tickets to Amsterdam", due: 15, quote: ["Telegram, Noor", "kom je de 20ste naar Amsterdam?", 3], prep: "The 08:52 train is the cheapest; a return is 58 euro.", acts: [["Add the trip to the calendar", "confirmed", "read back from Google Calendar"]] },
  { id: "obl_a11", state: "active", kind: "other", title: "Call the landlord", due: null, quote: ["WhatsApp, Landlord", "Can you call me about the heating?", 21] },
  { id: "obl_a12", state: "active", kind: "bill", title: "Phone bill", due: 0, quote: ["Gmail", "Your phone bill is ready.", 4] },
  { id: "obl_w01", state: "waiting_user", kind: "meeting", title: "Pick a time for the thesis meeting", due: 3, quote: ["Gmail, Supervisor", "Tuesday or Wednesday afternoon, which suits you?", 1], next: "Choose Tuesday or Wednesday." },
  { id: "obl_w02", state: "waiting_user", kind: "travel", title: "Confirm the hotel in Porto", due: 18, quote: ["Gmail, Hotel", "Please confirm your booking by the 20th.", 2], prep: "The booking is for two nights; free cancellation until the 18th." },
  { id: "obl_w03", state: "waiting_user", kind: "other", title: "Say yes or no to the book club", due: null, quote: ["Telegram, Book club", "are you in for January?", 16] },
  { id: "obl_x01", state: "waiting_external", kind: "other", title: "Refund from the webshop", due: 7, uncertain: true, quote: ["Gmail, Webshop", "Your return was received. The refund follows within 14 days.", 8] },
  { id: "obl_x02", state: "waiting_external", kind: "meeting", title: "Reply from the dentist about January", due: null, quote: ["Gmail, Dentist", "We will let you know about January shortly.", 6] },
  { id: "obl_x03", state: "waiting_external", kind: "deadline", title: "Feedback van de promotor op hoofdstuk 3", due: 6, quote: ["Gmail, Promotor", "Ik bekijk hoofdstuk 3 deze week.", 4] },
  { id: "obl_b01", state: "blocked", kind: "travel", title: "Passport renewal (needs a photo first)", due: 40, quote: ["Gmail, Town hall", "Bring a recent photo to renew your passport.", 11] },
  { id: "obl_b02", state: "blocked", kind: "bill", title: "Gas meter reading", due: -1, quote: ["Gmail", "Please enter your meter reading by the end of the month.", 14], acts: [["Fill in the meter reading", "unknown"]] },
]

// Finished and dismissed tasks: the list API never returns them (it carries open and proposed
// tasks only), so they are reachable by link, as from a chat citation.
const finished: Spec[] = [
  { id: "obl_d01", state: "closed", kind: "bill", title: "Paid the internet bill", due: -4, quote: ["Gmail", "Your internet bill is ready.", 12], prep: "The amount matches last month.", acts: [["Mark the bill as paid", "confirmed", "read back from the bank export"]], reminders: [[-6, "done"]] },
  { id: "obl_d02", state: "closed", kind: "meeting", title: "Booked the haircut", due: -2, quote: ["WhatsApp, Salon", "Zaterdag om 10u past nog.", 6], acts: [["Add a calendar event", "confirmed", "read back from Google Calendar"]] },
  { id: "obl_d03", state: "cancelled", kind: "other", title: "Join the running club", due: null, quote: ["Telegram, Running club", "Training is on Sundays at 9!", 20] },
  { id: "obl_d04", state: "closed", kind: "deadline", title: "Sent the motivation letter", due: -8, quote: ["Gmail", null, 25], acts: [["Send the letter", "confirmed", "found in Sent mail"]] },
]

const HANDLES = "0123456789abcdef"

function handleOf(id: string): string {
  let h = 7
  for (const c of id) h = (h * 31 + c.charCodeAt(0)) >>> 0
  let out = "#"
  for (let i = 0; i < 6; i += 1) out += HANDLES[(h >>> (i * 4)) & 15]
  return out
}

/** Build the rich set from the (already live) base fixtures and the real clock. */
export function buildSeed(now: number, base: SeedBase): Seed {
  const dayStart = Date.UTC(new Date(now).getUTCFullYear(), new Date(now).getUTCMonth(), new Date(now).getUTCDate())
  const iso = (ms: number) => new Date(ms).toISOString().replace(/\.\d+Z$/, "Z")
  // Brussels is UTC+1 in winter; the sample day is a winter day, so local hour h is UTC h-1.
  const at = (days: number, hour = 12, minute = 0) => iso(dayStart + days * 86_400_000 + (hour - 1) * 3_600_000 + minute * 60_000)
  const date = (days: number) => at(days).slice(0, 10)
  const soon = (minutes: number) => iso(now + minutes * 60_000)

  // "in januari" is a January date whenever the sample is opened: the next 17 January (this year's
  // while it is still January and not past), never a due that disagrees with the quote.
  const nowDate = new Date(now)
  const janYear = nowDate.getUTCMonth() === 0 && nowDate.getUTCDate() < 17 ? nowDate.getUTCFullYear() : nowDate.getUTCFullYear() + 1
  const daysToJanuary = Math.round((Date.UTC(janYear, 0, 17) - dayStart) / 86_400_000)
  const open = openSpecs.map((s) => (s.id === "obl_s01" ? { ...s, due: daysToJanuary } : s))

  const toTask = (s: Spec): Task => ({
    id: s.id,
    handle: handleOf(s.id),
    state: s.state,
    kind: s.kind,
    title: s.title,
    due: s.due === null ? null : typeof s.due === "number" ? date(s.due) : at(...s.due),
    due_is: Array.isArray(s.due) ? "at" : "by",
    due_uncertain: s.uncertain ?? false,
    prepared: s.prep !== undefined,
    updated_at: at(-1, 18, 20),
  })

  const toDetail = (s: Spec, t: Task): TaskDetail => {
    const quotes = [s.quote, ...(s.more ?? [])]
    const evidence: Evidence[] = quotes.map(([source, text, ago], i) => ({
      source,
      quote: text,
      read_at: at(-ago, 9 + i, 12),
      dropped: text === null,
    }))
    const seen = at(-s.quote[2], 9, 14)
    const history = [
      { at: seen, revision: 1, state: s.state === "proposed" ? "proposed" : "active", reason: "created" },
      ...(s.more ? [{ at: at(-s.quote[2] + 1, 8, 3), revision: 2, state: "active", reason: "linked" }] : []),
      ...(s.snoozed ? [{ at: at(-2, 20, 0), revision: 3, state: "active", reason: "snoozed" }] : []),
      ...(s.state === "closed" ? [{ at: at(-1, 10, 0), revision: 4, state: "closed", reason: "owner_done" }] : []),
      ...(s.state === "cancelled" ? [{ at: at(-15, 10, 0), revision: 2, state: "cancelled", reason: "owner_dismissed" }] : []),
    ].reverse()
    const actions: TaskAction[] = (s.acts ?? []).map(([label, outcome, receipt], i) => ({
      id: `act_${s.id.slice(4)}_${i}`,
      label,
      state: outcome ?? "awaiting_approval",
      outcome,
      at: at(-Math.max(0, s.quote[2] - 2), 11, 5 + i * 4),
      receipt: outcome === "confirmed" ? (receipt ?? null) : null,
      payload_hash: `sha256:${handleOf(`${s.id}${i}`).slice(1).repeat(11).slice(0, 64)}`,
    }))
    return {
      schema: 1,
      why: {
        schema: 1,
        id: t.id,
        state: t.state,
        title: t.title,
        // The server sends this as display text ("by 24 Dec"), so the sample does too.
        due: t.due === null ? null : `${t.due_is} ${new Date(t.due).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "Europe/Brussels" })}`,
        evidence_count: evidence.length,
        first_seen: seen,
        next_step: s.next ?? (s.state === "closed" || s.state === "cancelled" ? "" : "Waiting for you to look at it."),
        waiting_on: actions.filter((a) => a.state === "awaiting_approval").map((a) => ({ action: a.label, state: a.state })),
        revision: history.length,
        texts_dropped: evidence.some((e) => e.dropped),
      },
      kind: t.kind,
      handle: t.handle,
      evidence,
      history,
      reminders: (s.reminders ?? []).map(([days, state]) => ({ at: at(days, 9, 0), state })),
      preparation: s.prep ? { at: at(-Math.max(0, s.quote[2] - 1), 8, 3), text: s.prep, options: [] } : null,
      actions,
    }
  }

  const openTasks = open.map(toTask)
  const allTasks = [...base.tasks.tasks, ...openTasks]
  const details: Record<string, TaskDetail> = { ...base.taskDetails }
  for (const [i, s] of [...open, ...finished].entries()) {
    const t = i < open.length ? openTasks[i]! : toTask(s)
    details[s.id] = toDetail(s, t)
  }

  const counts = { proposed: 0, active: 0, waiting_user: 0, waiting_external: 0, blocked: 0 }
  for (const t of allTasks) if (t.state in counts) counts[t.state as keyof typeof counts] += 1

  const item = (text: string, task_id: string | null = null, when: string | null = null): TodayItem => ({ text, task_id, action_id: null, at: when })
  const byId = (id: string) => allTasks.find((t) => t.id === id)?.title ?? null
  // Every open task whose due is past: a date-only due is late once its day is over, an instant
  // once it has passed. Listing them all keeps Today and the Tasks groups telling one story.
  // A task whose date is not fixed yet is never late: its date is a guess, not a deadline.
  const pastDue = (t: Task) => t.due !== null && !t.due_uncertain && (t.due.length === 10 ? t.due < date(0) : Date.parse(t.due) < now)
  const overdue = allTasks.filter((t) => t.state !== "proposed" && pastDue(t)).map((t) => item(t.title ?? "", t.id))
  const dueToday = ["obl_bill01", "obl_a12", "obl_den01"].map((id) => item(byId(id) ?? "", id))

  // A full day on the calendar, from the school run to football.
  const calendar = [
    item("School run", null, at(0, 8, 15)),
    item("Lecture: applied statistics", null, at(0, 9, 30)),
    item("Lunch with Inès", null, at(0, 12, 0)),
    item("Team sync", null, at(0, 14, 0)),
    item("Fysiotherapie", null, at(0, 16, 0)),
    item("Dentist", null, at(0, 17, 30)),
    item("Football training", null, at(0, 19, 30)),
  ]

  const inboxItems = [
    ...base.inbox.items,
    { id: "act_s02", preview: "Send the reply to Lotte about the drill", expires_at: soon(3), line_available: true },
    { id: "act_s03", preview: "Add 'Parent evening' to your calendar for tomorrow 19:00", expires_at: soon(52), line_available: true },
  ]
  const approvalCards: Record<string, ApprovalCardData> = { [base.approvalCard.action_id]: base.approvalCard }
  const card = (id: string, label: string, task_id: string, words: string, quoted: string, hash: string, expires: string, origin: "third_party" | "model" = "third_party") => {
    approvalCards[id] = {
      schema: 1,
      action_id: id,
      label,
      task_id,
      preview: [
        { t: "fixed", origin: null, text: words, altered: false },
        { t: "quoted", origin, text: quoted, altered: false },
      ],
      payload_hash: `sha256:${hash.repeat(32)}`,
      expires_at: expires,
    }
  }
  card("act_s02", "Send a message", "obl_a04", "Send to Lotte: ", "Ik breng de boormachine zaterdag terug.", "d4", soon(3), "model")
  card("act_s03", "Add a calendar event", "obl_a06", "Add to your calendar tomorrow 19:00: ", "Parent evening, room 2.14", "e5", soon(52))

  const confirmations: Confirmations = {
    schema: 1,
    items: [
      ...base.confirmations.items,
      {
        id: "cnf_s03",
        kind: "edit",
        confirm_with: "tap",
        asked_in: "app",
        turn_id: null,
        task_id: "obl_a02",
        preview: [
          { t: "fixed", origin: null, text: "Move the reminder for ", altered: false },
          { t: "quoted", origin: "owner", text: "the statistics assignment", altered: false },
          { t: "fixed", origin: null, text: " to tomorrow at 08:00", altered: false },
        ],
        digest: `sha256:${"f6".repeat(32)}`,
        expires_at: soon(1.5),
      },
      // Already expired: the app must neither count it nor show it.
      {
        id: "cnf_s04",
        kind: "edit",
        confirm_with: "tap",
        asked_in: "telegram",
        turn_id: null,
        task_id: null,
        preview: [{ t: "fixed", origin: null, text: "Turn off the morning briefing", altered: false }],
        digest: `sha256:${"07".repeat(32)}`,
        expires_at: soon(-2),
      },
    ],
  }

  // The server's own source phrases (`pa.memory.source_labels`), dated a few minutes before.
  const APP = "your message in the app"
  const TG = "your message in Telegram"
  const MY_WA = "your WhatsApp message"
  const THEIR_WA = "a contact's WhatsApp message"
  const THEIR_MAIL = "a contact's Gmail message"
  const from = (label: string, days: number, hour = 17) => ({ label, at: at(-days, hour, 52) })
  const note = (
    id: string,
    kind: string,
    text: string,
    source: "owner" | "derived",
    created: number,
    used: number | null,
    sources: { label: string | null; at: string | null }[] = [],
    changed: number | null = null,
  ) => ({
    id,
    kind,
    text,
    source,
    last_used_at: used === null ? null : at(-used, 10, 0),
    created_at: at(-created, 18, 0),
    updated_at: at(-(changed ?? created), 18, 0),
    language: false,
    sources,
  })
  const fact = (
    id: string,
    subject: string,
    predicate: string,
    value: string,
    seen: number,
    sources: { label: string | null; at: string | null }[],
    more: Partial<Memory["facts"][number]> = {},
  ): Memory["facts"][number] => ({
    id,
    subject,
    predicate,
    value,
    valid_from: at(-seen, 18, 0),
    valid_to: null,
    valid_label: null,
    status: "supported",
    authority: "source",
    observed_at: at(-seen, 17, 52),
    sources,
    superseded_count: 0,
    ...more,
  })
  const line = (
    id: string,
    kind: Memory["digest"][number]["kind"],
    text: string,
    days: number,
    source: { label: string | null; at: string | null },
    more: Partial<Memory["digest"][number]> = {},
  ): Memory["digest"][number] => ({
    id,
    kind,
    text,
    relation: null,
    when: null,
    with_whom: null,
    about: null,
    linked: [],
    from_owner: source.label === MY_WA,
    provider: source.label === THEIR_MAIL ? "gmail" : "whatsapp",
    recorded_at: at(-days, 21, 0),
    sources: [source],
    ...more,
  })
  const memory: Memory = {
    schema: 2,
    notes: [
      ...base.memory.notes,
      note("n10", "profile", "Studies applied statistics at university", "owner", 30, 0),
      note("n11", "profile", "Speaks Portuguese with family and Dutch at work", "owner", 28, 2, [from(APP, 28)]),
      note("n12", "profile", "Allergic to penicillin", "owner", 40, null),
      note("n13", "note", "Lotte lent the drill on the 2nd", "derived", 12, 5, [from(MY_WA, 12), from(THEIR_WA, 12, 16)]),
      note("n14", "note", "Football training is on Wednesdays at 19:30", "owner", 26, 0, [from(TG, 26)], 8),
      note("n15", "note", "The landlord prefers calls after 17:00", "derived", 21, 20, [from(THEIR_MAIL, 21)]),
      note("n16", "note", "Bike lock code is kept in the password manager, not here", "owner", 19, 9),
      note("n17", "profile", "Prefers the window seat on trains", "derived", 15, 3, [from(TG, 15)]),
      note("n18", "note", "Noor lives near Amsterdam Centraal", "derived", 3, null, [from(THEIR_WA, 3)]),
      note("n19", "note", "The gym charges its fee on the 5th", "derived", 33, 27, [from(MY_WA, 33)]),
      note("n20", "note", "Thesis supervisor answers email on Mondays", "derived", 18, 1, [from(THEIR_MAIL, 18), { label: "a source that is gone", at: null }]),
      note("n21", "profile", "Vegetarian", "owner", 45, 6, [from(APP, 45)]),
    ],
    facts: [
      ...base.memory.facts,
      fact("f4", "Alex", "preference.travel.departure_airport", "BRU", 25, [from(APP, 25)], { authority: "owner" }),
      fact("f5", "Alex", "preference.travel.max_stops", "one stop at most", 25, [from(APP, 25)], { authority: "owner", superseded_count: 2 }),
      fact("f6", "Statistics report", "deadline.due", date(1), 6, [from(THEIR_MAIL, 6)], {
        valid_from: null,
        valid_to: date(1),
      }),
      fact("f7", "Noor", "project.membership", "Thesis reading group", 9, [from(THEIR_WA, 9)]),
      fact("f8", "Alex", "style.greeting", "Short replies, no emoji", 14, [from(TG, 14)], { authority: "owner" }),
    ],
    digest: [
      ...base.memory.digest,
      line("d4", "person", "Noor", 9, from(THEIR_WA, 9), { relation: "friend", about: "Thesis reading group", linked: ["d8"] }),
      line("d5", "person", "Sam", 12, from(MY_WA, 12), { relation: "neighbour", about: "Second floor, next door" }),
      line("d6", "person", "Jonas", 29, from(MY_WA, 29), { relation: "friend" }),
      line("d13", "person", "Mara", 5, from(THEIR_MAIL, 5)),
      line("d14", "person", "Pieter", 40, from(THEIR_MAIL, 40), { relation: "colleague", about: "Dr. at the thesis office", linked: ["d15"] }),
      line("d7", "person", "Inês", 30, from(THEIR_WA, 30), { relation: "family", about: "Cousin in Porto" }),
      line("d8", "plan", "Reading group meets at the library", 2, from(THEIR_WA, 2), { when: "Thursday 19:00", with_whom: "Noor", linked: ["d4"] }),
      line("d10", "owner_fact", "Works three evenings a week at the bike shop", 16, from(MY_WA, 16)),
      line("d11", "preference", "Prefers voice notes to long messages", 7, from(THEIR_WA, 7)),
      line("d12", "plan", "Landlord visits the flat to check the boiler", 3, from(THEIR_MAIL, 3), { when: "Tuesday 10:00", with_whom: "the landlord" }),
      line("d15", "plan", "Thesis defence rehearsal", 40, from(THEIR_MAIL, 40), { when: "Last month", with_whom: "Pieter", linked: ["d14"] }),
    ],
    digest_total: base.memory.digest.length + 11,
    skills: [
      ...base.memory.skills,
      { name: "weekly-review", state: "on", learned_at: at(-9, 20, 0) },
      { name: "train-times", state: "on", learned_at: at(-3, 9, 0) },
      { name: "rent_reminder", state: "off", learned_at: at(-30, 9, 0) },
    ],
    learning: base.memory.learning,
  }

  // 24 runs over the last week, every role, one hosted and one failed today.
  const runSpec: [role: string, task: string | null, days: number, hour: number, minute: number, calls: number, seconds: number, outcome: string, provider: "local" | "anthropic"][] = [
    ["triage", null, 0, 7, 2, 1, 1.3, "completed", "local"],
    ["digest", null, 0, 7, 30, 2, 6.1, "completed", "local"],
    ["briefer", null, 0, 7, 45, 2, 8.8, "completed", "local"],
    ["specialist", "obl_a02", 0, 8, 10, 4, 21.5, "completed", "local"],
    ["triage", null, 0, 9, 40, 1, 0.9, "completed", "local"],
    ["chat", null, 0, 10, 5, 3, 12.2, "completed", "anthropic"],
    ["specialist", "obl_a05", 0, 10, 50, 6, 58, "failed", "local"],
    ["owner_facts", null, 0, 11, 15, 1, 2.4, "completed", "local"],
    ["triage", null, -1, 18, 0, 1, 1.0, "completed", "local"],
    ["chat", null, -1, 21, 12, 2, 7.5, "completed", "local"],
    ["specialist", "obl_a10", -1, 9, 3, 5, 33, "completed", "local"],
    ["digest", null, -1, 7, 30, 2, 5.9, "completed", "local"],
    ["briefer", null, -1, 7, 45, 2, 9.1, "completed", "local"],
    ["skill_learner", null, -2, 20, 10, 4, 28, "completed", "local"],
    ["triage", null, -2, 12, 0, 1, 1.2, "completed", "local"],
    ["chat", null, -2, 19, 40, 8, 120, "budget_exhausted", "local"],
    ["specialist", "obl_a03", -3, 10, 0, 3, 17, "completed", "local"],
    ["owner_facts", null, -3, 18, 30, 1, 2.0, "completed", "local"],
    ["digest", null, -4, 7, 30, 2, 6.4, "completed", "local"],
    ["briefer", null, -4, 7, 45, 2, 8.7, "completed", "local"],
    ["triage", null, -5, 8, 20, 1, 1.1, "completed", "local"],
    ["skill_learner", null, -5, 21, 0, 5, 44, "failed", "local"],
    ["chat", null, -6, 13, 0, 2, 6.6, "completed", "local"],
    ["specialist", "obl_s01", -6, 16, 0, 4, 26, "completed", "local"],
  ]
  const extraRuns = runSpec
    .map(([role, task_id, days, hour, minute, calls, seconds, outcome, provider], i) => ({
      id: `ep_s${String(i).padStart(2, "0")}`,
      role,
      task_id,
      started_at: at(days, hour, minute),
      calls_used: calls,
      calls_cap: 8,
      seconds,
      seconds_cap: 120,
      outcome,
      provider,
    }))
    // A run never starts in the future: the early hours show only what already ran.
    .filter((run) => new Date(run.started_at).getTime() <= now)
  const runs = [...base.agents.runs, ...extraRuns].sort((a, b) => b.started_at.localeCompare(a.started_at))
  const day = date(0)
  const roleCounts = new Map<string, number>()
  for (const run of runs) if (run.started_at.startsWith(day)) roleCounts.set(run.role, (roleCounts.get(run.role) ?? 0) + 1)

  // The small fixtures carry fixed clock times that the date shift can leave on the wrong side of
  // now: a read is never in the future and the next check is always still ahead.
  const pastOr = (iso: string | null) => (iso !== null && Date.parse(iso) > now ? soon(-5) : iso)
  const aheadOr = (iso: string | null) => (iso !== null && Date.parse(iso) <= now ? soon(5) : iso)
  const sources: Sources = {
    schema: 1,
    sources: [
      ...base.sources.sources.map((s) => ({ ...s, last_sync_at: pastOr(s.last_sync_at), next_due_at: aheadOr(s.next_due_at) })),
      { name: "WhatsApp", state: "ok", last_sync_at: soon(-3), next_due_at: soon(2), problem: null, fix: null },
      { name: "Outlook", state: "off", last_sync_at: null, next_due_at: null, problem: null, fix: null },
      // Watched sites (AD-42) are listed like any other source.
      { name: "Leho", state: "ok", last_sync_at: soon(-30), next_due_at: soon(15), problem: null, fix: null },
      { name: "Course portal", state: "failing", last_sync_at: soon(-1440), next_due_at: null, problem: "Signed out", fix: "Open Setup, School and other sites, and press Sign in." },
    ],
  }

  return {
    today: {
      ...base.today,
      sections: [
        { kind: "waiting", items: inboxItems.map((i) => ({ text: i.preview, task_id: null, action_id: i.id, at: null })) },
        { kind: "overdue", items: overdue },
        { kind: "due_today", items: dueToday },
        { kind: "calendar", items: calendar },
        { kind: "stale", items: ["obl_card01", "obl_a11", "obl_w03"].map((id) => item(byId(id) ?? "", id)) },
        { kind: "sources", items: [item("Gmail: sign-in expired")] },
      ],
    },
    tasks: { schema: 1, tasks: allTasks, counts },
    taskDetails: details,
    inbox: { ...base.inbox, items: inboxItems, expired: 1 },
    confirmations,
    approvalCard: base.approvalCard,
    approvalCards,
    memory,
    agents: { schema: 1, runs, roles: [...roleCounts].map(([role, runs_today]) => ({ role, runs_today })) },
    sources,
    devices: base.devices,
  }
}
