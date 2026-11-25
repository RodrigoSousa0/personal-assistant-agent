import { fireEvent, screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { memory, sources, taskDetails, tasks, today } from "@/api/fixtures"
import { mockApi, ok, renderApp } from "@/test/helpers"

// Acceptance 1: each screen renders from its fixture with the headings and words of the design.

describe("Today", () => {
  test("shows who has to act, in order, under plain headings", async () => {
    mockApi()
    renderApp("#/today")
    // One approval waiting plus one task John suggested.
    expect(await screen.findByRole("heading", { level: 1, name: "2 things need you" })).toBeInTheDocument()
    const headings = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)
    expect(headings).toEqual(["Needs you", "Due today", "Calendar", "Quiet for a while", "Sources"])
    expect(screen.getByText("Approve moving 'Team sync' to 15:00")).toBeInTheDocument()
    expect(screen.getByText("Christmas trip to Lisbon")).toBeInTheDocument()
    expect(screen.getByText("Pay the electricity bill")).toBeInTheDocument()
    // A source problem names what John cannot see (07-assistant rule 5).
    expect(screen.getByText("Gmail: sign-in expired")).toBeInTheDocument()
    expect(screen.getByText(/John cannot see new items from this source/)).toBeInTheDocument()
    // The calendar shows the owner's zone (14:00 UTC is 15:00 in Brussels in November).
    expect(screen.getByText("15:00")).toBeInTheDocument()
  })

  test("says plainly that nothing needs the owner", async () => {
    const quiet = { ...today, sections: today.sections.map((s) => ({ ...s, items: [] })) }
    mockApi({ "/today": ok(quiet), "/tasks": ok({ ...tasks, tasks: [] }) })
    renderApp("#/today")
    expect(await screen.findByText("Nothing needs you right now.")).toBeInTheDocument()
  })
})

