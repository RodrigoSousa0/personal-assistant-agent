import { render, screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { agents, confirmations, fixtureRoute, inbox, approvalCard, memory, taskDetails, today, turnAnswered, turnsPage } from "@/api/fixtures"
import type { Today } from "@/api/types"
import { MemoryTimeline } from "@/components/MemoryTimeline"
import { I18nProvider } from "@/i18n"
import { skillName } from "@/lib/labels"
import { setViewport } from "@/test/environment"
import { ALL, mockApi, ok, renderApp, withFeatures } from "@/test/helpers"

// APP-5: the sample data tells one story, on one clock.

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

/** Every "24 Nov"-style date written in a preview part, as a calendar date of `year`. */
function writtenDates(text: string, year: number): string[] {
  return [...text.matchAll(/\b(\d{1,2}) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b/g)].map(
    ([, day, month]) => `${year}-${String(MONTHS.indexOf(month!) + 1).padStart(2, "0")}-${day!.padStart(2, "0")}`,
  )
}

describe("the sample data", () => {
  test("no held change or approval proposes a past date, on the fixed day or on the live clock", () => {
    const check = (held: typeof confirmations, card: typeof approvalCard, day: string) => {
      for (const part of [...held.items.flatMap((i) => i.preview), ...card.preview]) {
        for (const date of writtenDates(part.text, Number(day.slice(0, 4)))) expect(date >= day).toBe(true)
      }
    }
    check(confirmations, approvalCard, today.date)
    window.history.replaceState(null, "", "/?fixtures=all")
    const liveHeld = fixtureRoute("GET", "/confirmations").body as typeof confirmations
    const liveCard = fixtureRoute("GET", "/approvals/act_demo01").body as typeof approvalCard
    // The live clock of the screenshots: a week after the sample day.
    check(liveHeld, liveCard, "2026-12-01")
  })

  test("the chat does not say a flight is booked while the trip's booking is open", () => {
    const trip = taskDetails.obl_trip01!
    expect(trip.actions.some((a) => a.outcome === "confirmed")).toBe(false)
    for (const turn of [turnAnswered, ...turnsPage.turns]) {
      expect(turn.reply?.text ?? "").not.toMatch(/your flight leaves|is booked\b/i)
    }
  })

  test("'Steps John took today' counts the runs of that day", () => {
    const counts: Record<string, number> = {}
    for (const run of agents.runs.filter((r) => r.started_at.startsWith(today.date))) {
      counts[run.role] = (counts[run.role] ?? 0) + 1
    }
    expect(Object.fromEntries(agents.roles.map((r) => [r.role, r.runs_today]))).toEqual(counts)
  })

  test("with ?fixtures=all the digest's now, John's last tick and the approval expiries follow the real clock", () => {
    window.history.replaceState(null, "", "/?fixtures=all")
    const now = Date.now()
    const live = fixtureRoute("GET", "/today").body as Today
    expect(Math.abs(new Date(live.now).getTime() - now)).toBeLessThan(2_000)
    const status = fixtureRoute("GET", "/status").body as { runtime: { last_tick: string } }
    expect(Math.abs(new Date(status.runtime.last_tick).getTime() - (now - 30_000))).toBeLessThan(2_000)
    const box = fixtureRoute("GET", "/inbox").body as typeof inbox
    expect(new Date(box.items[0]!.expires_at).getTime()).toBeGreaterThan(now)
    // The day's runs are today's runs.
    const runs = fixtureRoute("GET", "/agents").body as typeof agents
    expect(runs.runs.filter((r) => r.started_at.startsWith(new Date(now).toISOString().slice(0, 10)))).toHaveLength(3)
  })
})

describe("plain words and the phone", () => {
  test("a skill slug reads as words", () => {
    expect(skillName("trip-preps")).toBe("Trip preps")
    expect(skillName("bill_reminders")).toBe("Bill reminders")
    expect(skillName("--")).toBe("--")
  })

  test("the phone's Today tab carries the needs-you count", async () => {
    setViewport(390)
    mockApi()
    renderApp("#/chat")
    const tabs = await screen.findByRole("navigation", { name: "Main places" })
    expect(await within(tabs).findByTestId("tab-count")).toHaveTextContent("3")
    expect(within(tabs).getByRole("link", { name: /^Today, ?3$/ })).toBeInTheDocument()
  })

  test("on a phone the task detail's heading is the task's title", async () => {
    setViewport(390)
    mockApi()
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })).toBeInTheDocument()
    expect(screen.queryByRole("heading", { name: "Task" })).toBeNull()
  })

  test("the memory timeline fits a phone and fades notes by their last use", () => {
    const now = new Date("2026-11-24T08:00:00Z").getTime()
    const { container } = render(
      <I18nProvider language="en" zone="Europe/Brussels">
        <MemoryTimeline data={memory} now={now} needle="" narrow />
      </I18nProvider>,
    )
    expect(container.querySelector("svg")?.getAttribute("viewBox")).toMatch(/^0 0 360 /)
    const glows = [...container.querySelectorAll("g[data-glow]")].map((g) => Number(g.getAttribute("data-glow")))
    // Used today (bright), used 3 days ago (bright), never used (faded): not all one strength.
    expect(new Set(glows).size).toBeGreaterThan(1)
    expect(Math.min(...glows)).toBeLessThan(1)
  })
})

describe("accessibility of held changes", () => {
  test("each held-change card is named after its change, and Yes and No are described by it", async () => {
    mockApi({ ...withFeatures(ALL), "/confirmations": ok(confirmations) })
    renderApp("#/today")
    const card = await screen.findByRole("article", { name: "Move the reminder to tomorrow at 09:00" })
    const preview = within(card).getByTestId("preview")
    for (const name of ["Yes", "No"]) {
      expect(within(card).getByRole("button", { name }).getAttribute("aria-describedby")?.split(" ")).toContain(preview.id)
    }
    // The card waiting for an answer says so in plain words.
    expect(within(card).getByText("Waiting for your yes")).toBeInTheDocument()
  })
})
