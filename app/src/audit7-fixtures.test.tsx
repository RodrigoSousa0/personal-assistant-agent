import { beforeEach, describe, expect, test } from "vitest"
import { fixtureRoute } from "@/api/fixtures"
import { resetToolHeld, toolHeld } from "@/api/fixtures/tools"
import type { ConfirmationItem, Memory, Status, TaskDetail } from "@/api/types"

// AUDIT7: the presenter's fallback (?fixtures=all) must answer plausibly and agree with itself.

const get = <T,>(path: string): T => {
  window.history.replaceState(null, "", "/?fixtures=all")
  return fixtureRoute("GET", path).body as T
}
const post = (path: string, body?: unknown): Record<string, unknown> => {
  window.history.replaceState(null, "", "/?fixtures=all")
  return fixtureRoute("POST", path, body).body as Record<string, unknown>
}
const say = (text: string): Record<string, unknown> => post("/chat/messages", { text })

beforeEach(() => resetToolHeld())

describe("AUDIT7 fixture answers", () => {
  test("denying an approval does not answer Approved.", () => {
    expect(post("/approvals/act_demo01/deny")).toMatchObject({ state: "denied", reply: "Not approved." })
    expect(post("/approvals/act_demo01")).toMatchObject({ state: "ready", reply: "Approved." })
  })

  test("the flagship trip is only Suggested: no action and nothing waiting", () => {
    const trip = get<TaskDetail>("/tasks/obl_trip01")
    expect(trip.actions).toEqual([])
    expect(trip.why.waiting_on).toEqual([])
    // Other tasks still carry the failed and unknown outcomes the other tests read.
    const outcomes = ["obl_a05", "obl_a06"].flatMap((id) => get<TaskDetail>(`/tasks/${id}`).actions.map((a) => a.outcome))
    expect(outcomes).toEqual(expect.arrayContaining(["known_not_sent", "unknown"]))
  })

  test("a held skill card is not already expired and names the skill, not its slug", () => {
    say("/skills enable bill-reminders")
    const card: ConfirmationItem = toolHeld[0]!
    const left = Date.parse(card.expires_at) - Date.now()
    expect(left).toBeGreaterThan(9 * 60_000)
    expect(left).toBeLessThanOrEqual(10 * 60_000)
    expect(JSON.stringify(card.preview)).toContain("Bill reminders")
    expect(JSON.stringify(card.preview)).not.toContain("bill-reminders")
  })

  // The router holds a refresh (held_commands.py SITES_REFRESH); its card says what it is, in the
  // words of card_parts.py, never a proposal to add a site.
  test("reading the sites again asks for a code on a card that says it reads them again", () => {
    expect(say("/sites refresh")).toMatchObject({ kind: "held" })
    expect(JSON.stringify(toolHeld.at(-1)?.preview)).toContain("Read trusted sites again soon: all trusted sites")
    expect(say("/sites refresh docs.example.org")).toMatchObject({ kind: "held" })
    const one = JSON.stringify(toolHeld.at(-1)?.preview)
    expect(one).toContain("Read trusted sites again soon: ")
    expect(one).toContain("docs.example.org")
  })

  test("source test, pause and plan answer in their own words", () => {
    expect(say("/sources test gmail")).toMatchObject({ reply: expect.stringMatching(/sign-in expired/) })
    expect(say("/sources test google_calendar")).toMatchObject({ reply: expect.stringContaining("Google Calendar") })
    expect(say("/pause conn_gmail01")).toMatchObject({ reply: expect.stringContaining("stopped reading Gmail") })
    expect(say("/plan #3f2a9c")).toMatchObject({ reply: expect.stringContaining("next step") })
  })

  test("Status counts the confirmations Today shows among the approvals waiting", () => {
    const status = get<Status>("/status")
    const inbox = get<{ items: unknown[] }>("/inbox")
    const held = get<{ items: unknown[] }>("/confirmations")
    expect(status.tasks.approvals).toBe(inbox.items.length + held.items.length)
  })

  test("Telegram's page agrees with the hub: Done on the hub means an owner is paired", () => {
    const hub = get<{ sections: { name: string; state: string }[] }>("/setup/onboarding")
    expect(hub.sections.find((s) => s.name === "telegram")?.state).toBe("done")
    expect(get<{ paired: string | null; requests: unknown[] }>("/setup/telegram/pairing")).toMatchObject({ paired: "Sample Owner", requests: [] })
  })
})

describe("AUDIT7 flagship consistency", () => {
  test("one Christmas trip: no second Porto weekend in memory", () => {
    const memory = get<Memory>("/memory")
    expect(JSON.stringify(memory)).not.toMatch(/Weekend in Porto|Porto weekend/)
    const titles = get<{ tasks: { title: string | null }[] }>("/tasks").tasks.map((t) => t.title ?? "")
    expect(titles.filter((t) => /christmas/i.test(t))).toEqual(["Christmas trip to Lisbon"])
  })

  test("the Ghent task is due in January and its next step says Track it", () => {
    const ghent = get<TaskDetail>("/tasks/obl_s01")
    expect(ghent.why.next_step).toMatch(/^Track it/)
    const due = get<{ tasks: { id: string; due: string | null }[] }>("/tasks").tasks.find((t) => t.id === "obl_s01")?.due
    expect(due?.slice(5, 7)).toBe("01")
  })

  test("memory's statistics due is the task's due", () => {
    const task = get<{ tasks: { id: string; due: string | null }[] }>("/tasks").tasks.find((t) => t.id === "obl_a02")
    const fact = get<Memory>("/memory").facts.find((f) => f.subject === "Statistics report")
    expect(fact?.value).toBe(task?.due)
    expect(fact?.valid_to).toBe(task?.due)
  })

  test("the first flight option fits the owner's remembered budget and stops", () => {
    const trip = get<TaskDetail>("/tasks/obl_trip01")
    const first = trip.preparation!.options[0]!
    const facts = get<Memory>("/memory").facts
    const budget = Number.parseFloat(facts.find((f) => f.predicate === "preference.travel.max_price")!.value!)
    expect(first.price.minor / 100).toBeLessThanOrEqual(budget)
    expect(facts.find((f) => f.predicate === "preference.travel.max_stops")?.value).toBe("one stop at most")
    expect(first.stops).toBeLessThanOrEqual(1)
  })

  test("a dismissed task's history uses the backend's reason code", () => {
    const history = get<TaskDetail>("/tasks/obl_d03").history
    expect(history.map((h) => h.reason)).toContain("owner_dismissed")
    expect(history.map((h) => h.reason)).not.toContain("dismissed")
  })

  test("the owner's own outgoing reply is shown as model text, not third party", () => {
    const card = get<{ preview: { t: string; origin: string | null }[] }>("/approvals/act_s02")
    expect(card.preview.find((p) => p.t === "quoted")?.origin).toBe("model")
    const other = get<{ preview: { t: string; origin: string | null }[] }>("/approvals/act_s03")
    expect(other.preview.find((p) => p.t === "quoted")?.origin).toBe("third_party")
  })
})
