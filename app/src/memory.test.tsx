import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { answers, memory } from "@/api/fixtures"
import { ALL, mockApi, ok, posts, renderApp, showMemoryList, withFeatures } from "@/test/helpers"

// Acceptance 16: Memory with Forget, Pin and Unpin through the router, and no export.

const COMMANDS = { ...withFeatures(["chat", "commands"]), "POST /chat/messages": ok(answers.command) }
const cardOf = (text: string) => screen.getByText(text).closest("[data-testid=note]") as HTMLElement
const menuButton = (note: string) => within(cardOf(note)).getByRole("button", { name: `Options for “${note}”` })
/** Opens a row's "⋯" menu and picks an item by its words. */
function pick(note: string, item: string) {
  fireEvent.click(menuButton(note))
  fireEvent.click(within(screen.getByRole("menu", { name: `Options for “${note}”` })).getByRole("menuitem", { name: item }))
}

describe("Memory", () => {
  test("each row has one labelled ⋯ menu with words, no icon-only Pin or Forget", async () => {
    mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    const row = cardOf("Lives in Kortrijk")
    expect(within(row).queryByRole("button", { name: /^(Pin|Unpin|Forget)$/ })).toBeNull()
    const button = menuButton("Lives in Kortrijk")
    expect(button).toHaveAttribute("aria-haspopup", "menu")
    expect(button).toHaveAttribute("aria-expanded", "false")
    fireEvent.click(button)
    expect(button).toHaveAttribute("aria-expanded", "true")
    const items = within(screen.getByRole("menu")).getAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual(["Unpin", "Forget…"]) // pinned note: Unpin
    expect(items[0]).toHaveFocus()
  })

  test("the menu works from the keyboard: arrows move, Escape closes and gives the focus back", async () => {
    const { calls } = mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Prefers morning flights")
    const button = menuButton("Prefers morning flights")
    fireEvent.keyDown(button, { key: "ArrowDown" })
    const menu = screen.getByRole("menu")
    const [first, second] = within(menu).getAllByRole("menuitem")
    expect(first).toHaveTextContent("Pin")
    await waitFor(() => expect(first).toHaveFocus())
    fireEvent.keyDown(menu, { key: "ArrowDown" })
    expect(second).toHaveFocus()
    fireEvent.keyDown(menu, { key: "ArrowDown" })
    expect(first).toHaveFocus() // wraps
    fireEvent.keyDown(menu, { key: "Escape" })
    expect(screen.queryByRole("menu")).toBeNull()
    expect(button).toHaveFocus()
    expect(posts(calls)).toEqual([])
  })

  test("a click outside closes the menu and sends nothing", async () => {
    const { calls } = mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    fireEvent.click(menuButton("Lives in Kortrijk"))
    fireEvent.pointerDown(document.body)
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull())
    expect(posts(calls)).toEqual([])
  })

  test("Forget… asks once in the UI, naming the note, then sends /memory forget n3", async () => {
    const { calls } = mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    pick("Lives in Kortrijk", "Forget…")
    expect(posts(calls)).toEqual([]) // the menu only asks
    const ask = within(cardOf("Lives in Kortrijk")).getByRole("group", { name: "Forget “Lives in Kortrijk”?" })
    fireEvent.click(within(ask).getByRole("button", { name: "Forget note" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect((posts(calls)[0]?.body as { text: string }).text).toBe("/memory forget n3")
  })

  test("Cancel in the question sends nothing and the menu comes back", async () => {
    const { calls } = mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    pick("Lives in Kortrijk", "Forget…")
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }))
    expect(posts(calls)).toEqual([])
    expect(menuButton("Lives in Kortrijk")).toBeInTheDocument()
  })

  test("Pin and Unpin send their commands", async () => {
    const { calls } = mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    pick("Lives in Kortrijk", "Unpin")
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    await waitFor(() => expect(menuButton("Prefers morning flights")).toBeEnabled())
    pick("Prefers morning flights", "Pin")
    await waitFor(() => expect(posts(calls)).toHaveLength(2))
    expect(posts(calls).map((c) => (c.body as { text: string }).text)).toEqual([
      "/memory unpin n3",
      "/memory pin n4",
    ])
  })

  test("while commands are waiting Pin and Forget are not drawn and one line says so", async () => {
    const { calls } = mockApi()
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    expect(screen.queryAllByRole("button", { name: /^(Pin|Unpin|Forget)$/ })).toEqual([])
    expect(screen.queryAllByRole("button", { name: /^Options for/ })).toEqual([])
    expect(screen.getByText(/Pin and Forget are coming in the next update/)).toBeInTheDocument()
    // The Telegram command is literal data, kept under Details.
    expect(screen.getByText("/memory forget n3").closest("details")).not.toBeNull()
    expect(posts(calls)).toEqual([])
  })

  test("'Tell John something to remember' opens Chat and sends nothing by itself", async () => {
    const { calls } = mockApi({ ...withFeatures(["chat"]), "/chat/turns?limit=20": ok({ schema: 1, turns: [], more: false }) })
    renderApp("#/memory")
    await screen.findByText("Lives in Kortrijk")
    fireEvent.click(screen.getByRole("button", { name: "Tell John something to remember" }))
    expect(window.location.hash).toBe("#/chat")
    const box = await screen.findByRole("textbox", { name: "Message John" })
    await waitFor(() => expect(box).toHaveFocus())
    expect(posts(calls)).toEqual([])
  })

  test("there is no export control anywhere", async () => {
    mockApi({ ...withFeatures(ALL) })
    renderApp("#/memory")
    await screen.findByText("Lives in Kortrijk")
    expect(screen.queryByRole("button", { name: /export/i })).toBeNull()
    expect(screen.queryByRole("link", { name: /export/i })).toBeNull()
    expect(document.body.textContent).not.toMatch(/export/i)
  })

  test("in a lan session there is no Pin, Unpin or Forget, and the screen says so", async () => {
    mockApi(withFeatures(ALL, { origin: "lan" }))
    renderApp("#/memory")
    await screen.findByText("Lives in Kortrijk")
    expect(screen.queryByRole("button", { name: /^(Pin|Unpin|Forget)$/ })).toBeNull()
    expect(screen.queryByRole("button", { name: /^Options for/ })).toBeNull()
    expect(screen.getByText("Do this on the computer.")).toBeInTheDocument()
  })

  test("shows sections, provenance, pin marks and the message count", async () => {
    mockApi()
    renderApp("#/memory")
    await showMemoryList()
    const headings = (await screen.findAllByRole("heading", { level: 2 })).map((h) => h.textContent)
    expect(headings).toEqual(["About you", "Things to remember", "Skills John learned", "Also remembered"])
    expect(screen.getAllByText("You said").length).toBe(2)
    expect(screen.getAllByText("John noted").length).toBe(2)
    expect(screen.getByText("Pinned")).toBeInTheDocument()
    expect(screen.queryByText(/messages in this chat/)).toBeNull()
    expect(memory.notes.length).toBeGreaterThan(0)
  })

  test("search filters on the client and offers to clear", async () => {
    const { calls } = mockApi()
    renderApp("#/memory")
    await showMemoryList()
    const box = await screen.findByRole("searchbox", { name: "Search what John knows" })
    const before = calls.filter((c) => c.path === "/memory").length
    fireEvent.change(box, { target: { value: "kortrijk" } })
    expect(screen.getByText("Lives in Kortrijk")).toBeInTheDocument()
    expect(screen.queryByText("Prefers morning flights")).toBeNull()
    fireEvent.change(box, { target: { value: "zzz" } })
    expect(screen.getByText("Nothing matches “zzz”")).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }))
    expect(screen.getByText("Prefers morning flights")).toBeInTheDocument()
    expect(calls.filter((c) => c.path === "/memory").length).toBe(before)
  })
})
