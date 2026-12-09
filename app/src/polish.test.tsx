import { render, screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { agents, confirmations, fixtureRoute, inbox, approvalCard, memory, taskDetails, today, turnAnswered, turnsPage } from "@/api/fixtures"
import type { Today } from "@/api/types"
import { MemoryTimeline } from "@/components/MemoryTimeline"
import { I18nProvider } from "@/i18n"
import { skillName } from "@/lib/labels"
import { budgetLine, fingerprint, runsToday, taskStory } from "@/lib/proof"
import { makeT } from "@/i18n"
import { setViewport } from "@/test/environment"
import { ALL, mockApi, ok, openApproval, openHeld, renderApp, withFeatures } from "@/test/helpers"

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
    // The day's runs are today's runs, and "Steps John took today" counts exactly those.
    const runs = fixtureRoute("GET", "/agents").body as typeof agents
    const day = new Date(now).toISOString().slice(0, 10)
    const todays = runs.runs.filter((r) => r.started_at.startsWith(day))
    expect(todays.length).toBeGreaterThanOrEqual(3)
    expect(runs.roles.reduce((sum, r) => sum + r.runs_today, 0)).toBe(todays.length)
    expect(todays.every((r) => new Date(r.started_at).getTime() <= now)).toBe(true)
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
      <I18nProvider zone="Europe/Brussels">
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
    await openHeld("tap")
    const card = await screen.findByRole("article", { name: "Move the reminder to tomorrow at 09:00" })
    const preview = within(card).getByTestId("preview")
    for (const name of ["Yes", "No"]) {
      expect(within(card).getByRole("button", { name }).getAttribute("aria-describedby")?.split(" ")).toContain(preview.id)
    }
    // The card waiting for an answer says so in plain words.
    expect(within(card).getByText("Waiting for your OK")).toBeInTheDocument()
  })
})

describe("the visible proof", () => {
  test("a fingerprint is the first six of the hash, with or without its algorithm", () => {
    expect(fingerprint(`sha256:${"ab12cd".padEnd(64, "0")}`)).toBe("ab12cd")
    expect(fingerprint("ab12cdef")).toBe("ab12cd")
  })

  test("every approval and held-change card shows its fingerprint", async () => {
    mockApi({ ...withFeatures(ALL), "/confirmations": ok(confirmations), "/approvals/act_demo01": ok(approvalCard) })
    renderApp("#/today")
    const card = await openApproval()
    expect(within(card).getByTestId("fingerprint")).toHaveTextContent("Change c3c3c3")
    // A held change shows one at a time, in the focus card.
    const tap = await openHeld("tap")
    expect(within(tap).getByTestId("fingerprint")).toHaveTextContent("Change a1a1a1")
    const code = await openHeld("code")
    expect(within(code).getByTestId("fingerprint")).toHaveTextContent("Change b2b2b2")
  })

  test("the budget line says the steps, the seconds and where the reply ran", () => {
    const t = makeT()
    const activity = { stage: "writing" as const, tool: null, calls_used: 3, calls_cap: 8, seconds: 13.6, since: null }
    expect(budgetLine(t, activity, "local")).toBe("3 of 8 steps · 14 s · on this computer")
    expect(budgetLine(t, activity, "anthropic")).toBe("3 of 8 steps · 14 s · on Claude")
    expect(budgetLine(t, { ...activity, calls_used: null }, undefined)).toBe("14 s")
  })

  test("one story per task, oldest first, from noticed to verified", () => {
    const story = taskStory(taskDetails.obl_rep01!)
    expect(story.map((e) => e.kind)).toEqual(["noticed", "history", "prepared", "action"])
    const trip = taskStory(taskDetails.obl_trip01!)
    const times = trip.map((e) => new Date(e.at).getTime())
    expect(times).toEqual([...times].sort((a, b) => a - b))
    expect(trip[0]).toMatchObject({ kind: "noticed", source: "Gmail", dropped: true })
    expect(trip.at(-1)).toMatchObject({ kind: "reminder", state: "pending" })
    expect(trip).toHaveLength(2 + 2 + 1 + 0 + 1) // evidence, history, preparation, no action, reminder
  })

  test("the task story runs down the five phases, oldest first, and dropped text says so once", async () => {
    // The sample trip is only Suggested (no action), so give it the two outcomes that prove nothing.
    const trip = taskDetails.obl_trip01!
    const act = (id: string, outcome: "unknown" | "known_not_sent") => ({
      id,
      label: "Add a calendar event",
      state: outcome,
      outcome,
      at: "2026-11-22T10:05:00Z",
      receipt: null,
      payload_hash: `sha256:${"a1".repeat(32)}`,
    })
    mockApi({ "/tasks/obl_trip01": ok({ ...trip, actions: [act("act_x1", "unknown"), act("act_x2", "known_not_sent")] }) })
    renderApp("#/tasks/obl_trip01")
    const story = await screen.findByTestId("task-story")
    const phases = Array.from(story.querySelectorAll<HTMLElement>("[data-phase]"))
    expect(phases.map((p) => p.dataset.phase)).toEqual(["phaseNoticed", "phaseRemembered", "phasePrepared", "phaseActed", "phaseVerified"])
    // Proven phases are on, the furthest is now; the actions that proved nothing leave Acted open.
    expect(phases.map((p) => p.dataset.state)).toEqual(["on", "on", "now", "open", "off"])
    // Under Noticed: the evidence, oldest first, the forgotten text said in a sentence.
    const quotes = within(phases[0]!).getAllByRole("blockquote")
    expect(quotes[0]).toHaveTextContent("Gmail")
    expect(within(quotes[0]!).getByText("The original text was removed after a while")).toBeInTheDocument()
    expect(quotes[1]).toHaveTextContent("vamos a Lisboa no Natal?")
    // Under Acted: each outcome in words; Verified says what would prove it.
    expect(within(phases[3]!).getByText("John couldn't confirm this went through. Check your calendar.")).toBeInTheDocument()
    expect(within(phases[3]!).getByText("Not sent")).toBeInTheDocument()
    expect(within(phases[4]!).getByText("Proven when John reads the result back from where it went.")).toBeInTheDocument()
    expect(within(story).getByText(/^Reminder on /)).toBeInTheDocument()
    expect(screen.getAllByText("The original text was removed after a while")).toHaveLength(1) // said once, where the text was
  })

  test("today's runs are counted in the owner's zone, with the hosted ones", () => {
    const now = new Date("2026-11-24T08:00:00Z")
    expect(runsToday(agents.runs, now, "Europe/Brussels")).toEqual({ runs: 3, hosted: 0 })
    const hosted = agents.runs.map((r) => (r.id === "ep_02" ? { ...r, provider: "anthropic" as const } : r))
    expect(runsToday(hosted, now, "Europe/Brussels")).toEqual({ runs: 3, hosted: 1 })
    // 23:30 UTC on the 23rd is already the 24th in Brussels.
    const late = [{ ...agents.runs[0]!, started_at: "2026-11-23T23:30:00Z" }]
    expect(runsToday(late, now, "Europe/Brussels").runs).toBe(1)
  })

  test("Activity says how many runs ran today and how many went to Claude and how many stayed here", async () => {
    mockApi()
    renderApp("#/more/agents")
    expect(await screen.findByTestId("privacy-line")).toHaveTextContent("Today: 3 runs, 0 sent to Claude, 3 on this computer")
  })
})
