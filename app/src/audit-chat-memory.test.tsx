import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { answers, memory, turnQueued, turnsPage } from "@/api/fixtures"
import type { Turn } from "@/api/types"
import { refreshAll } from "@/api/useResource"
import { mockApi, ok, posts, renderApp, withFeatures, type Override } from "@/test/helpers"

// The chat, memory and palette findings of the third audit: each test fails with its fix reverted.

const CHAT = withFeatures(["chat", "commands"])
const box = () => screen.getByRole("textbox", { name: "Message John" })
const older: Turn = { ...(turnsPage.turns[0] as Turn), turn_id: "turn_100", asked_at: "2026-11-01T10:00:00Z", question: "An old question" }

/** A route answer the test releases by hand. */
function held() {
  let release: (value: ReturnType<typeof ok>) => void = () => undefined
  const answer = new Promise<ReturnType<typeof ok>>((resolve) => (release = resolve))
  const route: Override = () => answer
  return { route, release: (value: ReturnType<typeof ok>) => release(value) }
}

describe("chat", () => {
  test("text typed while a line is sent stays in the box", async () => {
    const post = held()
    mockApi({ ...CHAT, "/chat/turns?limit=20": ok({ schema: 1, turns: [], more: false }), "POST /chat/messages": post.route, "/chat/turns/turn_216": ok(turnQueued) })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    fireEvent.change(box(), { target: { value: "What is on tomorrow?" } })
    fireEvent.click(screen.getByRole("button", { name: "Send" }))
    fireEvent.change(box(), { target: { value: "And on Friday" } })
    await act(async () => post.release(ok(answers.question)))
    expect(await screen.findByText("What is on tomorrow?")).toBeInTheDocument()
    expect(box()).toHaveValue("And on Friday")
  })

  test("turns that slide out of the newest page after Show earlier stay in the thread", async () => {
    const newest: Turn = { ...(turnsPage.turns[2] as Turn), turn_id: "turn_300", asked_at: "2026-11-30T10:00:00Z", question: "A brand new question" }
    const later: Turn = { ...newest, turn_id: "turn_301", asked_at: "2026-11-30T11:00:00Z", question: "A later question" }
    // The newest page slides twice: each time a whole page arrives and pushes the last one out.
    const pages = [turnsPage, { schema: 1, turns: [newest], more: true }, { schema: 1, turns: [later], more: true }]
    let at = 0
    mockApi({
      ...CHAT,
      "/chat/turns?limit=20": () => ok(pages[at]),
      "/chat/turns?before=turn_212&limit=20": ok({ schema: 1, turns: [older], more: false }),
    })
    renderApp("#/chat")
    expect(await screen.findByText("Move my reminder to Friday")).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: "Show earlier" }))
    expect(await screen.findByText("An old question")).toBeInTheDocument()
    at = 1
    act(() => refreshAll())
    expect(await screen.findByText("A brand new question")).toBeInTheDocument()
    at = 2
    act(() => refreshAll())
    expect(await screen.findByText("A later question")).toBeInTheDocument()
    // Every page between the earlier one and the newest is still there, once each.
    expect(screen.getAllByText("Move my reminder to Friday")).toHaveLength(1)
    expect(screen.getAllByText("A brand new question")).toHaveLength(1)
    expect(screen.getByText("An old question")).toBeInTheDocument()
  })

  test("an earlier page that arrives after /new is dropped", async () => {
    const page = held()
    let fresh = false
    mockApi({
      ...CHAT,
      "/chat/turns?limit=20": () => ok(fresh ? { schema: 1, turns: [], more: false } : turnsPage),
      "/chat/turns?before=turn_212&limit=20": page.route,
      "POST /chat/messages": () => {
        fresh = true
        return ok({ ...answers.command, executed: true, reply: "Started a new conversation." })
      },
    })
    renderApp("#/chat")
    expect(await screen.findByText("Move my reminder to Friday")).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: "Show earlier" }))
    fireEvent.change(box(), { target: { value: "/new" } })
    fireEvent.click(screen.getByRole("button", { name: "Send" }))
    expect(await screen.findByText("Started a new conversation.")).toBeInTheDocument()
    await act(async () => page.release(ok({ schema: 1, turns: [older], more: false })))
    await waitFor(() => expect(screen.queryByText("Move my reminder to Friday")).toBeNull())
    expect(screen.queryByText("An old question")).toBeNull()
  })

  test("the thread is a polite log of additions, focusable, and a poll keeps the turns already drawn", async () => {
    const newest: Turn = { ...(turnsPage.turns[2] as Turn), turn_id: "turn_300", asked_at: "2026-11-30T10:00:00Z", question: "A brand new question" }
    let more = false
    mockApi({ ...CHAT, "/chat/turns?limit=20": () => ok(more ? { ...turnsPage, turns: [...turnsPage.turns, newest] } : turnsPage) })
    renderApp("#/chat")
    const log = await screen.findByRole("log", { name: "Conversation" })
    expect(log).toHaveAttribute("aria-live", "polite")
    expect(log).toHaveAttribute("aria-relevant", "additions")
    expect(log).toHaveAttribute("tabindex", "0")
    const first = (await screen.findByText("Move my reminder to Friday")).closest("[data-testid=turn]")
    more = true
    act(() => refreshAll())
    await screen.findByText("A brand new question")
    expect(screen.getByText("Move my reminder to Friday").closest("[data-testid=turn]")).toBe(first)
  })
})