describe("Tasks", () => {
  test("groups tasks by state and hides empty groups", async () => {
    mockApi({ "/tasks": ok({ ...tasks, tasks: tasks.tasks.filter((t) => t.state !== "blocked") }) })
    renderApp("#/tasks")
    await screen.findByRole("heading", { level: 1, name: "Tasks" })
    const headings = (await screen.findAllByRole("heading", { level: 2 })).map((h) => h.textContent)
    expect(headings).toEqual(["Suggested", "To do", "Waiting for you", "Waiting on others"])
  })

  test("each card shows title, due, handle, kind and Prepared", async () => {
    mockApi()
    renderApp("#/tasks")
    const card = (await screen.findByText("Christmas trip to Lisbon")).closest("a")
    expect(card).not.toBeNull()
    const inCard = within(card as HTMLElement)
    expect(inCard.getByText("by Thu 24 Dec")).toBeInTheDocument()
    expect(inCard.getByText("#3f2a9c")).toHaveClass("font-mono")
    expect(inCard.getByText("Trip")).toBeInTheDocument()
    expect(inCard.getByText("Prepared")).toBeInTheDocument()
    const uncertain = (await screen.findByText("Group meeting, time not fixed")).closest("a") as HTMLElement
    expect(within(uncertain).getByText("date not certain")).toBeInTheDocument()
    const timed = (await screen.findByText("Confirm the dentist time")).closest("a") as HTMLElement
    expect(within(timed).getByText(/^at /)).toBeInTheDocument()
  })

  test("a state with no tasks has no heading", async () => {
    mockApi({ "/tasks": ok({ ...tasks, tasks: tasks.tasks.filter((t) => t.state === "active") }) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    expect(screen.queryByRole("heading", { name: "Waiting for you" })).toBeNull()
  })
})

describe("Task detail", () => {
  test("shows why, history, reminders, preparation and receipts in words", async () => {
    mockApi()
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("heading", { level: 2, name: "Christmas trip to Lisbon" })).toBeInTheDocument()
    // Evidence is a quote with its source and time read; a dropped text says so.
    const quote = screen.getByText(/vamos a Lisboa no Natal\?/).closest("blockquote") as HTMLElement
    expect(quote).toHaveClass("hy-evidence")
    expect(within(quote).getByText(/WhatsApp, Family/)).toBeInTheDocument()
    expect(screen.getByText("The original text was removed after a while")).toBeInTheDocument()
    // History as a timeline, reminders, John's preparation.
    expect(screen.getByText("John noticed it")).toBeInTheDocument()
    expect(screen.getByText("More evidence added")).toBeInTheDocument()
    expect(screen.getByText("Planned")).toBeInTheDocument()
    expect(screen.getByText("Three flights found; the cheapest leaves 23 Dec 18:40.")).toBeInTheDocument()
    // Outcomes in words, and no retry control anywhere.
    expect(screen.getByText("Not sent")).toBeInTheDocument()
    expect(screen.getByText("Unknown — check it yourself")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /retry|try again|resend/i })).toBeNull()
    // The handle is the only identifier on screen.
    expect(screen.getAllByText("#3f2a9c").length).toBeGreaterThan(0)
    expect(document.body.textContent).not.toMatch(/obl_|act_/)
  })

  test("a confirmed receipt reads 'Done and checked' with its read-back", async () => {
    mockApi()
    renderApp("#/tasks/obl_rep01")
    expect(await screen.findByText("Done and checked")).toBeInTheDocument()
    expect(screen.getByText("read back from Google Calendar")).toBeInTheDocument()
  })

  test("the four actions are disabled and point at the next update", async () => {
    mockApi()
    renderApp("#/tasks/obl_trip01")
    for (const name of ["Accept", "Dismiss", "Done", "Snooze"]) {
      const button = await screen.findByRole("button", { name })
      expect(button).toBeDisabled()
      expect(button).toHaveAccessibleDescription("Coming in the next update; use Telegram or the terminal for now")
    }
  })

  test("the phase strip lights only phases John has data for", async () => {
    mockApi()
    const first = renderApp("#/tasks/obl_trip01")
    // Unknown counts as acted (it may have gone out); not sent does not; nothing is confirmed.
    const trip = await screen.findByRole("img", { name: /^Progress:/ })
    expect(trip.getAttribute("aria-label")).toBe("Progress: Noticed, Remembered, Prepared, Acted")
    first.unmount()

    mockApi()
    const second = renderApp("#/tasks/obl_rep01")
    const full = await screen.findByRole("img", { name: /^Progress:/ })
    expect(full.getAttribute("aria-label")).toBe(
      "Progress: Noticed, Remembered, Prepared, Acted, Verified",
    )
    expect(full.querySelectorAll(".is-now")).toHaveLength(1)
    second.unmount()

    // A task with evidence and history but no preparation or action stops at Remembered.
    mockApi()
    renderApp("#/tasks/obl_bill01")
    const partial = await screen.findByRole("img", { name: /^Progress:/ })
    expect(partial.getAttribute("aria-label")).toBe("Progress: Noticed, Remembered")
    expect(partial.querySelectorAll(".is-on, .is-now")).toHaveLength(2)

  })

  test("a task that does not exist is said so, without a retry loop", async () => {
    mockApi()
    renderApp("#/tasks/obl_missing")
    expect(await screen.findByText("That could not be found")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull()
  })

  test("detail fixtures stay in step with the task list", () => {
    for (const task of tasks.tasks) expect(taskDetails[task.id]?.handle).toBe(task.handle)
  })
})

describe("Memory", () => {
  test("shows sections, provenance, pin marks and the message count", async () => {
    mockApi()
    renderApp("#/memory")
    const headings = (await screen.findAllByRole("heading", { level: 2 })).map((h) => h.textContent)
    expect(headings).toEqual(["About you", "Things to remember", "Skills John learned", "Also remembered"])
    expect(screen.getByText("Lives in Kortrijk")).toBeInTheDocument()
    expect(screen.getAllByText("You said").length).toBe(2)
    expect(screen.getAllByText("John noted").length).toBe(2)
    expect(screen.getByText("Pinned")).toBeInTheDocument()
    expect(screen.getAllByText("Not used yet", { selector: "span" }).length).toBe(2)
    expect(screen.getByText("John has read 214 messages in this chat")).toBeInTheDocument()
    for (const button of screen.getAllByRole("button", { name: /^(Pin|Forget)$/ })) {
      expect(button).toBeDisabled()
    }
  })

  test("search filters on the client and offers to clear", async () => {
    const { fetchMock } = mockApi()
    renderApp("#/memory")
    const box = await screen.findByRole("searchbox", { name: "Search what John knows" })
    const before = fetchMock.mock.calls.length
    fireEvent.change(box, { target: { value: "kortrijk" } })
    expect(screen.getByText("Lives in Kortrijk")).toBeInTheDocument()
    expect(screen.queryByText("Prefers morning flights")).toBeNull()
    fireEvent.change(box, { target: { value: "zzz" } })
    expect(screen.getByText("Nothing matches “zzz”")).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }))
    expect(screen.getByText("Prefers morning flights")).toBeInTheDocument()
    // Filtering never goes back to the server.
    expect(fetchMock.mock.calls.length).toBe(before)
    expect(memory.notes.length).toBeGreaterThan(0)
  })
})

