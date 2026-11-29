import { describe, expect, test } from "vitest"
import { addDays, dayFraction, dayWindow, greetingKey, localHour, zonedDate, zonedMidnight } from "@/lib/dayTime"

const zone = "Europe/Brussels"

describe("the owner's day", () => {
  test("a normal winter and summer day are 24 hours and start at local midnight", () => {
    expect(dayWindow("2026-11-24", zone).hours).toBe(24)
    expect(zonedMidnight("2026-11-24", zone).toISOString()).toBe("2026-11-23T23:00:00.000Z")
    expect(zonedMidnight("2026-07-14", zone).toISOString()).toBe("2026-07-13T22:00:00.000Z")
  })

  test("25 Oct 2026 has 25 hours and 29 Mar 2026 has 23", () => {
    const fall = dayWindow("2026-10-25", zone)
    expect(fall.hours).toBe(25)
    expect(fall.start.toISOString()).toBe("2026-10-24T22:00:00.000Z")
    expect(fall.end.toISOString()).toBe("2026-10-25T23:00:00.000Z")
    expect(dayWindow("2026-03-29", zone).hours).toBe(23)
  })

  test("12:00 in Brussels on 25 Oct 2026 is 13/25 of the day", () => {
    const fall = dayWindow("2026-10-25", zone)
    expect(dayFraction(new Date("2026-10-25T11:00:00Z"), fall)).toBeCloseTo(13 / 25, 10)
    expect(dayFraction(new Date("2026-10-24T21:59:59Z"), fall)).toBeNull()
    expect(dayFraction(new Date("2026-10-25T23:00:00Z"), fall)).toBeNull()
  })

  test("the zone's hour and date come from the zone, not from the machine", () => {
    expect(localHour(new Date("2026-11-24T21:30:00Z"), zone)).toBe(22)
    expect(localHour(new Date("2026-11-24T23:30:00Z"), zone)).toBe(0)
    expect(zonedDate(new Date("2026-11-24T23:30:00Z"), zone)).toBe("2026-11-25")
    expect(localHour(new Date("2026-11-24T21:30:00Z"), "Asia/Tokyo")).toBe(6)
  })

  test("the greeting changes at 05:00, 12:00 and 18:00", () => {
    const at = (h: number) => greetingKey(h)
    expect([4, 5, 11, 12, 17, 18, 23].map(at)).toEqual([
      "greetEvening",
      "greetMorning",
      "greetMorning",
      "greetAfternoon",
      "greetAfternoon",
      "greetEvening",
      "greetEvening",
    ])
  })

  test("adding days crosses month and year ends", () => {
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01")
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28")
  })
})
