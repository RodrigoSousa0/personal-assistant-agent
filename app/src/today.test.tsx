import { fireEvent, screen, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { approvalCard, confirmations, inbox, sources, tasks, today } from "@/api/fixtures"
import type { Task, Today } from "@/api/types"
import { ALL, mockApi, ok, renderApp, withFeatures } from "@/test/helpers"

// Acceptance 2, 3 and 4: the focus card, the day as a timeline, and "Needs you".

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] })
  vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
})
afterEach(() => {
  vi.useRealTimers()
})

const none = { ...inbox, items: [] }
const healthy = { ...sources, sources: [] }
const sectionsOf = (patch: Record<string, Today["sections"][number]["items"]>): Today => ({
  ...today,
  sections: today.sections.map((s) => ({ ...s, items: patch[s.kind] ?? [] })),
})
const noProposals = (list: Task[]) => ({ ...tasks, tasks: list.filter((t) => t.state !== "proposed") })
const needs = () => screen.getByRole("heading", { name: /^Needs you/ }).closest("section") as HTMLElement

describe("the focus card", () => {
  test("picks the approval that expires soonest, with its answer-by time and the beam", async () => {
    const soon = { id: "act_soon", preview: "Approve the soon one", expires_at: "2026-11-24T08:05:00Z", line_available: true }
    mockApi({ "/inbox": ok({ ...inbox, items: [...inbox.items, soon] }) })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(card).toHaveAttribute("data-focus", "approval")
    expect(within(card).getByText("Approve the soon one")).toBeInTheDocument()
    expect(within(card).getByTestId("answer-by")).toHaveTextContent("Answer by 09:05")
    expect(within(card).queryByTestId("focus-ring")).toBeNull()
    expect(card).toHaveClass("hy-beam")
  })

  test("else the proposal due soonest, with a day word and no ring or beam for a date-only due", async () => {
    const later = { ...tasks.tasks[0]!, id: "obl_later", title: "Plan the spring trip", due: "2027-03-01" }
    mockApi({ "/inbox": ok(none), "/tasks": ok({ ...tasks, tasks: [later, ...tasks.tasks] }) })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(card).toHaveAttribute("data-focus", "proposal")
    expect(within(card).getByText("Christmas trip to Lisbon")).toBeInTheDocument()
    expect(within(card).getByText("by Thu 24 Dec")).toBeInTheDocument()
    expect(within(card).queryByTestId("focus-ring")).toBeNull()
    expect(card).not.toHaveClass("hy-beam")
  })

  test("else the first overdue, then the first due today, then nothing", async () => {
    const overdueItem = { text: "Renew the passport", task_id: "obl_card01", action_id: null, at: null }
    mockApi({
      "/inbox": ok(none),
      "/tasks": ok(noProposals(tasks.tasks)),
      "/today": ok(sectionsOf({ overdue: [overdueItem], due_today: today.sections[1]!.items })),
    })
    const first = renderApp("#/today")
    expect(await screen.findByTestId("focus-card")).toHaveAttribute("data-focus", "overdue")
    first.unmount()

    mockApi({
      "/inbox": ok(none),
      "/tasks": ok(noProposals(tasks.tasks)),
      "/today": ok(sectionsOf({ due_today: today.sections[1]!.items })),
    })
    const second = renderApp("#/today")
    const due = await screen.findByTestId("focus-card")
    expect(due).toHaveAttribute("data-focus", "due_today")
    expect(within(due).getByText("Pay the electricity bill")).toBeInTheDocument()
    second.unmount()

    mockApi({ "/inbox": ok(none), "/tasks": ok(noProposals([])), "/today": ok(sectionsOf({})), "/sources": ok(healthy) })
    renderApp("#/today")
    const quiet = await screen.findByTestId("focus-card")
    expect(quiet).not.toHaveAttribute("data-focus")
    expect(within(quiet).getByText("Nothing needs you right now.")).toBeInTheDocument()
  })

  test("a task due at an instant says its time in words, with no ring", async () => {
    const instant = { ...tasks.tasks[1]!, id: "obl_at", title: "Call the plumber", due: "2026-11-24T09:00:00Z", due_is: "at" as const }
    mockApi({
      "/inbox": ok(none),
      "/tasks": ok({ ...tasks, tasks: [instant] }),
      "/today": ok(sectionsOf({ due_today: [{ text: "Call the plumber", task_id: "obl_at", action_id: null, at: null }] })),
    })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(within(card).queryByTestId("focus-ring")).toBeNull()
    expect(within(card).getByText(/10:00/)).toBeInTheDocument()
  })
})