describe("memory", () => {
  test("a pick from a node's link list moves the focus to what it opened", async () => {
    const [person, plan] = memory.digest
    const linked = { ...memory, digest: [{ ...person!, linked: ["d2"] }, { ...plan!, linked: ["d1"] }] }
    mockApi({ ...CHAT, "/memory": ok(linked) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    fireEvent.click(await screen.findByRole("button", { name: /^Lotte is a colleague from the lab/ }))
    const button = within(await screen.findByTestId("node-links")).getAllByRole("button")[0] as HTMLElement
    button.focus()
    fireEvent.click(button)
    await waitFor(() => expect(screen.getByTestId("memory-node")).toHaveFocus())
  })

  test("the map is one Tab stop: only the picked point, else the first, is in the Tab order", async () => {
    mockApi(CHAT)
    const { container } = renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    await waitFor(() => expect(container.querySelectorAll(".jc-map__node").length).toBeGreaterThan(1))
    const nodes = () => [...container.querySelectorAll<SVGGElement>(".jc-map__node")]
    expect(nodes().filter((n) => n.getAttribute("tabindex") === "0")).toEqual([nodes()[0]])
    fireEvent.click(nodes()[1] as SVGGElement)
    await waitFor(() => expect(nodes().filter((n) => n.getAttribute("tabindex") === "0")).toEqual([nodes()[1]]))
  })

  test("once a note is forgotten the focus lands on its list or the search, not the page body", async () => {
    let gone = false
    const { calls } = mockApi({
      ...CHAT,
      "/memory": () => ok(gone ? { ...memory, notes: memory.notes.filter((n) => n.text !== "Lives in Kortrijk") } : memory),
      "POST /chat/messages": () => {
        gone = true
        return ok(answers.command)
      },
    })
    renderApp("#/memory")
    const row = (await screen.findByText("Lives in Kortrijk")).closest("[data-testid=note]") as HTMLElement
    fireEvent.click(within(row).getByRole("button", { name: "Options for “Lives in Kortrijk”" }))
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "Forget…" }))
    fireEvent.click(screen.getByRole("button", { name: "Forget note" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    await waitFor(() => expect(screen.queryByText("Lives in Kortrijk")).toBeNull())
    await waitFor(() => {
      const at = document.activeElement as HTMLElement
      expect(at.hasAttribute("data-forget-focus") || at.id === "memory-search").toBe(true)
    })
  })
})

describe("palette", () => {
  async function open() {
    await screen.findByTestId("header")
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)))
    fireEvent.click(screen.getByRole("button", { name: "Search" }))
    return screen.findByRole("dialog", { name: "Search and commands" })
  }
  const input = () => screen.getByRole("combobox", { name: "Search places, tasks and notes" })

  test("Enter while an input method composes runs nothing; the result count is announced", async () => {
    mockApi()
    renderApp("#/today")
    const dialog = await open()
    expect(within(dialog).getByRole("status")).toHaveTextContent(/^\d+ results$/)
    fireEvent.keyDown(input(), { key: "Enter", isComposing: true })
    expect(screen.getByRole("dialog")).toBeInTheDocument()
    expect(window.location.hash).toBe("#/today")
    fireEvent.change(input(), { target: { value: "zzzz-nothing" } })
    expect(within(dialog).getByRole("status")).toHaveTextContent("Nothing matches “zzzz-nothing”")
  })

  test("an opener the chosen place took away gives the focus to the main area", async () => {
    mockApi()
    renderApp("#/today")
    const button = await screen.findByRole("button", { name: "Search" })
    button.focus()
    await open()
    fireEvent.keyDown(input(), { key: "ArrowDown" })
    fireEvent.keyDown(input(), { key: "ArrowDown" })
    fireEvent.keyDown(input(), { key: "Enter" })
    expect(window.location.hash).toBe("#/tasks")
    await waitFor(() => expect(document.activeElement?.id).toBe("main"))
  })
})
