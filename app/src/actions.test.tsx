import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { answers } from "@/api/fixtures"
import { ALL, failure, isUuidV4, mockApi, ok, posts, renderApp, withFeatures } from "@/test/helpers"

// Acceptance 6 and 7: Done, Snooze, Accept and Dismiss, waiting and working.

const COMMANDS = withFeatures(["chat", "commands"])
const rowOf = (title: string) => screen.getByText(title, { selector: "a bdi" }).closest("li") as HTMLElement

describe("with the commands route waiting", () => {
  test("Done, Snooze, Accept and Dismiss are not drawn; one quiet line says so, the command under Details", async () => {
    const { calls } = mockApi()
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const line = screen.getByText("Some buttons are coming in the next update.")
    expect(line.closest("[role=status]")).not.toHaveTextContent(/Soon/)
    const details = line.closest("[role=status]")!.querySelector("details") as HTMLElement
    expect(within(details).getByText("/done #a81d40").tagName).toBe("CODE")
    expect(details).not.toHaveAttribute("open")
    for (const name of ["Done", "Later"]) expect(within(rowOf("Pay the electricity bill")).queryByRole("button", { name })).toBeNull()
    for (const name of ["Yes", "Not needed"]) expect(within(rowOf("Christmas trip to Lisbon")).queryByRole("button", { name })).toBeNull()
    expect(posts(calls)).toEqual([])
  })

  test("the detail builds the example from its own handle", async () => {
    mockApi()
    renderApp("#/tasks/obl_trip01")
    await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })
    expect(screen.getAllByText("/done #3f2a9c").length).toBeGreaterThan(0)
  })
})

