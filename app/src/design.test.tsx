import { screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { confirmations, fixtureRoute, me } from "@/api/fixtures"
import type { Agents, Confirmations, Inbox, Memory, Sources, TaskDetail, Tasks } from "@/api/types"
import { makeT } from "@/i18n"
import { whereRan } from "@/lib/proof"
import { ALL, mockApi, ok, openHeld, renderApp, withFeatures } from "@/test/helpers"

// APP-6: the follow-through thread as the task's story, the network page, the phone's wording,
// and the rich sample data the screens are reviewed with.

describe("the task's story down the thread", () => {
  test("a task with a checked receipt lights all five phases, and the last one is now", async () => {
    mockApi()
    renderApp("#/tasks/obl_rep01")
    const story = await screen.findByTestId("task-story")
    const states = Array.from(story.querySelectorAll<HTMLElement>("[data-phase]")).map((p) => p.dataset.state)
    expect(states).toEqual(["on", "on", "on", "on", "now"])
    const verified = story.querySelector<HTMLElement>('[data-phase="phaseVerified"]')!
    expect(within(verified).getByText("read back from Google Calendar")).toBeInTheDocument()
    // The header thread names the phase in words beside the stations. The task is still open, so
    // the caption claims John's step, not the task ("the booking stays with you").
    expect(screen.getByTestId("follow-through")).toHaveTextContent("John's step is done and checked")
    expect(screen.getByTestId("follow-through")).not.toHaveTextContent("Done and checked")
  })

  test("a phase nothing proves says what would, instead of an empty heading", async () => {
    mockApi()
    renderApp("#/tasks/obl_bill01")
    const story = await screen.findByTestId("task-story")
    const prepared = story.querySelector<HTMLElement>('[data-phase="phasePrepared"]')!
    expect(prepared.dataset.state).toBe("off")
    expect(within(prepared).getByText("John has not prepared a next step yet.")).toBeInTheDocument()
    expect(within(story.querySelector<HTMLElement>('[data-phase="phaseActed"]')!).getByText("Nothing has gone out for this task yet.")).toBeInTheDocument()
  })

  test("the next step is set apart under the title, before the actions", async () => {
    mockApi()
    renderApp("#/tasks/obl_trip01")
    const next = await screen.findByRole("region", { name: "Next step" })
    expect(next).toHaveTextContent("Look at the three flights John found and book the one you like yourself.")
  })
})

describe("a held change", () => {
  test("its change is the headline, with the fingerprint as small print", async () => {
    mockApi({ ...withFeatures(ALL), "/confirmations": ok(confirmations) })
    renderApp("#/today")
    const card = await openHeld("tap")
    expect(within(card).queryByText("Make this change?")).toBeNull()
    expect(within(card).getByTestId("preview")).toHaveTextContent("Move the reminder to tomorrow at 09:00")
    expect(within(card).getByTestId("fingerprint")).toHaveTextContent("Change a1a1a1")
  })
})

describe("your phone, your network", () => {
  test("Devices says how pairing works, in words, and keeps the plain-HTTP limit in full", async () => {
    mockApi()
    renderApp("#/more/devices")
    const network = await screen.findByTestId("network")
    expect(within(network).getByRole("heading", { name: "Your phone, your network" })).toBeInTheDocument()
    for (const fact of [
      "Pairs once, with a code shown on this screen",
      "No cloud in between: the phone talks only to this computer",
      "Every change the phone makes is signed by that phone",
    ]) {
      expect(within(network).getByText(fact)).toBeInTheDocument()
    }
    expect(within(network).getByText(/plain HTTP/)).toHaveTextContent(/pair only on a network you trust/)
  })
})

describe("on a paired phone", () => {
  test("where John runs is 'your computer', not 'this computer'", async () => {
    const t = makeT()
    expect(whereRan(t, "local")).toBe("on this computer")
    expect(whereRan(t, "local", true)).toBe("on your computer")
    expect(whereRan(t, "anthropic", true)).toBe("on Claude")
    mockApi({ "/me": ok({ ...me, origin: "lan" }) })
    renderApp("#/today")
    expect(await screen.findByTestId("run-state")).toHaveTextContent("on your computer")
  })
})

describe("the rich sample data (?fixtures=all)", () => {
  const get = <T,>(path: string): T => {
    window.history.replaceState(null, "", "/?fixtures=all")
    return fixtureRoute("GET", path).body as T
  }

  test("tasks in every open state and every kind, two languages, long and short titles", () => {
    const tasks = get<Tasks>("/tasks").tasks
    expect(tasks.length).toBeGreaterThanOrEqual(25)
    expect(tasks.length).toBeLessThanOrEqual(40)
    expect(new Set(tasks.map((t) => t.state))).toEqual(new Set(["proposed", "active", "waiting_user", "waiting_external", "blocked"]))
    expect(new Set(tasks.map((t) => t.kind))).toEqual(new Set(["travel", "bill", "deadline", "meeting", "other"]))
    expect(tasks.some((t) => (t.title ?? "").length > 80)).toBe(true)
    expect(tasks.some((t) => /Antwoord|herstelling|promotor/.test(t.title ?? ""))).toBe(true)
    // Every listed task opens.
    for (const t of tasks) expect(get<TaskDetail>(`/tasks/${t.id}`).why.id).toBe(t.id)
  })

  test("details cover every outcome, receipts, forgotten text, and done and dismissed tasks", () => {
    const ids = ["obl_a01", "obl_a03", "obl_a05", "obl_a06", "obl_d01", "obl_d03"]
    const details = ids.map((id) => get<TaskDetail>(`/tasks/${id}`))
    const outcomes = new Set(details.flatMap((d) => d.actions.map((a) => a.outcome)))
    expect(outcomes).toEqual(new Set(["confirmed", "known_not_sent", "unknown"]))
    expect(details.some((d) => d.actions.some((a) => a.receipt !== null))).toBe(true)
    expect(details.some((d) => d.evidence.some((e) => e.dropped))).toBe(true)
    expect(details.map((d) => d.why.state)).toContain("closed")
    expect(details.map((d) => d.why.state)).toContain("cancelled")
  })

  test("approvals and held changes include one about to expire and one already expired", () => {
    const now = Date.now()
    const inbox = get<Inbox>("/inbox")
    expect(inbox.items.length).toBeGreaterThanOrEqual(3)
    expect(inbox.items.some((i) => new Date(i.expires_at).getTime() - now < 5 * 60_000)).toBe(true)
    for (const item of inbox.items) expect(fixtureRoute("GET", `/approvals/${item.id}`).status).toBe(200)
    const held = get<Confirmations>("/confirmations").items
    expect(held.some((i) => new Date(i.expires_at).getTime() < now)).toBe(true)
    expect(held.some((i) => new Date(i.expires_at).getTime() - now < 2 * 60_000 && new Date(i.expires_at).getTime() > now)).toBe(true)
  })

  test("memory, runs and sources are at a realistic size, with a hosted and a failed run", () => {
    const memory = get<Memory>("/memory")
    expect(memory.notes.length).toBeGreaterThanOrEqual(12)
    expect(memory.skills.length).toBeGreaterThanOrEqual(4)
    const runs = get<Agents>("/agents").runs
    expect(runs.length).toBeGreaterThanOrEqual(20)
    expect(runs.some((r) => r.provider === "anthropic")).toBe(true)
    expect(runs.some((r) => r.outcome === "failed")).toBe(true)
    const states = new Set(get<Sources>("/sources").sources.map((s) => s.state))
    expect(states.has("failing") && states.has("paused")).toBe(true)
  })
})