describe("the day as a timeline", () => {
  test("has a mark for calendar starts, task instants and approval expiries, and none for a date-only due", async () => {
    mockApi()
    renderApp("#/today")
    const track = await screen.findByTestId("timeline")
    const marks = within(track).getAllByTestId("mark")
    const kinds = marks.map((m) => m.getAttribute("data-kind")).sort()
    // 2 calendar starts, the dentist task due at 16:30Z, the approval's expiry. The bill and the trip
    // are date-only dues and have no hour. The two calendar starts are close, so they share one dot.
    expect(kinds).toEqual(["approval", "calendar", "task"])
    expect(marks.reduce((n, m) => n + Number(m.getAttribute("data-count")), 0)).toBe(4)
  })

  test("crowded marks share one dot with +N, so a busy hour stays readable", async () => {
    const at = (hhmm: string) => ({ text: `At ${hhmm}`, task_id: null, action_id: null, at: `2026-11-24T${hhmm}:00Z` })
    mockApi({ "/today": ok(sectionsOf({ calendar: [at("09:00"), at("09:15"), at("09:30"), at("09:45"), at("15:00")] })), "/inbox": ok(none), "/tasks": ok({ ...tasks, tasks: [] }) })
    renderApp("#/today")
    const track = await screen.findByTestId("timeline")
    const marks = within(track).getAllByTestId("mark")
    expect(marks.map((m) => m.getAttribute("data-count"))).toEqual(["4", "1"])
    expect(marks[0]).toHaveTextContent("+3")
    expect(marks[1]).not.toHaveTextContent("+")
    // Every item is still said in words in the list below.
    expect(within(screen.getByRole("list", { name: "Today at a glance" })).getAllByRole("listitem")).toHaveLength(5)
    // The list is the legend: each kind word carries the same shape as its mark on the track (AUDIT6).
    const shape = (el: Element) => el.querySelector("span")?.className.split(" ").filter((c) => c.startsWith("rounded") || c.startsWith("bg-")).join(" ")
    for (const kind of screen.getAllByTestId("glance-kind")) expect(shape(kind)).toBe(shape(marks[0] as Element))
  })

  test("on 25 Oct 2026 the day has 25 hours and 12:00 in Brussels sits at 13/25 of the track", async () => {
    vi.setSystemTime(new Date("2026-10-25T08:00:00Z"))
    const day: Today = {
      ...today,
      date: "2026-10-25",
      sections: today.sections.map((s) =>
        s.kind === "calendar"
          ? { ...s, items: [{ text: "Lunch", task_id: null, action_id: null, at: "2026-10-25T11:00:00Z" }] }
          : { ...s, items: [] },
      ),
    }
    mockApi({ "/today": ok(day), "/inbox": ok(none), "/tasks": ok({ ...tasks, tasks: [] }) })
    renderApp("#/today")
    const track = await screen.findByTestId("timeline")
    expect(track).toHaveAttribute("data-hours", "25")
    const mark = within(track).getByTestId("mark")
    expect(mark.style.left).toBe("52%")
  })

  test("a spring-forward day has 23 hours", async () => {
    vi.setSystemTime(new Date("2026-03-29T08:00:00Z"))
    mockApi({ "/today": ok({ ...sectionsOf({}), date: "2026-03-29" }), "/inbox": ok(none), "/tasks": ok({ ...tasks, tasks: [] }) })
    renderApp("#/today")
    expect(await screen.findByTestId("timeline")).toHaveAttribute("data-hours", "23")
  })

  test("the same items are an accessible list, in time order", async () => {
    mockApi()
    renderApp("#/today")
    const list = await screen.findByRole("list", { name: "Today at a glance" })
    const rows = within(list).getAllByRole("listitem").map((li) => li.textContent)
    expect(rows).toHaveLength(4)
    expect(rows[0]).toMatch(/^09:14/) // the approval's expiry (08:14Z)
    expect(rows[1]).toMatch(/Team sync/)
  })
})

