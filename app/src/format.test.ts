import { describe, expect, test } from "vitest"
import { dueDistance, formatDay, formatDue, formatInstant, formatTime } from "@/lib/format"
import { makeT } from "@/i18n"
import type { Task, Today } from "@/api/types"
import { groupTasks } from "@/lib/today"

const zone = "Europe/Brussels"

describe("dates in the owner's zone", () => {
  test("25 Oct 2026 across the 03:00 to 02:00 change shows the right local times", () => {
    // Clocks go back at 01:00 UTC: 00:30Z is 02:30 CEST, 01:30Z is 02:30 CET (the repeated hour),
    // and 02:30Z is 03:30 CET.
    expect(formatTime("2026-10-25T00:30:00Z", zone)).toBe("02:30")
    expect(formatTime("2026-10-25T01:30:00Z", zone)).toBe("02:30")
    expect(formatTime("2026-10-25T02:30:00Z", zone)).toBe("03:30")
    expect(formatInstant("2026-10-25T01:30:00Z", zone)).toBe("Sun 25 Oct, 02:30")
  })

  test("an instant just before midnight UTC lands on the next Brussels day", () => {
    expect(formatDay("2026-11-24T23:30:00Z", zone)).toBe("Wed 25 Nov")
    expect(formatTime("2026-11-24T23:30:00Z", zone)).toBe("00:30")
    // In summer the shift is two hours.
    expect(formatDay("2026-07-14T22:30:00Z", zone)).toBe("Wed 15 Jul")
  })

  test("a date-only value never shifts a day", () => {
    expect(formatDay("2026-12-24", zone)).toBe("Thu 24 Dec")
    expect(formatDay("2026-12-24", "Pacific/Kiritimati")).toBe("Thu 24 Dec")
    const t = makeT()
    expect(
      formatDue({ due: "2026-12-24", due_is: "by", due_uncertain: false }, zone, t),
    ).toBe("by Thu 24 Dec")
  })

  test("an event on a day with no time says on that day, not at it", () => {
    const t = makeT()
    expect(formatDue({ due: "2026-12-22", due_is: "at", due_uncertain: false }, zone, t)).toBe("on Tue 22 Dec")
  })
})

describe("how far a due day is (AUDIT6)", () => {
  const t = makeT()
  const now = new Date("2026-12-09T10:00:00Z")
  const due = (value: string | null, uncertain = false) => dueDistance({ due: value, due_uncertain: uncertain }, zone, t, now)

  test("today, tomorrow and a few days ahead are said in words", () => {
    expect(due("2026-12-09")).toEqual({ text: "today", late: false })
    expect(due("2026-12-10")).toEqual({ text: "tomorrow", late: false })
    expect(due("2026-12-14")).toEqual({ text: "in 5 days", late: false })
  })

  test("a past day is late, in days", () => {
    expect(due("2026-12-08")).toEqual({ text: "1 day late", late: true })
    expect(due("2026-12-04")).toEqual({ text: "5 days late", late: true })
  })

  test("an instant counts by the owner's day, not UTC's", () => {
    // 23:30Z on the 9th is already the 10th in Brussels.
    expect(due("2026-12-09T23:30:00Z")).toEqual({ text: "tomorrow", late: false })
  })

  test("no date, an uncertain date or one more than two weeks out says nothing", () => {
    expect(due(null)).toBeNull()
    expect(due("2026-12-10", true)).toBeNull()
    expect(due("2026-12-31")).toBeNull()
  })
})

describe("Tasks groups do not trust the capped Today lists alone (AUDIT6)", () => {
  const now = new Date("2026-12-09T10:00:00Z")
  const task = (id: string, due: string | null, state = "active") =>
    ({ id, handle: id, state, kind: "other", title: id, due, due_is: "by", due_uncertain: false, prepared: false, updated_at: "2026-12-01T00:00:00Z" }) as Task

  const capped = { schema: 1, now: now.toISOString(), date: "2026-12-09", sections: [{ kind: "overdue", items: [], more: 2 }, { kind: "due_today", items: [], more: 1 }] } as unknown as Today

  test("a past-due task the capped Today list cut off is still Overdue, never Later", () => {
    const groups = groupTasks([task("old", "2026-12-06"), task("now", "2026-12-09"), task("next", "2026-12-20"), task("none", null)], capped, zone, now)
    const of = (id: string) => groups.find((g) => g.tasks.some((x) => x.id === id))?.name
    expect(of("old")).toBe("overdue")
    expect(of("now")).toBe("due_today")
    expect(of("next")).toBe("later")
    expect(of("none")).toBe("no_date")
  })

  test("an uncut Today list stays the only judge of Overdue", () => {
    const groups = groupTasks([task("old", "2026-12-06")], { ...capped, sections: [] }, zone, now)
    expect(groups[0]?.name).toBe("later")
  })
})
