import { describe, expect, test } from "vitest"
import { formatDay, formatDue, formatInstant, formatTime } from "@/lib/format"
import { makeT } from "@/i18n"

const zone = "Europe/Brussels"

describe("dates in the owner's zone", () => {
  test("25 Oct 2026 across the 03:00 to 02:00 change shows the right local times", () => {
    // Clocks go back at 01:00 UTC: 00:30Z is 02:30 CEST, 01:30Z is 02:30 CET (the repeated hour),
    // and 02:30Z is 03:30 CET.
    expect(formatTime("2026-10-25T00:30:00Z", zone, "en")).toBe("02:30")
    expect(formatTime("2026-10-25T01:30:00Z", zone, "en")).toBe("02:30")
    expect(formatTime("2026-10-25T02:30:00Z", zone, "en")).toBe("03:30")
    expect(formatInstant("2026-10-25T01:30:00Z", zone, "en")).toBe("Sun 25 Oct, 02:30")
  })

  test("an instant just before midnight UTC lands on the next Brussels day", () => {
    expect(formatDay("2026-11-24T23:30:00Z", zone, "en")).toBe("Wed 25 Nov")
    expect(formatTime("2026-11-24T23:30:00Z", zone, "en")).toBe("00:30")
    // In summer the shift is two hours.
    expect(formatDay("2026-07-14T22:30:00Z", zone, "en")).toBe("Wed 15 Jul")
  })

  test("a date-only value never shifts a day, in English or Portuguese", () => {
    expect(formatDay("2026-12-24", zone, "en")).toBe("Thu 24 Dec")
    expect(formatDay("2026-12-24", "Pacific/Kiritimati", "en")).toBe("Thu 24 Dec")
    expect(formatDay("2026-12-24", zone, "pt")).toContain("24/12")
    const t = makeT("en")
    expect(
      formatDue({ due: "2026-12-24", due_is: "by", due_uncertain: false }, zone, "en", t),
    ).toBe("by Thu 24 Dec")
  })
})
