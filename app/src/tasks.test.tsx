import { fireEvent, screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { taskDetails, today } from "@/api/fixtures"
import { setViewport } from "@/test/environment"
import { mockApi, ok, renderApp, withFeatures } from "@/test/helpers"

// Acceptance 5: Studio's grouped list on the tasks and the digest, with a detail panel.

const headings = () =>
  screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent?.replace(/\d+$/, "").trim())
const group = (name: string) => document.querySelector(`[data-group="${name}"]`) as HTMLElement

describe("Tasks groups", () => {
  test("groups follow the data, with empty groups hidden", async () => {
    mockApi()
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    // Decisions are made on Today only: Tasks has no approval group and no "Open in Today".
    expect(headings()).toEqual(["Suggested", "Due today", "Coming up", "No date"])
    expect(screen.queryByText("Approve moving 'Team sync' to 15:00")).toBeNull()
    expect(within(group("proposed")).getByText("Christmas trip to Lisbon")).toBeInTheDocument()
    expect(within(group("due_today")).getByText("Pay the electricity bill")).toBeInTheDocument()
    expect(
      within(group("later")).getAllByTestId("task-row").map((r) => r.querySelector("a")?.textContent),
    ).toEqual(["Hand in the project report", "Confirm the dentist time", "Group meeting, time not fixed"])
    expect(within(group("no_date")).getByText("Renew the library card")).toBeInTheDocument()
  })

  test("overdue and due today come from the ids in /today, never from the app's own clock", async () => {
    const overdue = today.sections.map((s) =>
      s.kind === "overdue" ? { ...s, items: [{ text: "x", task_id: "obl_rep01", action_id: null, at: null }] } : s,
    )
    mockApi({ "/today": ok({ ...today, sections: overdue }) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    expect(within(group("overdue")).getByText("Hand in the project report")).toBeInTheDocument()
    expect(within(group("later")).queryByText("Hand in the project report")).toBeNull()
  })

  test("a proposal is in Suggested only, whatever its due", async () => {
    const dueToday = today.sections.map((s) =>
      s.kind === "due_today" ? { ...s, items: [{ text: "x", task_id: "obl_trip01", action_id: null, at: null }] } : s,
    )
    mockApi({ "/today": ok({ ...today, sections: dueToday }) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    expect(screen.getAllByText("Christmas trip to Lisbon")).toHaveLength(1)
    expect(within(group("proposed")).getByText("Christmas trip to Lisbon")).toBeInTheDocument()
  })

  test("a row shows state badges for waiting and blocked tasks, and the handle as the only id", async () => {
    mockApi()
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const rowOf = (title: string) => screen.getByText(title).closest("li") as HTMLElement
    expect(within(rowOf("Confirm the dentist time")).getByText("Waiting for you")).toHaveClass("hy-badge")
    expect(within(rowOf("Group meeting, time not fixed")).getByText("Waiting on others")).toHaveClass("hy-badge")
    expect(within(rowOf("Renew the library card")).getByText("Blocked")).toHaveClass("hy-badge")
    expect(within(rowOf("Pay the electricity bill")).queryByText("To do")).toBeNull()
    expect(within(rowOf("Christmas trip to Lisbon")).queryByText("#3f2a9c")).toBeNull()
    // "Prepared" is said once, as the stage beside the dots, not again as a badge.
    expect(within(rowOf("Christmas trip to Lisbon")).getByText("Options ready")).toBeInTheDocument()
    expect(within(rowOf("Christmas trip to Lisbon")).queryByText("Prepared", { selector: ".hy-badge" })).toBeNull()
    expect(document.body.textContent).not.toMatch(/obl_|act_/)
  })

  test("search is case-insensitive and filters the loaded titles", async () => {
    const { calls } = mockApi()
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const before = calls.filter((c) => c.path === "/tasks").length
    fireEvent.change(screen.getByRole("searchbox", { name: "Search tasks" }), { target: { value: "LISBON" } })
    expect(screen.getByText("Christmas trip to Lisbon")).toBeInTheDocument()
    expect(screen.queryByText("Pay the electricity bill")).toBeNull()
    fireEvent.change(screen.getByRole("searchbox", { name: "Search tasks" }), { target: { value: "zzz" } })
    expect(screen.getByText("Nothing matches “zzz”")).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }))
    expect(screen.getByText("Pay the electricity bill")).toBeInTheDocument()
    expect(calls.filter((c) => c.path === "/tasks").length).toBe(before) // filtering never goes back to the server
  })

  test("the chips are All, Due today and Upcoming, and there is no Done chip", async () => {
    mockApi()
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const chips = within(screen.getByRole("group", { name: "Show" })).getAllByRole("button")
    expect(chips.map((c) => c.textContent)).toEqual(["All", "Due today", "Upcoming"])
    fireEvent.click(chips[1] as HTMLElement)
    expect(headings()).toEqual(["Due today"])
    fireEvent.click(chips[2] as HTMLElement)
    expect(headings()).toEqual(["Coming up"])
    fireEvent.click(chips[0] as HTMLElement)
    expect(headings()).toHaveLength(4)
  })
})

describe("the detail", () => {
  test("at 1280px it opens in the centre column at reading width, with a way back, not in a side rail", async () => {
    setViewport(1280)
    mockApi()
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })).toBeInTheDocument()
    const main = document.getElementById("main") as HTMLElement
    const detail = within(main).getByTestId("task-detail")
    expect(detail).toHaveClass("max-w-[680px]")
    expect(within(main).getByRole("link", { name: "Tasks" })).toHaveAttribute("href", "#/tasks")
    // The list is the page and the task its sub-page: no rail, no list beside it.
    expect(screen.queryByTestId("inspector")).toBeNull()
    expect(screen.queryByRole("complementary", { name: "Task" })).toBeNull()
    expect(screen.queryByText("Pay the electricity bill")).toBeNull()
  })

  test("at 1280px the whole row opens the task, and the back link returns to the list", async () => {
    setViewport(1280)
    mockApi()
    renderApp("#/tasks")
    const link = await screen.findByRole("link", { name: "Christmas trip to Lisbon" })
    expect(link).toHaveClass("john-row__title")
    expect(link).toHaveAttribute("href", "#/tasks/obl_trip01")
    window.location.hash = "#/tasks/obl_trip01"
    const back = await within(document.getElementById("main") as HTMLElement).findByRole("link", { name: "Tasks" })
    window.location.hash = back.getAttribute("href") as string
    expect(await screen.findByText("Pay the electricity bill")).toBeInTheDocument()
  })

  test("at 375px it is a pushed screen with a way back", async () => {
    setViewport(375)
    mockApi()
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })).toBeInTheDocument()
    expect(screen.queryByRole("complementary")).toBeNull()
    expect(screen.queryByText("Pay the electricity bill")).toBeNull()
    expect(within(document.getElementById("main") as HTMLElement).getByRole("link", { name: "Tasks" })).toHaveAttribute("href", "#/tasks")
  })

  test("the detail of a closed task has no action buttons", async () => {
    setViewport(375)
    const detail = { ...taskDetails.obl_bill01!, why: { ...taskDetails.obl_bill01!.why, state: "closed" as const } }
    mockApi({ "/tasks/obl_bill01": ok(detail) })
    renderApp("#/tasks/obl_bill01")
    await screen.findByRole("heading", { level: 1, name: "Pay the electricity bill" })
    expect(screen.queryByRole("button", { name: "Done" })).toBeNull()
  })
})

describe("rows explain themselves (AUDIT6)", () => {
  test("every task row names its stage in words beside the five dots", async () => {
    mockApi()
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const stages = screen.getAllByTestId("row-stage")
    expect(stages.length).toBe(screen.getAllByTestId("task-row").length)
    for (const stage of stages) expect(stage.textContent).toMatch(/^(Noticed|Tracking|Options ready|Done, not checked|Done and checked)$/)
  })
})

describe("one word, one meaning (AUDIT6)", () => {
  test("the filter is Upcoming, so Later names only the row's button (the group is Coming up)", async () => {
    mockApi(withFeatures(["chat", "commands"]))
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const filter = within(screen.getByRole("group", { name: "Show" }))
    expect(filter.getByRole("button", { name: "Upcoming" })).toBeInTheDocument()
    expect(filter.queryByRole("button", { name: "Later" })).toBeNull()
  })
})