describe("Needs you", () => {
  test("is built from the inbox and the tasks, so a proposal in both places appears once", async () => {
    mockApi()
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    const section = needs()
    expect(within(section).getAllByText("Christmas trip to Lisbon")).toHaveLength(1)
    // The approval is the focus card, first and above "Needs you" (DESKUX, as on a phone), said
    // there once and not again as a row.
    expect(section).not.toContainElement(card)
    expect(card.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(card).getByText("Approve moving 'Team sync' to 15:00")).toBeInTheDocument()
    expect(within(section).queryByText("Approve moving 'Team sync' to 15:00")).toBeNull()
    expect(within(section).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      expect.stringContaining("Christmas trip"),
      expect.stringContaining("Gmail needs fixing"),
    ])
    // The one count, the headline, has all three: the focus card's approval, the suggestion and the
    // source, and it is the count of what "Needs you" lists.
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("3 things need you")
    expect(screen.getByRole("heading", { name: /^Needs you/ })).toHaveTextContent("Needs you3")
    expect(screen.queryByTestId("counters")).toBeNull()
  })

  test("a second approval is a one-line row that opens its decision in the same focus card", async () => {
    const later = { id: "act_later", preview: "Approve the later one", expires_at: "2026-11-24T08:40:00Z", line_available: true }
    mockApi({ "/inbox": ok({ ...inbox, items: [...inbox.items, later] }) })
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    const row = within(needs()).getByTestId("need-approval")
    // One line: the title and when to answer by, no buttons of its own besides the row itself.
    expect(row).toHaveTextContent("Approve the later one")
    expect(within(row).getByTestId("answer-by")).toHaveTextContent("Answer by 09:40")
    expect(within(row).getAllByRole("button")).toHaveLength(1)
    expect(screen.queryByRole("button", { name: /Open the approval|Review/ })).toBeNull()
    fireEvent.click(within(row).getByRole("button", { name: "Approve the later one" }))
    const card = screen.getByTestId("focus-card")
    expect(within(card).getByText("Approve the later one")).toBeInTheDocument()
    expect(card).toHaveFocus()
    // The first approval took its place as a row: each is still said once.
    expect(within(needs()).queryByText("Approve the later one")).toBeNull()
    expect(within(needs()).getByTestId("need-approval")).toHaveTextContent("Approve moving 'Team sync' to 15:00")
  })

  test("every decision appears once: Yes and No only on the focus card, the rest one-line rows", async () => {
    mockApi({ ...withFeatures(ALL), "/confirmations": ok(confirmations), "/approvals/act_demo01": ok(approvalCard) })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    await within(card).findByTestId("approval-card")
    expect(screen.getAllByTestId("approval-card")).toHaveLength(1)
    expect(screen.queryAllByTestId("confirmation-card")).toHaveLength(0)
    expect(screen.getAllByRole("button", { name: "Yes" })).toHaveLength(1)
    expect(screen.getAllByRole("button", { name: "No" })).toHaveLength(1)
    expect(within(needs()).getAllByTestId("need-held")).toHaveLength(2)
    // The headline counts what "Needs you" lists: the focus card plus each row.
    const listed = 1 + within(needs()).getAllByRole("listitem").length
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(`${listed} things need you`)
    // A held change opens in the focus card, in place of the approval, never as a second card.
    fireEvent.click(within(needs()).getByRole("button", { name: "Move the reminder to tomorrow at 09:00" }))
    expect(within(screen.getByTestId("focus-card")).getByTestId("confirmation-card")).toBeInTheDocument()
    expect(screen.queryAllByTestId("approval-card")).toHaveLength(0)
    expect(screen.getAllByRole("button", { name: "Yes" })).toHaveLength(1)
    expect(within(needs()).getAllByTestId("need-approval")).toHaveLength(1)
  })

  test("an expired approval is not counted and not shown as expiring", async () => {
    const gone = { id: "act_gone", preview: "Approve the old one", expires_at: "2026-11-24T07:50:00Z", line_available: true }
    mockApi({ "/inbox": ok({ ...inbox, items: [gone] }), "/tasks": ok(noProposals(tasks.tasks)), "/sources": ok(healthy) })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(screen.queryByText("Approve the old one")).toBeNull()
    expect(card).not.toHaveAttribute("data-focus", "approval")
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("You are all caught up")
    expect(document.title).toBe("John AI")
  })

  test("nine proposals and one approval show all ten", async () => {
    const proposals = Array.from({ length: 9 }, (_, i): Task => ({
      ...tasks.tasks[0]!,
      id: `obl_p${i}`,
      handle: `#p${i}0000`,
      title: `Suggested thing ${i}`,
    }))
    mockApi({ "/tasks": ok({ ...tasks, tasks: proposals }), "/sources": ok(healthy) })
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    // The approval is in the focus card; the nine suggestions are the rows; the count has all ten.
    expect(within(needs()).getAllByRole("listitem")).toHaveLength(9)
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("10 things need you")
  })

  test("an approval is never dropped by a long list of proposals in the digest", async () => {
    const many = Array.from({ length: 12 }, (_, i) => ({ text: `Suggested ${i}`, task_id: `obl_p${i}`, action_id: null, at: null }))
    mockApi({ "/today": ok(sectionsOf({ waiting: many })) })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(within(card).getByText("Approve moving 'Team sync' to 15:00")).toBeInTheDocument()
  })

  test("says plainly when nothing needs the owner", async () => {
    mockApi({ "/inbox": ok(none), "/tasks": ok(noProposals(tasks.tasks)), "/today": ok(sectionsOf({})), "/sources": ok(healthy) })
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    // Said once, in the focus card; no empty "Needs you" panel repeats it under the card (DESKUX).
    expect(screen.getAllByText("Nothing needs you right now.")).toHaveLength(1)
    expect(screen.queryByRole("heading", { name: /^Needs you/ })).toBeNull()
    expect(screen.queryByText("Nothing to decide.")).toBeNull()
  })

  test("names the blind spot in Needs you, one line per source that needs fixing, with no source text", async () => {
    mockApi()
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    const line = within(needs()).getByTestId("need-source")
    expect(line).toHaveTextContent("Gmail needs fixing")
    expect(within(line).getByRole("link")).toHaveAttribute("href", "#/more/sources")
    expect(line).not.toHaveTextContent("sign-in expired")
    // A source problem shows in one place: no second "John cannot see" panel.
    expect(screen.queryByRole("heading", { name: /^John cannot see/ })).toBeNull()
    expect(screen.queryByText("Gmail: sign-in expired")).toBeNull()
  })

  test("while approvals wait, the row says where to approve and has no code button", async () => {
    mockApi()
    renderApp("#/today")
    const row = await screen.findByTestId("focus-card")
    expect(within(row).getByText("Approving in the app is coming in the next update. Until then, approve it in Telegram.")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Get a code" })).toBeNull()
  })

  test("a section shows four rows, then Show N more and Show less", async () => {
    const items = Array.from({ length: 6 }, (_, i) => ({ text: `Quiet item ${i}`, task_id: null, action_id: null, at: null }))
    mockApi({ "/today": ok(sectionsOf({ stale: items })) })
    renderApp("#/today")
    const heading = await screen.findByRole("heading", { name: /^Not touched for a while/ })
    const section = heading.closest("section") as HTMLElement
    expect(within(section).getAllByRole("listitem")).toHaveLength(4)
    fireEvent.click(within(section).getByRole("button", { name: "Show 2 more" }))
    expect(within(section).getAllByRole("listitem")).toHaveLength(6)
    fireEvent.click(within(section).getByRole("button", { name: "Show less" }))
    expect(within(section).getAllByRole("listitem")).toHaveLength(4)
  })

  test("with approvals on, the focus card has Yes, No and the code step directly", async () => {
    mockApi({ ...withFeatures(ALL), "/approvals/act_demo01": ok(approvalCard) })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    const decision = await within(card).findByTestId("approval-card")
    expect(within(decision).getByRole("button", { name: "Yes" })).toBeInTheDocument()
    expect(within(decision).getByRole("button", { name: "No" })).toBeInTheDocument()
    expect(within(decision).getByRole("button", { name: "Get a code" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Open the approval/ })).toBeNull()
  })
})