describe("with the commands route on", () => {
  test("Done sends one POST with the exact body and says what happened in plain words", async () => {
    // The real reply is Telegram's line ("✅ Done #a81d40"): an emoji and a handle are not for the app.
    const raw = { ...answers.command, reply: "\u2705 Done #a81d40" }
    const { calls } = mockApi({ ...COMMANDS, "POST /chat/messages": ok(raw) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    fireEvent.click(within(rowOf("Pay the electricity bill")).getByRole("button", { name: "Done" }))
    expect(await screen.findByText("Marked as done.")).toBeInTheDocument()
    expect(screen.queryByText(/#a81d40/)).toBeNull()
    const sent = posts(calls)
    expect(sent).toHaveLength(1)
    expect(sent[0]?.path).toBe("/chat/messages")
    const body = sent[0]?.body as { client_id: string; text: string; language: string }
    expect(Object.keys(body).sort()).toEqual(["client_id", "language", "text"])
    expect(isUuidV4(body.client_id)).toBe(true)
    expect(body.text).toBe("/done obl_bill01")
    expect(body.language).toBe("en")
  })

  test("Snooze sends `in 3h` and `tomorrow 09:00`, never a bare `3h`", async () => {
    const { calls } = mockApi({ ...COMMANDS, "POST /chat/messages": ok(answers.command) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const bill = () => rowOf("Pay the electricity bill")
    fireEvent.click(within(bill()).getByRole("button", { name: "Later" }))
    fireEvent.click(within(bill()).getByRole("button", { name: "3 hours" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    fireEvent.click(within(bill()).getByRole("button", { name: "Later" }))
    fireEvent.click(within(bill()).getByRole("button", { name: "Tomorrow morning" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(2))
    expect(posts(calls).map((c) => (c.body as { text: string }).text)).toEqual([
      "/snooze obl_bill01 in 3h",
      "/snooze obl_bill01 tomorrow 09:00",
    ])
  })

  test("Track this, Not needed and Later each say what happened in plain words", async () => {
    const raw = { ...answers.command, reply: "\u23f0 Snoozed until 2026-12-10 09:00 #a81d40" }
    mockApi({ ...COMMANDS, "POST /chat/messages": ok(raw) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    fireEvent.click(within(rowOf("Pay the electricity bill")).getByRole("button", { name: "Later" }))
    fireEvent.click(within(rowOf("Pay the electricity bill")).getByRole("button", { name: "Tomorrow morning" }))
    expect(await screen.findByText("Snoozed until tomorrow morning.")).toBeInTheDocument()
    fireEvent.click(within(rowOf("Christmas trip to Lisbon")).getByRole("button", { name: "Track this" }))
    expect(await screen.findByText("John is tracking this now.")).toBeInTheDocument()
    expect(screen.queryByText(/#a81d40/)).toBeNull()
  })

  test("the snooze popover closes on a press outside it, and sends nothing", async () => {
    const { calls } = mockApi({ ...COMMANDS, "POST /chat/messages": ok(answers.command) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const bill = () => rowOf("Pay the electricity bill")
    fireEvent.click(within(bill()).getByRole("button", { name: "Later" }))
    fireEvent.pointerDown(within(bill()).getByRole("button", { name: "3 hours" }))
    expect(within(bill()).getByRole("group", { name: "Snooze for" })).toBeInTheDocument()
    fireEvent.pointerDown(document.body)
    expect(within(bill()).queryByRole("group", { name: "Snooze for" })).toBeNull()
    expect(posts(calls)).toHaveLength(0)
  })

  test("Snooze Other sends the owner's own words on one line", async () => {
    const { calls } = mockApi({ ...COMMANDS, "POST /chat/messages": ok(answers.command) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const bill = () => rowOf("Pay the electricity bill")
    fireEvent.click(within(bill()).getByRole("button", { name: "Later" }))
    fireEvent.click(within(bill()).getByRole("button", { name: "Other…" }))
    fireEvent.change(within(bill()).getByRole("textbox", { name: "Snooze until, in your own words" }), {
      target: { value: "  next   Monday morning " },
    })
    fireEvent.submit(within(bill()).getByRole("textbox").closest("form") as HTMLElement)
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect((posts(calls)[0]?.body as { text: string }).text).toBe("/snooze obl_bill01 next Monday morning")
  })

  test("a proposed task offers Accept and Dismiss, which send /accept and /dismiss", async () => {
    const { calls } = mockApi({ ...COMMANDS, "POST /chat/messages": ok(answers.command) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const trip = rowOf("Christmas trip to Lisbon")
    expect(within(trip).queryByRole("button", { name: "Done" })).toBeNull()
    fireEvent.click(within(trip).getByRole("button", { name: "Track this" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    fireEvent.click(within(rowOf("Christmas trip to Lisbon")).getByRole("button", { name: "Not needed" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(2))
    expect(posts(calls).map((c) => (c.body as { text: string }).text)).toEqual([
      "/accept obl_trip01",
      "/dismiss obl_trip01",
    ])
  })

  test("a refusal the router answered shows its reply and no success word", async () => {
    mockApi({ ...COMMANDS, "POST /chat/messages": ok(answers.refused) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    fireEvent.click(within(rowOf("Pay the electricity bill")).getByRole("button", { name: "Done" }))
    const toast = await screen.findByText("That task changed. Check it and try again.")
    expect(toast.closest("[role=status]")).toHaveClass("hy-toast--danger")
    expect(screen.queryByText("Done.")).toBeNull()
  })

  test("a replayed command with no reply text still says what happened", async () => {
    mockApi({ ...COMMANDS, "POST /chat/messages": ok(answers.replay) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    fireEvent.click(within(rowOf("Pay the electricity bill")).getByRole("button", { name: "Done" }))
    expect(await screen.findByText("Marked as done.")).toBeInTheDocument()
  })

  test("a command is never retried by the app: a network failure shows Retry, which resends the same client_id", async () => {
    let attempt = 0
    const { calls } = mockApi({
      ...COMMANDS,
      "POST /chat/messages": () => {
        attempt += 1
        if (attempt === 1) throw new TypeError("network down")
        return ok(answers.command)
      },
    })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    fireEvent.click(within(rowOf("Pay the electricity bill")).getByRole("button", { name: "Done" }))
    const retry = await screen.findByRole("button", { name: "Retry" })
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(posts(calls)).toHaveLength(1) // no hidden retry
    fireEvent.click(retry)
    expect(await screen.findByText("Marked as done.")).toBeInTheDocument()
    const ids = posts(calls).map((c) => (c.body as { client_id: string }).client_id)
    expect(ids).toHaveLength(2)
    expect(ids[0]).toBe(ids[1])
  })

  test("a 503 on a command sends once, then Retry sends the same client_id", async () => {
    const { calls } = mockApi({
      ...COMMANDS,
      "POST /chat/messages": failure(503, "source_unavailable", "John is starting."),
    })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    fireEvent.click(within(rowOf("Pay the electricity bill")).getByRole("button", { name: "Done" }))
    expect(await screen.findByText("John could not take that now. Try again in a moment.")).toBeInTheDocument()
    expect(posts(calls)).toHaveLength(1)
    fireEvent.click(screen.getByRole("button", { name: "Retry" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(2))
    const ids = new Set(posts(calls).map((c) => (c.body as { client_id: string }).client_id))
    expect(ids.size).toBe(1)
  })

  test("the tasks, the digest and /me are read again afterwards", async () => {
    const { calls } = mockApi({ ...COMMANDS, "POST /chat/messages": ok(answers.command) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const count = (path: string) => calls.filter((c) => c.method === "GET" && c.path === path).length
    const before = ["/tasks", "/today", "/me"].map(count)
    fireEvent.click(within(rowOf("Pay the electricity bill")).getByRole("button", { name: "Done" }))
    await screen.findByText("Marked as done.")
    await waitFor(() => {
      const after = ["/tasks", "/today", "/me"].map(count)
      after.forEach((n, i) => expect(n).toBeGreaterThan(before[i] as number))
    })
  })

  test("a 401 from a write shows the sign-in screen", async () => {
    mockApi({ ...COMMANDS, "POST /chat/messages": failure(401, "permission_denied", "Sign in with john app.") })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    fireEvent.click(within(rowOf("Pay the electricity bill")).getByRole("button", { name: "Done" }))
    expect(await screen.findByText("john app")).toBeInTheDocument()
  })
})

describe("in a lan session", () => {
  test("no action controls are drawn, and the screen says where to do it", async () => {
    mockApi({ ...withFeatures(ALL, { origin: "lan" }) })
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    // In the rows: the filter above the list has its own "Later", which is not an action.
    for (const row of screen.getAllByTestId("task-row")) {
      for (const name of ["Done", "Later", "Yes", "Not needed"]) expect(within(row).queryByRole("button", { name })).toBeNull()
    }
    expect(screen.getByText("Do this on the computer.")).toBeInTheDocument()
  })
})
