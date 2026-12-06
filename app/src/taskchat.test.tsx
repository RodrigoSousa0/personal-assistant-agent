import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { answers, confirmations, turnQueued } from "@/api/fixtures"
import { toolLine, tryLine } from "@/api/toolLines"
import { ALL, mockApi, ok, posts, renderApp, withFeatures, type Overrides } from "@/test/helpers"

// APP-7a: the task "Change" menu and the chat controls. Each control sends the exact router line
// through POST /chat/messages; a held answer shows the existing confirmation card.

const ON = withFeatures(ALL)
const lines = (calls: ReturnType<typeof mockApi>["calls"]) => posts(calls).map((c) => (c.body as { text: string }).text)
const type = (box: HTMLElement, value: string) => fireEvent.change(box, { target: { value } })

function api(extra: Overrides = {}) {
  return mockApi({ ...ON, "/confirmations": ok(confirmations), "POST /chat/messages": ok(answers.command), ...extra })
}

/** Clicks, waits for the line, and lets the one-at-a-time guard of `useActions` finish. */
async function go(button: HTMLElement, calls: ReturnType<typeof mockApi>["calls"]) {
  const before = posts(calls).length
  fireEvent.click(button)
  await waitFor(() => expect(posts(calls)).toHaveLength(before + 1))
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20))
  })
}

describe("the task and chat lines", () => {
  test("each line is the router's grammar", () => {
    expect(toolLine.due("obl_a1", "next Friday")).toBe("/due obl_a1 next Friday")
    expect(toolLine.rename("#3f2a9c", "Pay rent")).toBe("/rename #3f2a9c Pay rent")
    expect(toolLine.remind("obl_a1", "tomorrow 09:00")).toBe("/remind obl_a1 tomorrow 09:00")
    expect(toolLine.wait("obl_a1")).toBe("/wait obl_a1")
    expect(toolLine.wait("obl_a1", "Monday")).toBe("/wait obl_a1 until Monday")
    expect(toolLine.resumeTask("obl_a1")).toBe("/resume obl_a1")
    expect(toolLine.stepMark("obl_a1", "2", "skip")).toBe("/step obl_a1 2 skip")
    expect(toolLine.stepAdd("obl_a1", "Book a seat")).toBe("/step obl_a1 add Book a seat")
    expect(toolLine.plan("obl_a1")).toBe("/plan obl_a1")
    expect([toolLine.stop(), toolLine.newChat(), toolLine.help()]).toEqual(["/stop", "/new", "/help"])
    expect(toolLine.correct("The time was 15:00")).toBe("/correct The time was 15:00")
  })

  test("a value that would make a second line, or another command, is refused", () => {
    for (const bad of ["a\nb", "a\rb", "a b", "a b", "a\u0085b", "", "   ", "x".repeat(1001)]) {
      expect(tryLine(() => toolLine.due("obl_a1", bad))).toBeNull()
      expect(tryLine(() => toolLine.rename("obl_a1", bad))).toBeNull()
      expect(tryLine(() => toolLine.correct(bad))).toBeNull()
    }
    expect(tryLine(() => toolLine.due("obl_a1\n/done obl_a1", "x"))).toBeNull()
    expect(tryLine(() => toolLine.plan("obl_a1 /done"))).toBeNull()
    expect(tryLine(() => toolLine.resumeTask("bill01"))).toBeNull()
    expect(tryLine(() => toolLine.stepMark("obl_a1", "100", "done"))).toBeNull()
    expect(tryLine(() => toolLine.stepMark("obl_a1", "1 2", "done"))).toBeNull()
  })
})