describe("sections the server cut", () => {
  test("say how many more exist, and say nothing when none were cut", async () => {
    const overdueItem = { text: "Renew the passport", task_id: "obl_card01", action_id: null, at: null }
    const cut: Today = {
      ...today,
      sections: today.sections.map((s) => (s.kind === "overdue" ? { ...s, items: [overdueItem], more: 3 } : { ...s, items: [] })),
    }
    mockApi({ "/inbox": ok(none), "/today": ok(cut) })
    const first = renderApp("#/today")
    const panel = (await screen.findByRole("heading", { name: /^Overdue/ })).closest("section") as HTMLElement
    expect(within(panel).getByText("3 more not shown here.")).toBeInTheDocument()
    first.unmount()

    mockApi({ "/inbox": ok(none), "/today": ok(sectionsOf({ overdue: [overdueItem] })) })
    renderApp("#/today")
    const plain = (await screen.findByRole("heading", { name: /^Overdue/ })).closest("section") as HTMLElement
    expect(within(plain).queryByText(/more not shown/)).toBeNull()
  })
})

describe("one vocabulary and one list of the day (UX-A)", () => {
  test("a suggestion says Track this / Not needed and an overdue task Done / Later, with the old words gone", async () => {
    const overdueItem = { text: "Renew the passport", task_id: "obl_card01", action_id: null, at: null }
    mockApi({ ...withFeatures(["commands"]), "/inbox": ok(none), "/today": ok(sectionsOf({ overdue: [overdueItem] })) })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(card).toHaveAttribute("data-focus", "proposal")
    expect(within(card).getByRole("button", { name: "Track this" })).toBeInTheDocument()
    expect(within(card).getByRole("button", { name: "Not needed" })).toBeInTheDocument()
    const overdue = (await screen.findByRole("heading", { name: /^Overdue/ })).closest("section") as HTMLElement
    expect(within(overdue).getByRole("button", { name: "Done" })).toBeInTheDocument()
    expect(within(overdue).getByRole("button", { name: "Later" })).toBeInTheDocument()
    for (const name of ["Accept", "Dismiss", "Mark done", "Snooze"]) expect(screen.queryByRole("button", { name })).toBeNull()
  })

  test("the rail lists the appointments once: no Calendar card beside the timeline's list", async () => {
    mockApi()
    renderApp("#/today")
    await screen.findByTestId("timeline")
    expect(screen.queryByRole("heading", { name: /^Calendar/ })).toBeNull()
    expect(screen.getAllByText("Team sync")).toHaveLength(1)
  })

  test("a desktop has no Read aloud or Ask John in Today's column", async () => {
    mockApi()
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(screen.queryByRole("button", { name: "Ask John" })).toBeNull()
    const column = card.closest(".hy-stack") as HTMLElement
    expect(within(column).queryByRole("button", { name: /Read aloud/ })).toBeNull()
  })
})
