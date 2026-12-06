import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { answers, confirmations, memory } from "@/api/fixtures"
import keys from "@/api/fixtures/memory-keys.json"
import { ALL, mockApi, ok, posts, renderApp, showMemoryList, withFeatures } from "@/test/helpers"
import { makeT } from "@/i18n"
import { sourceLabel } from "@/lib/labels"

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
    expect(items.map((i) => i.textContent)).toEqual(["Let John forget it", "Forget…"]) // a kept note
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
    expect(first).toHaveTextContent("Keep")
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

  test("Forget… asks once in the UI, naming the note, then sends /memory forget n3 confirm and shows the held card", async () => {
    const { calls } = mockApi({
      ...withFeatures(["chat", "commands", "confirmations"]),
      "/confirmations": ok(confirmations),
      "POST /chat/messages": ok(answers.held),
    })
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    pick("Lives in Kortrijk", "Forget…")
    expect(posts(calls)).toEqual([]) // the menu only asks
    const ask = within(cardOf("Lives in Kortrijk")).getByRole("group", { name: "Forget “Lives in Kortrijk”?" })
    fireEvent.click(within(ask).getByRole("button", { name: "Forget note" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect((posts(calls)[0]?.body as { text: string }).text).toBe("/memory forget n3 confirm")
    // Held, not done: the one-use card for the note shows right under it.
    expect(await screen.findByTestId("confirmation-card")).toBeInTheDocument()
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

  test("Keep and Let John manage send pin and unpin", async () => {
    const { calls } = mockApi(COMMANDS)
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Lives in Kortrijk")
    pick("Lives in Kortrijk", "Let John forget it")
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    await waitFor(() => expect(menuButton("Prefers morning flights")).toBeEnabled())
    pick("Prefers morning flights", "Keep")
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
    expect(screen.getByText("/memory forget n3 confirm").closest("details")).not.toBeNull()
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

  test("Where this came from opens each item's sources, dates, window and earlier values", async () => {
    mockApi()
    renderApp("#/memory")
    await showMemoryList()
    // A note with two sources, one of them gone.
    const note = cardOf("Mum's birthday is on 3 January")
    const open = within(note).getByRole("button", { name: "Where this came from" })
    expect(open).toHaveAttribute("aria-expanded", "false")
    expect(within(note).queryByTestId("item-origin")).toBeNull()
    fireEvent.click(open)
    expect(open).toHaveAttribute("aria-expanded", "true")
    const origin = within(note).getByTestId("item-origin")
    expect(origin.id).toBe(open.getAttribute("aria-controls"))
    const lines = within(origin).getAllByRole("listitem").map((li) => li.textContent)
    expect(lines).toHaveLength(2)
    expect(lines[0]).toMatch(/^your WhatsApp message, /)
    expect(lines[1]).toBe("a source that is gone")
    expect(within(origin).getByText("Not used yet")).toBeInTheDocument()
    // A note the owner said directly has no source, and says so.
    const stated = cardOf("Lives in Kortrijk")
    fireEvent.click(within(stated).getByRole("button", { name: "Where this came from" }))
    expect(within(stated).getByText(/No source message is kept/)).toBeInTheDocument()
    // A fact: its window and how many values it replaced.
    const fact = screen.getByText("Location: Kortrijk").closest("[data-testid=fact]") as HTMLElement
    fireEvent.click(within(fact).getByRole("button", { name: "Where this came from" }))
    expect(within(fact).getByText(/^from /)).toBeInTheDocument()
    expect(within(fact).getByText("Replaced 1 earlier value")).toBeInTheDocument()
    expect(within(fact).getByText(/^your message in the app, /)).toBeInTheDocument()
    // A chat line: its kind, relation, and whose message it came from.
    const line = screen.getByText("Lotte is a colleague from the lab").closest("[data-testid=digest]") as HTMLElement
    expect(within(line).getByText("Person")).toBeInTheDocument()
    expect(within(line).getByText("Colleague")).toBeInTheDocument()
    fireEvent.click(within(line).getByRole("button", { name: "Where this came from" }))
    expect(within(line).getByText("Said by")).toBeInTheDocument()
    expect(within(line).getByText("Someone in a chat")).toBeInTheDocument()
  })

  test("a line from someone's email says so, not 'in a chat' (MEM-MAIL)", async () => {
    const mail = { ...memory.digest[0], id: "dm", text: "The landlord checks the boiler on Tuesday", provider: "gmail" }
    mockApi({ "/memory": ok({ ...memory, digest: [...memory.digest, mail], digest_total: memory.digest_total + 1 }) })
    renderApp("#/memory")
    await showMemoryList()
    const line = screen.getByText("The landlord checks the boiler on Tuesday").closest("[data-testid=digest]") as HTMLElement
    fireEvent.click(within(line).getByRole("button", { name: "Where this came from" }))
    expect(within(line).getByText("Someone by email")).toBeInTheDocument()
  })

  test("only the owner's kept note says 'you told John directly'; any other item without a source says none is kept (D14)", async () => {
    const lone = { ...memory.notes[0]!, id: "x1", text: "A note John made", source: "derived" as const, sources: [] }
    mockApi({ "/memory": ok({ ...memory, notes: [...memory.notes, lone] }) })
    renderApp("#/memory")
    await showMemoryList()
    const card = cardOf("A note John made")
    fireEvent.click(within(card).getByRole("button", { name: "Where this came from" }))
    expect(within(card).getByText("No source kept")).toBeInTheDocument()
    expect(within(card).queryByText(/you told John directly/)).toBeNull()
  })

  test("calendar facts stay on Today, and skills are read-only words without a dead switch (D11)", async () => {
    const meeting = { ...memory.facts[0]!, id: "c1", predicate: "calendar.event", value: "Dentist", subject: "Calendar" }
    mockApi({ "/memory": ok({ ...memory, facts: [...memory.facts, meeting] }) })
    renderApp("#/memory")
    await showMemoryList()
    await screen.findByText("Location: Kortrijk")
    expect(screen.queryByText(/Dentist/)).toBeNull()
    const skills = (await screen.findByRole("heading", { level: 2, name: /^Skills John learned/ })).closest("section") as HTMLElement
    expect(within(skills).queryByRole("switch")).toBeNull()
    expect(within(skills).getByText("Change these in More › Advanced")).toBeInTheDocument()
  })

  test("the server's source phrases are said in Portuguese, an unknown one as sent", () => {
    const pt = makeT("pt")
    expect(sourceLabel(pt, "your message in the app")).toBe("a tua mensagem na app")
    expect(sourceLabel(pt, "a contact's WhatsApp message")).toBe("uma mensagem de um contacto no WhatsApp")
    expect(sourceLabel(pt, "your Gmail message")).toBe("a tua mensagem do Gmail")
    expect(sourceLabel(pt, "a source that is gone")).toBe("uma fonte que já não existe")
    expect(sourceLabel(pt, "something new")).toBe("something new")
  })

  test("the summary counts each note once: kept plus managed is the note count", async () => {
    mockApi()
    renderApp("#/memory")
    await showMemoryList()
    const panel = await screen.findByTestId("memory-summary")
    const value = (term: string) => within(panel).getByText(term).nextElementSibling?.textContent
    const kept = memory.notes.filter((n) => n.source === "owner").length
    expect(value("Notes")).toBe(String(memory.notes.length))
    expect(value("Kept by you")).toBe(String(kept))
    expect(value("John may forget this")).toBe(String(memory.notes.length - kept))
    expect(Number(value("Kept by you")) + Number(value("John may forget this"))).toBe(memory.notes.length)
    expect(value("Lines from chats")).toBe(String(memory.digest_total))
    expect(panel.textContent).not.toMatch(/Pinned|messages John read|noticed/)
  })

  test("a capped digest says how many lines are stored", async () => {
    mockApi({ "/memory": ok({ ...memory, digest_total: 640 }) })
    renderApp("#/memory")
    await showMemoryList()
    expect(await screen.findByText(`Showing the newest ${memory.digest.length} of 640.`)).toBeInTheDocument()
  })

  test("the fixture has exactly the keys the server sends (memory-keys.json, pinned by pytest too)", () => {
    const sorted = (o: object) => Object.keys(o).sort()
    expect(sorted(memory)).toEqual([...keys.top].sort())
    const sets: [object[], string[]][] = [
      [memory.notes, keys.notes],
      [memory.facts, keys.facts],
      [memory.digest, keys.digest],
      [memory.skills, keys.skills],
      [[...memory.notes, ...memory.facts, ...memory.digest].flatMap((i) => i.sources), keys.source],
    ]
    for (const [items, want] of sets) {
      expect(items.length).toBeGreaterThan(0)
      for (const item of items) expect(sorted(item)).toEqual([...want].sort())
    }
    expect(memory.schema).toBe(2)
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

  test("the timeline has a row per note, chat line, fact and skill, and a used tick only where a note was used", async () => {
    mockApi()
    renderApp("#/memory")
    const group = await screen.findByRole("group", { name: "View" })
    fireEvent.click(within(group).getByRole("button", { name: "Timeline" }))
    const tl = await screen.findByTestId("memory-timeline")
    const rows = [...tl.querySelectorAll("[data-row]")].map((r) => r.getAttribute("data-row"))
    expect(rows).toHaveLength(memory.notes.length + memory.digest.length + memory.facts.length + memory.skills.length)
    expect(rows.filter((r) => r?.startsWith("d-"))).toHaveLength(memory.digest.length)
    expect(rows.filter((r) => r?.startsWith("f-"))).toHaveLength(memory.facts.length)
    const used = memory.notes.filter((n) => n.last_used_at !== null).map((n) => `n-${n.id}`)
    const ticked = [...tl.querySelectorAll("[data-row]")].filter((r) => r.querySelector("[data-used]")).map((r) => r.getAttribute("data-row"))
    expect(ticked.sort()).toEqual(used.sort())
    // Facts with a dated window draw it.
    expect(tl.querySelectorAll("[data-row^='f-'] [data-valid]")).toHaveLength(memory.facts.filter((f) => f.valid_from !== null).length)
  })
})
