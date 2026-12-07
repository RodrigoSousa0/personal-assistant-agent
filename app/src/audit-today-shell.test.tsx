import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { approvalCard, inbox, sources, tasks, today } from "@/api/fixtures"
import type { Task, Today } from "@/api/types"
import { refreshAll } from "@/api/useResource"
import { Tip } from "@/components/ui"
import { setViewport } from "@/test/environment"
import { ALL, mockApi, ok, openApproval, renderApp, withFeatures } from "@/test/helpers"

// Audit findings on Today, the shell and Tasks: each test fails if its fix is reverted.

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] })
  vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
})
afterEach(() => {
  vi.useRealTimers()
})

const none = { ...inbox, items: [] }
const sectionsOf = (patch: Record<string, Today["sections"][number]["items"]>): Today => ({
  ...today,
  sections: today.sections.map((s) => ({ ...s, items: patch[s.kind] ?? [] })),
})
const active = (list: Task[]) => ({ ...tasks, tasks: list.filter((t) => t.state !== "proposed") })
const item = (text: string, task_id: string) => ({ text, task_id, action_id: null, at: null })
const rowOf = (title: string) => screen.getByRole("link", { name: title }).closest("li") as HTMLElement

describe("Today rows", () => {
  test("an open Later menu stays with its task when a poll reorders the rows", async () => {
    let order = [item("Pay the electricity bill", "obl_bill01"), item("Hand in the project report", "obl_rep01")]
    mockApi({
      ...withFeatures(ALL),
      "/inbox": ok(none),
      "/tasks": ok(active(tasks.tasks)),
      // The first overdue item is the focus card's, so the two rows under test are both due today.
      "/today": () => ok(sectionsOf({ overdue: [item("Confirm the dentist time", "obl_den01")], due_today: order })),
    })
    renderApp("#/today")
    await screen.findByRole("link", { name: "Hand in the project report" })
    fireEvent.click(within(rowOf("Hand in the project report")).getByRole("button", { name: "Later" }))
    expect(within(rowOf("Hand in the project report")).getByRole("group", { name: "Snooze for" })).toBeInTheDocument()

    order = [order[1]!, order[0]!]
    await act(async () => refreshAll())
    await waitFor(() => {
      const links = screen.getAllByRole("link", { name: /Pay the electricity bill|Hand in the project report/ })
      expect(links[0]).toHaveTextContent("Hand in the project report")
    })
    expect(within(rowOf("Hand in the project report")).getByRole("group", { name: "Snooze for" })).toBeInTheDocument()
    expect(within(rowOf("Pay the electricity bill")).queryByRole("group", { name: "Snooze for" })).toBeNull()
  })

  test("the task in the focus card is not listed again under Overdue, so it has one Done", async () => {
    mockApi({
      ...withFeatures(ALL),
      "/inbox": ok(none),
      "/tasks": ok(active(tasks.tasks)),
      "/today": ok(sectionsOf({ overdue: [item("Pay the electricity bill", "obl_bill01")] })),
    })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(card).toHaveAttribute("data-focus", "overdue")
    expect(screen.queryByRole("heading", { name: /^Overdue/ })).toBeNull()
    expect(screen.getAllByRole("button", { name: "Done" })).toHaveLength(1)
  })

  test("task buttons point at no commands line that is not drawn", async () => {
    mockApi(withFeatures(ALL))
    renderApp("#/tasks")
    await screen.findByRole("link", { name: "Pay the electricity bill" })
    for (const button of screen.getAllByRole("button", { name: /^(Done|Later)$/ })) expect(button).not.toHaveAttribute("aria-describedby")
  })
})

describe("Today layout", () => {
  test("from 1024 to 1279px the day rail is one column when nothing went quiet", async () => {
    setViewport(1100)
    mockApi({ "/today": ok(sectionsOf({ calendar: today.sections[3]!.items })) })
    renderApp("#/today")
    expect(await screen.findByTestId("today-rail")).not.toHaveClass("lg:grid-cols-2")
  })

  test("the approval sheet closes when the window grows past phone", async () => {
    setViewport(375)
    mockApi({ ...withFeatures(ALL), "/approvals/act_demo01": ok(approvalCard) })
    renderApp("#/today")
    await openApproval()
    expect(screen.getByTestId("approval-sheet")).toBeInTheDocument()
    act(() => setViewport(1280))
    await waitFor(() => expect(screen.queryByTestId("approval-sheet")).toBeNull())
    const card = await screen.findByTestId("focus-card")
    for (const approval of screen.queryAllByTestId("approval-card")) expect(card.contains(approval)).toBe(true)
  })
})

