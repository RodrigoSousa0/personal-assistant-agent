import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { answers, memory } from "@/api/fixtures"
import { ALL, mockApi, ok, posts, renderApp, showMemoryList, withFeatures } from "@/test/helpers"

// Acceptance 16: Memory with Forget, Pin and Unpin through the router, and no export.

const COMMANDS = { ...withFeatures(["chat", "commands"]), "POST /chat/messages": ok(answers.command) }
const cardOf = (text: string) => screen.getByText(text).closest("[data-testid=note]") as HTMLElement

describe("Memory", () => {
  test("Forget asks once in the UI, then sends /memory forget n3", async () => {
    const { calls } = mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    fireEvent.click(within(cardOf("Lives in Kortrijk")).getByRole("button", { name: "Forget" }))
    expect(posts(calls)).toEqual([]) // the first tap only asks
    const ask = within(cardOf("Lives in Kortrijk")).getByRole("group", { name: "Forget this note?" })
    fireEvent.click(within(ask).getByRole("button", { name: "Forget note" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect((posts(calls)[0]?.body as { text: string }).text).toBe("/memory forget n3")
  })

  test("Cancel in the question sends nothing", async () => {
    const { calls } = mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    fireEvent.click(within(cardOf("Lives in Kortrijk")).getByRole("button", { name: "Forget" }))
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }))
    expect(posts(calls)).toEqual([])
    expect(within(cardOf("Lives in Kortrijk")).getByRole("button", { name: "Forget" })).toBeInTheDocument()
  })

  test("Pin and Unpin send their commands", async () => {
    const { calls } = mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    fireEvent.click(within(cardOf("Lives in Kortrijk")).getByRole("button", { name: "Unpin" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    fireEvent.click(within(cardOf("Prefers morning flights")).getByRole("button", { name: "Pin" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(2))
    expect(posts(calls).map((c) => (c.body as { text: string }).text)).toEqual([
      "/memory unpin n3",
      "/memory pin n4",
    ])
  })

  test("while commands are waiting the buttons are disabled and the line says where to do it", async () => {
    const { calls } = mockApi()
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    for (const button of screen.getAllByRole("button", { name: /^(Pin|Unpin|Forget)$/ })) {
      expect(button).toBeDisabled()
    }
    expect(screen.getByText(/Pin and Forget arrive with the next John update/)).toBeInTheDocument()
    expect(screen.getByText("/memory forget n3")).toBeInTheDocument()
    fireEvent.click(within(cardOf("Lives in Kortrijk")).getByRole("button", { name: "Forget" }))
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
    expect(screen.getByText("John has read 214 messages in this chat")).toBeInTheDocument()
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