describe("the task Change menu", () => {
  async function detail(id = "obl_bill01") {
    renderApp(`#/tasks/${id}`)
    return screen.findByRole("button", { name: "Change" })
  }

  test("sits behind one Change button and sends due, rename, remind and wait", async () => {
    const { calls } = api()
    const change = await detail()
    expect(screen.queryByRole("button", { name: "Due date" })).toBeNull()
    fireEvent.click(change)
    const menu = screen.getByRole("group", { name: "Change this task" })

    fireEvent.click(within(menu).getByRole("button", { name: "Due date" }))
    type(within(menu).getByLabelText("New due date"), "next Friday")
    await go(within(menu).getByRole("button", { name: "Save" }), calls)

    fireEvent.click(within(menu).getByRole("button", { name: "Name" }))
    type(within(menu).getByLabelText("New name"), "Pay the rent")
    await go(within(menu).getByRole("button", { name: "Save" }), calls)

    fireEvent.click(within(menu).getByRole("button", { name: "Reminder" }))
    type(within(menu).getByLabelText("Remind me"), "tomorrow 09:00")
    await go(within(menu).getByRole("button", { name: "Save" }), calls)

    fireEvent.click(within(menu).getByRole("button", { name: "Wait" }))
    await go(within(menu).getAllByRole("button", { name: "Wait" })[1] as HTMLElement, calls)
    expect(lines(calls)).toEqual([
      "/due obl_bill01 next Friday",
      "/rename obl_bill01 Pay the rent",
      "/remind obl_bill01 tomorrow 09:00",
      "/wait obl_bill01",
    ])
  })

  test("steps: mark done, skip, add; and show the plan", async () => {
    const { calls } = api()
    fireEvent.click(await detail())
    const menu = screen.getByRole("group", { name: "Change this task" })
    fireEvent.click(within(menu).getByRole("button", { name: "Steps" }))
    type(within(menu).getByLabelText("Step number"), "2")
    await go(within(menu).getByRole("button", { name: "Mark step done" }), calls)
    await go(within(menu).getByRole("button", { name: "Skip step" }), calls)
    type(within(menu).getByLabelText("New step"), "Book a seat")
    await go(within(menu).getByRole("button", { name: "Add step" }), calls)
    await go(within(menu).getByRole("button", { name: "Show the plan" }), calls)
    expect(lines(calls)).toEqual([
      "/step obl_bill01 2 done",
      "/step obl_bill01 2 skip",
      "/step obl_bill01 add Book a seat",
      "/plan obl_bill01",
    ])
  })

  test("a waiting task offers Stop waiting, which sends its resume line", async () => {
    const { calls } = api()
    fireEvent.click(await detail("obl_grp01"))
    const menu = screen.getByRole("group", { name: "Change this task" })
    expect(within(menu).queryByRole("button", { name: "Wait" })).toBeNull()
    await go(within(menu).getByRole("button", { name: "Stop waiting" }), calls)
    expect(lines(calls)).toEqual(["/resume obl_grp01"])
  })

  test("an empty value keeps Save off and sends nothing", async () => {
    const { calls } = api()
    fireEvent.click(await detail())
    fireEvent.click(screen.getByRole("button", { name: "Due date" }))
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled()
    type(screen.getByLabelText("New due date"), "   ")
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled()
    expect(posts(calls)).toEqual([])
  })

  test("a held answer shows the confirmation card", async () => {
    api({ "POST /chat/messages": ok(answers.held) })
    fireEvent.click(await detail())
    fireEvent.click(screen.getByRole("button", { name: "Show the plan" }))
    expect(await screen.findByTestId("confirmation-card")).toBeInTheDocument()
  })

  test("Escape closes the menu and gives focus back to Change", async () => {
    api()
    const change = await detail()
    fireEvent.click(change)
    fireEvent.keyDown(screen.getByRole("group", { name: "Change this task" }), { key: "Escape" })
    expect(screen.queryByRole("group", { name: "Change this task" })).toBeNull()
    expect(change).toHaveFocus()
  })

  test("no menu while the commands route waits, and none in a lan session", async () => {
    mockApi({ ...withFeatures(["chat"]) })
    renderApp("#/tasks/obl_bill01")
    await screen.findByRole("heading", { name: "Pay the electricity bill" })
    expect(screen.queryByRole("button", { name: "Change" })).toBeNull()
  })

  test("a lan session has no menu", async () => {
    mockApi({ ...withFeatures(ALL, { origin: "lan" }), "/confirmations": ok(confirmations) })
    renderApp("#/tasks/obl_bill01")
    await screen.findByRole("heading", { name: "Pay the electricity bill" })
    expect(screen.queryByRole("button", { name: "Change" })).toBeNull()
  })
})

describe("the chat controls", () => {
  const opened = async (extra: Overrides = {}) => {
    const mocked = api({ "/chat/turns?limit=20": ok({ schema: 1, turns: [], more: false }), ...extra })
    renderApp("#/chat")
    fireEvent.click(await screen.findByRole("button", { name: "Chat options" }))
    return mocked
  }

  test("New conversation and Help send their lines; the reply stays as text", async () => {
    const { calls } = await opened({ "POST /chat/messages": ok({ ...answers.command, reply: "Ask me about your day." }) })
    await go(screen.getByRole("button", { name: "New conversation" }), calls)
    await go(screen.getByRole("button", { name: "Help" }), calls)
    expect(lines(calls)).toEqual(["/new", "/help"])
    expect((await screen.findAllByText("Ask me about your day.")).length).toBeGreaterThan(0)
  })

  test("Tell John it got something wrong sends /correct with the owner's words", async () => {
    const { calls } = await opened()
    fireEvent.click(screen.getByRole("button", { name: "Tell John it got something wrong" }))
    type(screen.getByLabelText("What was wrong?"), "The meeting is at 15:00")
    await go(screen.getByRole("button", { name: "Tell John" }), calls)
    expect(lines(calls)).toEqual(["/correct The meeting is at 15:00"])
  })

  test("an empty correction is not sent", async () => {
    const { calls } = await opened()
    fireEvent.click(screen.getByRole("button", { name: "Tell John it got something wrong" }))
    expect(screen.getByRole("button", { name: "Tell John" })).toBeDisabled()
    expect(posts(calls)).toEqual([])
  })

  test("a held answer shows the confirmation card", async () => {
    await opened({ "POST /chat/messages": ok(answers.held) })
    fireEvent.click(screen.getByRole("button", { name: "New conversation" }))
    expect((await screen.findAllByTestId("confirmation-card")).length).toBeGreaterThan(0)
  })

  test("Stop shows only while John is answering and sends /stop", async () => {
    const { calls } = api({ "/chat/turns?limit=20": ok({ schema: 1, turns: [turnQueued], more: false }) })
    renderApp("#/chat")
    await go(await screen.findByRole("button", { name: "Stop" }), calls)
    expect(lines(calls)).toEqual(["/stop"])
  })

  test("no Stop when nothing is being answered", async () => {
    api({ "/chat/turns?limit=20": ok({ schema: 1, turns: [], more: false }) })
    renderApp("#/chat")
    await screen.findByRole("button", { name: "Chat options" })
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()
  })
})
