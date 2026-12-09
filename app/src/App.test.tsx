import { fireEvent, screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { memory, sources, taskDetails, tasks } from "@/api/fixtures"
import { setViewport } from "@/test/environment"
import { mockApi, renderApp, showMemoryList, withFeatures } from "@/test/helpers"

// APP-2 acceptance 1 still holds for the task detail, Memory and the More pages. Today, Tasks, Chat
// and the More index are covered by today.test, tasks.test, chat.test and more.test.

describe("Task detail", () => {
  test("shows why, history, reminders, preparation and receipts in words", async () => {
    mockApi()
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })).toBeInTheDocument()
    // Evidence is a quote with its source and time read; a dropped text says so.
    const quote = screen.getByText(/vamos a Lisboa no Natal\?/).closest("blockquote") as HTMLElement
    expect(quote).toHaveClass("hy-evidence")
    expect(within(quote).getByText(/WhatsApp, Family/)).toBeInTheDocument()
    expect(screen.getByText("The original text was removed after a while")).toBeInTheDocument()
    // History as a timeline, reminders, John's preparation.
    expect(screen.getByText("John noticed it")).toBeInTheDocument()
    expect(screen.getByText("More evidence added")).toBeInTheDocument()
    // One story, oldest first, with the reminder in it.
    expect(within(screen.getByTestId("task-story")).getByText(/^Reminder on /)).toBeInTheDocument()
    // What John prepared is shown beside the next step that points at it (D17), and in the story.
    expect(within(screen.getByTestId("next-prepared")).getByText(/1\. Brussels to Lisbon, 22 Dec 21:05/)).toBeInTheDocument()
    expect(within(screen.getByTestId("task-story")).getByText(/Three flights found, nothing booked/)).toBeInTheDocument()
    // Outcomes in words, and no retry control anywhere.
    expect(screen.getAllByText("Not sent").length).toBeGreaterThan(0)
    expect(screen.getAllByText("John couldn't confirm this went through. Check your calendar.").length).toBeGreaterThan(0)
    expect(screen.queryByRole("button", { name: /retry|try again|resend/i })).toBeNull()
    // No identifier on screen: the hash handle is shown only inside a command line.
    expect(screen.queryByText("#3f2a9c")).toBeNull()
    expect(document.body.textContent).not.toMatch(/obl_|act_/)
  })

  test("a confirmed receipt reads 'Done and checked' with its read-back", async () => {
    mockApi()
    renderApp("#/tasks/obl_rep01")
    // In the receipt and again as the story's last step.
    expect((await screen.findAllByText("Done and checked")).length).toBeGreaterThan(0)
    expect(screen.getByText("read back from Google Calendar")).toBeInTheDocument()
  })

  test("a suggestion offers Accept and Dismiss, other tasks Done and Snooze; while the route waits none is drawn", async () => {
    setViewport(375) // one detail on screen, so each button is found once
    mockApi()
    const first = renderApp("#/tasks/obl_trip01")
    expect((await screen.findAllByText("Some buttons are coming in the next update.")).length).toBeGreaterThan(0)
    for (const name of ["Track this", "Not needed", "Done"]) expect(screen.queryByRole("button", { name })).toBeNull()
    first.unmount()
    mockApi(withFeatures(["chat", "commands"]))
    const second = renderApp("#/tasks/obl_trip01")
    for (const name of ["Track this", "Not needed"]) expect(await screen.findByRole("button", { name })).toBeEnabled()
    expect(screen.queryByRole("button", { name: "Done" })).toBeNull()
    second.unmount()
    mockApi(withFeatures(["chat", "commands"]))
    renderApp("#/tasks/obl_bill01")
    for (const name of ["Done", "Later"]) expect(await screen.findByRole("button", { name })).toBeEnabled()
    expect(screen.queryByRole("button", { name: "Yes" })).toBeNull()
  })

  test("the phase strip lights only phases John has data for", async () => {
    mockApi()
    const first = renderApp("#/tasks/obl_trip01")
    // Only a confirmed action is acted: the unknown and the not-sent ones prove nothing went out.
    const trip = await screen.findByRole("img", { name: /^Progress:/ })
    expect(trip.getAttribute("aria-label")).toBe("Progress: Noticed, Remembered, Prepared")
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
  test("shows the seven sections, one provenance mark per note and real facts", async () => {
    mockApi()
    renderApp("#/memory")
    await showMemoryList()
    // The digest panels carry their count after the title, as Today's panels do.
    const headings = (await screen.findAllByRole("heading", { level: 2 })).map((h) => h.textContent?.replace(/\d+$/, ""))
    expect(headings).toEqual(["About you", "Things to remember", "People", "Plans", "Other things John noted", "Facts John keeps", "Skills John learned"])
    expect(screen.getByText("Lives in Kortrijk")).toBeInTheDocument()
    expect(screen.getAllByText("Kept by you", { selector: ".hy-badge" }).length).toBe(2)
    expect(screen.getAllByText("John may forget this", { selector: ".hy-badge" }).length).toBe(2)
    expect(screen.queryByText("Pinned")).toBeNull()
    expect(screen.getAllByText("Not used yet", { selector: "span" }).length).toBe(2)
    // The "read N messages in this chat" line belongs where a chat is in view, not here.
    expect(screen.queryByText(/messages in this chat/)).toBeNull()
    expect(screen.getByText("Trip preps")).toBeInTheDocument()
    expect(screen.getByText("Flight budget: 120.00 EUR")).toBeInTheDocument()
    expect(screen.getByText("Dinner at Mum's on Sunday")).toBeInTheDocument()
  })

  test("search filters on the client and offers to clear", async () => {
    const { fetchMock } = mockApi()
    renderApp("#/memory")
    await showMemoryList()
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

describe("More", () => {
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
    await screen.findAllByRole("link", { name: /^Open the task: / })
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
    // Steps and seconds are said once, by their meters, not again in the line above them.
    expect(screen.getAllByRole("meter", { name: "steps: 3 of 8" }).length).toBeGreaterThan(0)
    expect(screen.queryByText(/3 of 8 steps/)).toBeNull()
    expect(screen.getAllByText(/on Claude/).length).toBeGreaterThan(0)
    expect(screen.getByText("Ran out of steps")).toBeInTheDocument()
    expect(screen.getAllByText("Finished").length).toBeGreaterThan(0)
    const link = screen.getAllByRole("link", { name: /^Open the task: / })[0]
    expect(link).toHaveAttribute("href", "#/tasks/obl_trip01")
    expect(document.body.textContent).not.toMatch(/\bep_|specialist|owner_facts/)
  })

  test("Settings changes theme and solid surfaces and remembers them", async () => {
    mockApi()
    renderApp("#/more/settings")
    await screen.findByRole("heading", { level: 1, name: "Settings" })
    fireEvent.click(screen.getByRole("button", { name: "Light" }))
    expect(document.documentElement.dataset.theme).toBe("day")
    expect(window.localStorage.getItem("john.theme")).toBe("day")
    const solid = screen.getByRole("switch", { name: "Simpler look" })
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
