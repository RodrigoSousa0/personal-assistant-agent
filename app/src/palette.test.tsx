import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { answers, turnQueued } from "@/api/fixtures"
import { ALL, mockApi, ok, posts, renderApp, withFeatures } from "@/test/helpers"

// Acceptance 18: the palette (Ctrl or Cmd + K).

const dialog = () => screen.getByRole("dialog", { name: "Search and commands" })
const input = () => within(dialog()).getByRole("combobox", { name: "Search places, tasks and notes" })
const options = () => within(dialog()).getAllByRole("option").map((o) => o.textContent)

async function open() {
  await screen.findByTestId("header")
  // The shortcut is registered in an effect of the signed-in app: let it run, as a person would.
  await act(async () => new Promise((resolve) => setTimeout(resolve, 30)))
  fireEvent.keyDown(document.body, { key: "k", ctrlKey: true })
  return screen.findByRole("dialog", { name: "Search and commands" })
}

describe("opening", () => {
  test("Ctrl+K, Meta+K and the Search button open it, with focus in the input", async () => {
    mockApi()
    renderApp("#/today")
    await open()
    expect(input()).toHaveFocus()
    fireEvent.keyDown(input(), { key: "Escape" })
    expect(screen.queryByRole("dialog")).toBeNull()

    fireEvent.keyDown(document.body, { key: "K", metaKey: true })
    await screen.findByRole("dialog")
    expect(input()).toHaveFocus()
    fireEvent.keyDown(input(), { key: "Escape" })

    fireEvent.click(screen.getByRole("button", { name: "Search" }))
    await screen.findByRole("dialog")
    expect(input()).toHaveFocus()
    expect(dialog()).toHaveAttribute("aria-modal", "true")
  })

  test("Escape closes it and returns focus to what opened it", async () => {
    mockApi()
    renderApp("#/today")
    const button = await screen.findByRole("button", { name: "Search" })
    button.focus()
    fireEvent.click(button)
    await screen.findByRole("dialog")
    fireEvent.keyDown(input(), { key: "Escape" })
    expect(screen.queryByRole("dialog")).toBeNull()
    expect(button).toHaveFocus()
  })

  test("Tab stays inside the dialog", async () => {
    mockApi()
    renderApp("#/today")
    await open()
    const close = within(dialog()).getByRole("button", { name: "Close" })
    close.focus()
    fireEvent.keyDown(close, { key: "Tab" })
    expect(input()).toHaveFocus()
    fireEvent.keyDown(input(), { key: "Tab", shiftKey: true })
    expect(close).toHaveFocus()
  })
})

describe("the list", () => {
  test("shows the places and the app commands first", async () => {
    mockApi()
    renderApp("#/today")
    await open()
    expect(options()).toEqual(["Today", "Chat", "Tasks", "Memory", "More", "Switch theme", "Refresh", "Sign out"])
  })

  test("filters places, commands, task titles and notes by substring, as text", async () => {
    mockApi()
    renderApp("#/today")
    await open()
    fireEvent.change(input(), { target: { value: "lisbon" } })
    expect(options()).toEqual(["Christmas trip to Lisbon"])
    fireEvent.change(input(), { target: { value: "KORTRIJK" } })
    await waitFor(() => expect(options()).toEqual(["Lives in Kortrijk"]))
    fireEvent.change(input(), { target: { value: "team sync" } })
    expect(options()).toEqual(["Approve moving 'Team sync' to 15:00"])
    fireEvent.change(input(), { target: { value: "theme" } })
    expect(options()).toEqual(["Switch theme"])
    fireEvent.change(input(), { target: { value: "mem" } })
    expect(options()).toEqual(["Memory"])
  })

  test("ArrowDown and ArrowUp move, Enter runs, and the place opens", async () => {
    mockApi()
    renderApp("#/today")
    await open()
    expect(within(dialog()).getByRole("option", { selected: true })).toHaveTextContent("Today")
    fireEvent.keyDown(input(), { key: "ArrowDown" })
    fireEvent.keyDown(input(), { key: "ArrowDown" })
    expect(within(dialog()).getByRole("option", { selected: true })).toHaveTextContent("Tasks")
    fireEvent.keyDown(input(), { key: "ArrowUp" })
    expect(within(dialog()).getByRole("option", { selected: true })).toHaveTextContent("Chat")
    fireEvent.keyDown(input(), { key: "ArrowDown" })
    fireEvent.keyDown(input(), { key: "Enter" })
    expect(window.location.hash).toBe("#/tasks")
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  test("a task result opens that task", async () => {
    mockApi()
    renderApp("#/today")
    await open()
    fireEvent.change(input(), { target: { value: "dentist" } })
    fireEvent.keyDown(input(), { key: "Enter" })
    expect(window.location.hash).toBe("#/tasks/obl_den01")
  })

  test("the commands switch the theme and read the screen again", async () => {
    mockApi()
    renderApp("#/today")
    await open()
    fireEvent.change(input(), { target: { value: "theme" } })
    fireEvent.keyDown(input(), { key: "Enter" })
    expect(document.documentElement.dataset.theme).toBe("day")
  })
})

describe("Ask John", () => {
  test("with no match and chat on, it sends one question and opens Chat", async () => {
    const { calls } = mockApi({
      ...withFeatures(["chat"]),
      "POST /chat/messages": ok(answers.question),
      "/chat/turns/turn_216": ok(turnQueued),
    })
    renderApp("#/today")
    await open()
    fireEvent.change(input(), { target: { value: "zzz qqq" } })
    expect(options()).toEqual(["Ask John: zzz qqq"])
    fireEvent.keyDown(input(), { key: "Enter" })
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect((posts(calls)[0]?.body as { text: string }).text).toBe("zzz qqq")
    expect(window.location.hash).toBe("#/chat")
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  test("with chat waiting it offers nothing that sends", async () => {
    const { calls } = mockApi()
    renderApp("#/today")
    await open()
    fireEvent.change(input(), { target: { value: "zzz qqq" } })
    expect(screen.queryByRole("option")).toBeNull()
    expect(within(dialog()).getByText("Nothing matches.")).toBeInTheDocument()
    fireEvent.keyDown(input(), { key: "Enter" })
    expect(posts(calls)).toEqual([])
  })

  test("it never sends a `/` line, even with chat and commands on", async () => {
    const { calls } = mockApi(withFeatures(ALL))
    renderApp("#/today")
    await open()
    fireEvent.change(input(), { target: { value: "/done obl_bill01" } })
    expect(screen.queryByRole("option")).toBeNull()
    fireEvent.keyDown(input(), { key: "Enter" })
    expect(posts(calls)).toEqual([])
  })
})