describe("Chat", () => {
  test("has the layout and composer, with sending switched off", async () => {
    mockApi()
    renderApp("#/chat")
    expect(await screen.findByRole("heading", { level: 1, name: "Chat" })).toBeInTheDocument()
    expect(screen.getByRole("textbox", { name: "Message John" })).toBeDisabled()
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
    expect(
      screen.getByText("Chat in the app arrives in the next update; message John on Telegram meanwhile."),
    ).toBeInTheDocument()
  })
})

describe("More", () => {
  test("lists the four places inside More", async () => {
    mockApi()
    renderApp("#/more")
    const nav = await screen.findByRole("navigation", { name: "More" })
    expect(within(nav).getAllByRole("link").map((a) => a.textContent)).toEqual([
      "SourcesWhat John can read, and what to fix",
      "What John didEvery step John took, and how it went",
      "SettingsTheme and signing out",
      "AboutVersion and build",
    ])
  })

  test("Sources shows state in words and the fix", async () => {
    mockApi()
    renderApp("#/more/sources")
    expect(await screen.findByText("1 of 3 are working")).toBeInTheDocument()
    expect(screen.getByText("Working")).toBeInTheDocument()
    expect(screen.getByText("Needs fixing")).toBeInTheDocument()
    expect(screen.getByText("Paused")).toBeInTheDocument()
    expect(screen.getByText(sources.sources[1]?.fix ?? "")).toBeInTheDocument()
    expect(screen.getByText("1 source needs fixing. John cannot see new items from this source until it is fixed.")).toBeInTheDocument()
  })

  test("What John did lists runs in plain words", async () => {
    mockApi()
    renderApp("#/more/agents")
    await screen.findByRole("link", { name: "Open the task" })
    // Today's counts and the runs list use the same plain role names.
    for (const name of [
      "Read a new message",
      "Summarised a chat",
      "Prepared a task",
      "Answered you",
      "Wrote your briefing",
      "Noted something you said",
      "Learned a skill",
    ]) {
      expect(screen.getAllByText(name).length).toBeGreaterThan(0)
    }
    expect(screen.getByText(/3 of 8 steps · 14 s · on this computer/)).toBeInTheDocument()
    expect(screen.getByText(/8 of 8 steps · 120 s · on Claude/)).toBeInTheDocument()
    expect(screen.getByText("Ran out of steps")).toBeInTheDocument()
    expect(screen.getAllByText("Finished").length).toBeGreaterThan(0)
    const link = screen.getByRole("link", { name: "Open the task" })
    expect(link).toHaveAttribute("href", "#/tasks/obl_trip01")
    expect(document.body.textContent).not.toMatch(/\bep_|specialist|owner_facts/)
  })

  test("Settings changes theme and solid surfaces and remembers them", async () => {
    mockApi()
    renderApp("#/more/settings")
    await screen.findByRole("heading", { level: 1, name: "Settings" })
    fireEvent.click(screen.getByRole("button", { name: "Day" }))
    expect(document.documentElement.dataset.theme).toBe("day")
    expect(window.localStorage.getItem("john.theme")).toBe("day")
    const solid = screen.getByRole("switch", { name: "Solid surfaces" })
    expect(solid).toHaveAttribute("aria-checked", "false")
    fireEvent.click(solid)
    expect(document.documentElement.dataset.glassTier).toBe("solid")
    expect(solid).toHaveAttribute("aria-checked", "true")
  })

  test("Settings signs out with DELETE /session", async () => {
    const { calls } = mockApi()
    renderApp("#/more/settings")
    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }))
    expect(await screen.findByText("john app")).toBeInTheDocument()
    expect(calls.filter((c) => c.method === "DELETE")).toEqual([{ method: "DELETE", path: "/session", body: undefined }])
  })

  test("About shows version and build from /me", async () => {
    mockApi()
    renderApp("#/more/about")
    expect(await screen.findByText("c3c559e94f4a")).toBeInTheDocument()
    expect(screen.getByText("1.1.0")).toBeInTheDocument()
    expect(screen.getByText("John is running")).toBeInTheDocument()
    expect(screen.getByText("on this computer")).toBeInTheDocument()
  })
})