describe("phone Today: coming up", () => {
  test("lists only the day shown, not a due on another day", async () => {
    setViewport(375)
    const tomorrow = { ...tasks.tasks[1]!, id: "obl_tmw01", title: "Call the plumber", due: "2026-11-25T09:00:00Z" }
    mockApi({ "/inbox": ok(none), "/tasks": ok({ ...tasks, tasks: [...tasks.tasks, tomorrow] }), "/sources": ok({ ...sources, sources: [] }) })
    renderApp("#/today")
    const list = await screen.findByTestId("coming-up")
    expect(within(list).getByText("Team sync")).toBeInTheDocument()
    expect(within(list).queryByText("Call the plumber")).toBeNull()
  })

  test("the clock keeps ticking with no approval open: a past start leaves the list", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] })
    vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
    setViewport(375)
    mockApi({ "/inbox": ok(none), "/sources": ok({ ...sources, sources: [] }) })
    renderApp("#/today")
    const list = await screen.findByTestId("coming-up")
    expect(within(list).getByText("Team sync")).toBeInTheDocument()
    act(() => {
      vi.setSystemTime(new Date("2026-11-24T14:00:00Z"))
      vi.advanceTimersByTime(15_000)
    })
    await waitFor(() => expect(within(screen.getByTestId("coming-up")).queryByText("Team sync")).toBeNull())
  })
})

describe("the shell", () => {
  test("the skip link moves focus to the page and stays on the place", async () => {
    mockApi()
    renderApp("#/tasks")
    await screen.findByRole("link", { name: "Pay the electricity bill" })
    fireEvent.click(screen.getByRole("link", { name: "Skip to content" }))
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(window.location.hash).toBe("#/tasks")
    expect(document.activeElement).toBe(document.getElementById("main"))
  })

  test("the desktop column starts a task at the top and gives the list back its offset", async () => {
    mockApi()
    const { container } = renderApp("#/tasks")
    await screen.findByRole("link", { name: "Pay the electricity bill" })
    const center = container.querySelector(".jc-center") as HTMLElement
    // jsdom keeps no scroll offset, so the column gets a plain one.
    let top = 0
    Object.defineProperty(center, "scrollTop", { configurable: true, get: () => top, set: (v: number) => (top = v) })
    top = 300
    fireEvent.scroll(center)

    act(() => {
      window.location.hash = "#/tasks/obl_bill01"
    })
    await waitFor(() => expect(screen.getByRole("link", { name: /Tasks/ })).toBeInTheDocument())
    await waitFor(() => expect(top).toBe(0))

    act(() => {
      window.location.hash = "#/tasks"
    })
    await screen.findByRole("searchbox", { name: "Search tasks" })
    await waitFor(() => expect(top).toBe(300))
  })
})

describe("Tasks", () => {
  test("the search and filter survive opening a task and coming back", async () => {
    mockApi()
    renderApp("#/tasks")
    fireEvent.change(await screen.findByRole("searchbox", { name: "Search tasks" }), { target: { value: "bill" } })
    fireEvent.click(screen.getByRole("link", { name: "Pay the electricity bill" }))
    await waitFor(() => expect(screen.queryByRole("searchbox", { name: "Search tasks" })).toBeNull())
    act(() => {
      window.location.hash = "#/tasks"
    })
    expect(await screen.findByRole("searchbox", { name: "Search tasks" })).toHaveValue("bill")
  })

  test("Change names the panel it controls only while it is open", async () => {
    mockApi(withFeatures(ALL))
    renderApp("#/tasks/obl_bill01")
    const change = await screen.findByRole("button", { name: "Change" })
    expect(change).not.toHaveAttribute("aria-controls")
    fireEvent.click(change)
    expect(change).toHaveAttribute("aria-controls")
  })
})

describe("Tip", () => {
  test("Escape that hides the tip is spent, so a page's own Escape waits for the next press", () => {
    render(
      <Tip label="Collapse">
        <button type="button">x</button>
      </Tip>,
    )
    const button = screen.getByRole("button", { name: "x" })
    expect(fireEvent.keyDown(button, { key: "Escape" })).toBe(false)
    expect(fireEvent.keyDown(button, { key: "Escape" })).toBe(true)
  })
})
