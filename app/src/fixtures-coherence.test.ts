import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { fixtureRoute } from "@/api/fixtures"
import type { Inbox, Sources, Status, Task, Tasks, Today, TurnsPage } from "@/api/types"
import { groupTasks } from "@/lib/today"

// AUDIT6: the `?fixtures=all` demo bundle must tell one story: times in the right order around
// now, the same counts everywhere, one real command, and a chat history that ends.

const get = <T>(path: string): T => fixtureRoute("GET", path).body as T

beforeEach(() => {
  window.history.pushState({}, "", "/?fixtures=all")
})
afterEach(() => {
  vi.useRealTimers()
  window.history.pushState({}, "", "/")
})

describe("demo bundle", () => {
  // Early morning, the fixtures' own 08:00, and late evening: the old shift broke at the edges.
  test.each(["2026-12-09T03:00:00Z", "2026-12-09T07:30:00Z", "2026-12-09T08:00:00Z", "2026-12-09T23:30:00Z"])(
    "last read is never in the future and the next check never in the past (%s)",
    (instant) => {
      vi.useFakeTimers({ toFake: ["Date"] })
      vi.setSystemTime(new Date(instant))
      const now = Date.now()
      const { sources } = get<Sources>("/sources")
      expect(sources.length).toBeGreaterThan(3)
      for (const source of sources) {
        if (source.last_sync_at !== null) expect(Date.parse(source.last_sync_at), `${source.name} last read`).toBeLessThanOrEqual(now)
        if (source.next_due_at !== null) expect(Date.parse(source.next_due_at), `${source.name} next check`).toBeGreaterThan(now)
      }
    },
  )

  test.each(["2026-12-09T03:00:00Z", "2026-12-09T08:00:00Z", "2026-12-09T23:30:00Z"])("a task whose date is not fixed is never listed as overdue (%s)", (instant) => {
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date(instant))
    const today = get<Today>("/today")
    const tasks = get<Tasks>("/tasks").tasks
    const overdue = today.sections.find((s) => s.kind === "overdue")?.items ?? []
    const uncertain = new Set(tasks.filter((t) => t.due_uncertain).map((t) => t.id))
    expect(overdue.filter((i) => i.task_id !== null && uncertain.has(i.task_id))).toEqual([])
  })

  test("the status counts are the ones Today and Tasks show", () => {
    const status = get<Status>("/status")
    const tasks = get<Tasks>("/tasks").tasks
    const inbox = get<Inbox>("/inbox")
    expect(status.tasks.open).toBe(tasks.filter((t) => t.state !== "proposed").length)
    expect(status.tasks.proposed).toBe(tasks.filter((t) => t.state === "proposed").length)
    // The approvals waiting are the inbox's plus the confirmations Today shows.
    const held = get<{ items: unknown[] }>("/confirmations")
    expect(status.tasks.approvals).toBe(inbox.items.length + held.items.length)
  })

  test("Sources and Status name the same sign-in command, and it is one the CLI has", () => {
    const gmail = get<Sources>("/sources").sources.find((s) => s.name === "Gmail")
    const command = get<Status>("/status").problems.flatMap((p) => p.fix).find((f) => f.command?.includes("google"))?.command
    expect(command).toBe("john onboard google")
    expect(gmail?.fix).toContain(command)
  })

  test("Show earlier ends: the second page says there is no more", () => {
    const first = get<TurnsPage>("/chat/turns?limit=20")
    expect(first.more).toBe(true)
    const oldest = first.turns[first.turns.length - 1]!.turn_id
    const second = get<TurnsPage>(`/chat/turns?before=${oldest}&limit=20`)
    expect(second.more).toBe(false)
    expect(second.turns.length).toBeGreaterThan(0)
    const shown = new Set(first.turns.map((t) => t.turn_id))
    for (const turn of second.turns) expect(shown.has(turn.turn_id)).toBe(false)
  })
})

describe("overdue", () => {
  test.each(["2026-12-09T03:00:00Z", "2026-12-09T23:30:00Z"])("no past-due task is grouped under Later (%s)", (instant) => {
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date(instant))
    const tasks = get<Tasks>("/tasks").tasks
    const groups = groupTasks(tasks, get<Today>("/today"))
    const later = groups.find((g) => g.name === "later")?.tasks ?? []
    const now = Date.now()
    const past = (t: Task) => t.due !== null && !t.due_uncertain && (t.due.length === 10 ? t.due < new Date(now).toISOString().slice(0, 10) : Date.parse(t.due) < now)
    expect(later.filter(past).map((t) => t.title)).toEqual([])
    const overdue = groups.find((g) => g.name === "overdue")?.tasks.map((t) => t.title) ?? []
    expect(overdue).toContain("Hand in the project report")
  })
})

describe("setup", () => {
  test("a linked source is Done in Setup", () => {
    const sources = get<Sources>("/sources").sources.map((s) => s.name)
    expect(sources).toEqual(expect.arrayContaining(["WhatsApp", "Telegram"]))
    const { sections } = get<{ sections: { name: string; state: string }[] }>("/setup/onboarding")
    for (const name of ["whatsapp", "telegram"]) expect(sections.find((s) => s.name === name)?.state).toBe("done")
  })
})
