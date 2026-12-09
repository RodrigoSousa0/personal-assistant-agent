import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { answers, confirmations, me, memory, toolAnswer, toolHeld } from "@/api/fixtures"
import { connectionChoices, parseWorkflowRows, toolLine, tryLine } from "@/api/toolLines"
import { ALL, mockApi, ok, posts, renderApp, withFeatures, type Overrides } from "@/test/helpers"

// APP-7a: the Tools screen and the Sources controls. Each control sends the exact router line
// through POST /chat/messages; a held answer shows the existing confirmation card.

const ON = withFeatures(ALL)
const text = (calls: ReturnType<typeof mockApi>["calls"]) => posts(calls).map((c) => (c.body as { text: string }).text)

function api(extra: Overrides = {}) {
  return mockApi({ ...ON, "/confirmations": ok(confirmations), "POST /chat/messages": ok(answers.command), ...extra })
}

async function tools() {
  renderApp("#/more/tools")
  await screen.findByRole("heading", { level: 1, name: "Advanced" })
  await screen.findByText("Trip preps")
}

/** Clicks, waits for the line to be sent, and lets the one-at-a-time guard of `useActions` finish. */
async function go(button: HTMLElement, calls: ReturnType<typeof mockApi>["calls"]) {
  const before = posts(calls).length
  fireEvent.click(button)
  await waitFor(() => expect(posts(calls)).toHaveLength(before + 1))
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20))
  })
}

const section = (name: string) => screen.getByRole("region", { name })
const type = (box: HTMLElement, value: string) => fireEvent.change(box, { target: { value } })

describe("the command lines", () => {
  test("each line is the router's grammar, one token per argument", () => {
    expect(toolLine.skillEnable("trip-preps")).toBe("/skills enable trip-preps")
    expect(toolLine.skillsLearning(true)).toBe("/skills learning on")
    expect(toolLine.workflow("pin", "book-gym")).toBe("/workflows pin book-gym")
    expect(toolLine.siteAdd("https://docs.example.org", "/a /b")).toBe("/sites add https://docs.example.org /a /b")
    expect(toolLine.siteRefreshAll()).toBe("/sites refresh")
    expect(toolLine.mcpDisable("notes-demo", "search")).toBe("/mcp disable notes-demo search")
    expect(toolLine.sourceTest("Google Calendar")).toBe("/sources test google_calendar")
    expect(toolLine.senderExclude("@news.example.com")).toBe("/sources exclude-sender @news.example.com")
  })

  test("a value the router would read as another line is refused before any request", () => {
    expect(tryLine(() => toolLine.workflow("on", "two words"))).toBeNull()
    expect(tryLine(() => toolLine.workflow("on", "x; /status"))).toBeNull()
    expect(tryLine(() => toolLine.workflow("on", "a\nb"))).toBeNull()
    expect(tryLine(() => toolLine.workflow("on", "/status"))).toBeNull()
    expect(tryLine(() => toolLine.senderExclude("a\u0085b"))).toBeNull()
    expect(tryLine(() => toolLine.senderExclude("a\u001fb"))).toBeNull()
    expect(tryLine(() => toolLine.siteAdd("https://a.example/x\ny"))).toBeNull()
    expect(tryLine(() => toolLine.siteAdd("https://a.example", "/a\u0085/b"))).toBeNull()
    expect(tryLine(() => toolLine.siteAdd("https://a.example", "nopath"))).toBeNull()
    expect(tryLine(() => toolLine.senderExclude("a b"))).toBeNull()
    expect(tryLine(() => toolLine.pause("bad id"))).toBeNull()
  })

  test("the bare /pause answer is read by its structure: one /pause <id> line per connection", () => {
    const reply = "Send /pause <connection id> to stop.\n\n/pause conn_1 · Gmail\n/pause conn_2 · Google Calendar\n+3 more, send /status"
    expect(connectionChoices(reply, "pause")).toEqual([
      { id: "conn_1", label: "Gmail" },
      { id: "conn_2", label: "Google Calendar" },
    ])
    expect(connectionChoices(reply, "resume")).toEqual([])
    expect(connectionChoices(null, "pause")).toEqual([])
  })
})

describe("the Tools screen", () => {
  test("is an entry in More and lists the skills from /memory", async () => {
    api()
    renderApp("#/more")
    fireEvent.click(await screen.findByRole("link", { name: /Advanced/ }))
    await screen.findByRole("heading", { level: 1, name: "Advanced" })
    const skills = await screen.findByRole("region", { name: "Skills John can use" })
    expect(within(skills).getByText("Trip preps")).toBeInTheDocument()
    expect(within(skills).getByText("Bill reminders")).toBeInTheDocument()
    for (const name of ["Routines John learned from you", "Trusted sites for web answers", "Other programs"]) expect(section(name)).toBeInTheDocument()
  })

  test("skills: one labelled switch per row shows the state; off sends disable, on sends enable", async () => {
    const { calls } = api()
    await tools()
    const skills = section("Skills John can use")
    // No "On" chip next to a "Turn off" button: one switch, named by the skill, says it.
    expect(within(skills).queryByRole("button", { name: /^Turn o(n|ff)$/ })).toBeNull()
    expect(within(skills).queryByText("On")).toBeNull()
    const trip = within(skills).getByRole("switch", { name: "Trip preps" })
    const bills = within(skills).getByRole("switch", { name: "Bill reminders" })
    expect(trip).toHaveAttribute("aria-checked", "true")
    expect(bills).toHaveAttribute("aria-checked", "false")
    await go(trip, calls)
    await go(bills, calls)
    expect(text(calls)).toEqual(["/skills disable trip-preps", "/skills enable bill-reminders"])
    // The switch is the server's state: a click asks, it never flips before /memory says so.
    expect(trip).toHaveAttribute("aria-checked", "true")
  })

  test.each([
    ["off", "false", false],
    ["paused", "false", false],
    ["frozen", "false", true],
    ["on", "true", false],
  ] as const)("the learning switch reads the stored policy from /memory: %s", async (learning, checked, disabled) => {
    api({ "/memory": ok({ ...memory, learning }) })
    await tools()
    const sw = within(section("Skills John can use")).getByRole("switch", { name: "Learn new routines" })
    expect(sw).toHaveAttribute("aria-checked", checked)
    if (disabled) {
      expect(sw).toBeDisabled()
      expect(sw).toHaveAccessibleDescription(/Learning is frozen/)
    } else expect(sw).toBeEnabled()
  })

  test("learning is one switch: it starts on, turning it off runs and moves it, turning it on again is held", async () => {
    const { calls } = api()
    await tools()
    const skills = section("Skills John can use")
    expect(within(skills).queryByRole("button", { name: /learning/i })).toBeNull()
    const learning = within(skills).getByRole("switch", { name: "Learn new routines" })
    expect(learning).toHaveAccessibleDescription(/John drafts and tests new routines/)
    expect(learning).toHaveAttribute("aria-checked", "true")
    await go(learning, calls)
    await waitFor(() => expect(learning).toHaveAttribute("aria-checked", "false"))
    expect(text(calls)).toEqual(["/skills learning off"])
  })

  test("a held learning change keeps the switch where it was and shows the code card", async () => {
    const { calls } = api({ "POST /chat/messages": ok(answers.held) })
    await tools()
    const skills = section("Skills John can use")
    const learning = within(skills).getByRole("switch", { name: "Learn new routines" })
    await go(learning, calls)
    expect(await within(skills).findByTestId("confirmation-card")).toBeInTheDocument()
    expect(learning).toHaveAttribute("aria-checked", "true")
  })

  test("a held skill change shows the confirmation card and nothing is decided by the click", async () => {
    // AUDIT6 B8: the fixture's held card is the skill change that was asked for, not a site.
    const { calls } = mockApi({ ...ON, "POST /chat/messages": (call) => ok(toolAnswer((call.body as { text: string }).text)), "/confirmations": () => ok({ ...confirmations, items: [...confirmations.items, ...toolHeld] }) })
    await tools()
    const bills = within(section("Skills John can use")).getByRole("switch", { name: "Bill reminders" })
    fireEvent.click(bills)
    const card = await within(section("Skills John can use")).findByTestId("confirmation-card")
    expect(card).toHaveTextContent("Turn on the skill")
    expect(within(card).getByText("Bill reminders")).toBeInTheDocument()
    expect(card).not.toHaveTextContent("trusted sites")
    expect(posts(calls)).toHaveLength(1)
    expect(bills).toHaveAttribute("aria-checked", "false")
  })

  test("routines: one Show button, and the archived checkbox adds the archived ones", async () => {
    const { calls } = api()
    await tools()
    const workflows = section("Routines John learned from you")
    await go(within(workflows).getByRole("button", { name: "Show my routines" }), calls)
    fireEvent.click(within(workflows).getByRole("checkbox", { name: "Include archived routines" }))
    await go(within(workflows).getByRole("button", { name: "Show my routines" }), calls)
    expect(text(calls)).toEqual(["/workflows", "/workflows all"])
  })

  test("workflows: list shows the reply as text; on, off, pin send their lines; delete asks first", async () => {
    const reply = "Workflows John learned:\nweekly-digest"
    const { calls } = api({ "POST /chat/messages": ok({ ...answers.command, reply }) })
    await tools()
    const workflows = section("Routines John learned from you")
    await go(within(workflows).getByRole("button", { name: "Show my routines" }), calls)
    await waitFor(() => expect(within(workflows).getByRole("status")).toHaveTextContent("weekly-digest"))
    const name = within(workflows).getByLabelText(/Routine name/)
    for (const label of ["Turn on", "Turn off", "Pin"]) expect(within(workflows).getByRole("button", { name: label })).toBeDisabled()
    type(name, "weekly-digest")
    for (const label of ["Turn on", "Turn off", "Pin"]) await go(within(workflows).getByRole("button", { name: label }), calls)
    fireEvent.click(within(workflows).getByRole("button", { name: "Delete" }))
    expect(text(calls)).toHaveLength(4)
    await go(within(workflows).getByRole("button", { name: "Yes, delete it" }), calls)
    expect(text(calls)).toEqual([
      "/workflows",
      "/workflows on weekly-digest",
      "/workflows off weekly-digest",
      "/workflows pin weekly-digest",
      "/workflows delete weekly-digest",
    ])
  })

  const ROUTINES = [
    "Workflows · routines John AI learned from what you asked",
    "",
    "✓ 2 learned, 1 on.",
    "",
    "  weekly-digest · reads · active · last used 3 Dec · 4 uses",
    "  book-gym · changes · off · pinned · last used never · 0 uses",
    "",
    "/workflows <name> shows one; /workflows off|on|delete|pin|unpin <name> changes it.",
  ].join("\n")

  test("AUDIT6 B3: the routine list is rows in words, each with its own Turn on/off, Pin and Delete", async () => {
    const { calls } = api({ "POST /chat/messages": ok({ ...answers.command, reply: ROUTINES }) })
    await tools()
    const workflows = section("Routines John learned from you")
    await go(within(workflows).getByRole("button", { name: "Show my routines" }), calls)
    const rows = await within(workflows).findAllByRole("listitem")
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent("Weekly digest")
    expect(rows[0]).toHaveTextContent("On")
    expect(rows[1]).toHaveTextContent("Book gym")
    expect(rows[1]).toHaveTextContent("Pinned")
    expect(within(workflows).queryByText(/weekly-digest · reads/)).toBeNull()
    expect(within(workflows).queryByLabelText(/Routine name/)).toBeNull()
    await go(within(workflows).getByRole("button", { name: "Turn off Weekly digest" }), calls)
    await go(within(workflows).getByRole("button", { name: "Turn on Book gym" }), calls)
    await go(within(workflows).getByRole("button", { name: "Pin Weekly digest" }), calls)
    expect(within(workflows).queryByRole("button", { name: "Pin Book gym" })).toBeNull()
    fireEvent.click(within(workflows).getByRole("button", { name: "Delete Book gym" }))
    await go(within(workflows).getByRole("button", { name: "Yes, delete it" }), calls)
    expect(text(calls).filter((l) => l !== "/workflows")).toEqual([
      "/workflows off weekly-digest",
      "/workflows on book-gym",
      "/workflows pin weekly-digest",
      "/workflows delete book-gym",
    ])
  })

  test("AUDIT6 B3: a line that is not the router's row shape is not read as a routine", () => {
    expect(parseWorkflowRows("  weekly-digest\n  two words · reads · active · 1 uses\n  x · reads · active")).toEqual([])
  })

  test("AUDIT6 B3: the sites and programs buttons say why they are off", async () => {
    api()
    await tools()
    for (const name of ["Trusted sites for web answers", "Other programs"]) {
      expect(within(section(name)).getAllByText("Fill in the field above to use these buttons.").length).toBeGreaterThan(0)
    }
    type(within(section("Other programs")).getByLabelText(/Program/), "notes-demo")
    expect(within(section("Other programs")).queryByText("Fill in the field above to use these buttons.")).toBeNull()
  })

  test("a delete that is cancelled, or whose name changed, sends nothing", async () => {
    const { calls } = api()
    await tools()
    const workflows = section("Routines John learned from you")
    type(within(workflows).getByLabelText(/Routine name/), "old-trip")
    fireEvent.click(within(workflows).getByRole("button", { name: "Delete" }))
    fireEvent.click(within(workflows).getByRole("button", { name: "Cancel" }))
    expect(within(workflows).queryByRole("button", { name: "Yes, delete it" })).toBeNull()
    expect(posts(calls)).toEqual([])
  })

  test("sites: add sends the exact line and shows the proposal card; remove and refresh send theirs", async () => {
    const { calls } = api({ "POST /chat/messages": ok(answers.held) })
    await tools()
    const sites = section("Trusted sites for web answers")
    type(within(sites).getByLabelText("Address"), "https://docs.example.org")
    type(within(sites).getByLabelText(/Pages/), "/guides /api")
    await go(within(sites).getByRole("button", { name: "Add" }), calls)
    expect(await within(sites).findByTestId("confirmation-card")).toBeInTheDocument()
    await go(within(sites).getByRole("button", { name: "Read every site again" }), calls)
    type(within(sites).getByLabelText("Web site"), "docs.example.org")
    await go(within(sites).getByRole("button", { name: "Remove" }), calls)
    await go(within(sites).getByRole("button", { name: "Refresh" }), calls)
    await go(within(sites).getByRole("button", { name: "Show the sites John may read" }), calls)
    expect(text(calls)).toEqual([
      "/sites add https://docs.example.org /guides /api",
      "/sites refresh",
      "/sites remove docs.example.org",
      "/sites refresh docs.example.org",
      "/sites",
    ])
  })

  test("a path that does not start with / keeps Add off", async () => {
    const { calls } = api()
    await tools()
    const sites = section("Trusted sites for web answers")
    type(within(sites).getByLabelText("Address"), "https://docs.example.org")
    type(within(sites).getByLabelText(/Pages/), "guides")
    expect(within(sites).getByRole("button", { name: "Add" })).toBeDisabled()
    expect(posts(calls)).toEqual([])
  })

  test("MCP: list, show, turn a tool off, turn a server off", async () => {
    const { calls } = api()
    await tools()
    const mcp = section("Other programs")
    await go(within(mcp).getByRole("button", { name: "Show the programs" }), calls)
    type(within(mcp).getByLabelText(/Program/), "notes-demo")
    expect(within(mcp).getByRole("button", { name: "Turn tool off" })).toBeDisabled()
    await go(within(mcp).getByRole("button", { name: "Show" }), calls)
    type(within(mcp).getByLabelText(/Action/), "search")
    await go(within(mcp).getByRole("button", { name: "Turn tool off" }), calls)
    await go(within(mcp).getByRole("button", { name: "Turn server off" }), calls)
    expect(text(calls)).toEqual(["/mcp", "/mcp notes-demo", "/mcp disable notes-demo search", "/mcp off notes-demo"])
  })

  test("with the commands route waiting, the controls say so and send nothing", async () => {
    const { calls } = mockApi({ "/memory": ok((await import("@/api/fixtures")).memory) })
    renderApp("#/more/tools")
    await screen.findByText("Trip preps")
    expect(screen.queryByRole("button", { name: /^Show (my routines|the sites|the programs)/ })).toBeNull()
    expect(screen.getAllByText(/coming in the next update/).length).toBeGreaterThan(0)
    expect(posts(calls)).toEqual([])
  })

  test("a lan session reads the list and has no controls", async () => {
    const { calls } = mockApi({ ...withFeatures(ALL, { origin: "lan" }), "/confirmations": ok(confirmations) })
    renderApp("#/more/tools")
    await screen.findByText("Trip preps")
    expect(screen.getByRole("switch", { name: "Trip preps" })).toBeDisabled() // read-only state
    expect(screen.queryByRole("switch", { name: "Learn new routines" })).toBeNull()
    expect(screen.queryByRole("button", { name: /^Show (my routines|the sites|the programs)/ })).toBeNull()
    expect(posts(calls)).toEqual([])
    expect(me.origin).toBe("loopback")
  })
})

describe("the Sources controls", () => {
  async function sources() {
    renderApp("#/more/sources")
    await screen.findByRole("heading", { level: 1, name: "Sources" })
    return await screen.findByRole("region", { name: "Source controls" })
  }

  test("Test sends the source's key", async () => {
    const { calls } = api()
    const controls = await sources()
    await go(within(controls).getByRole("button", { name: "Check that Gmail works" }), calls)
    await go(within(controls).getByRole("button", { name: "Check that Calendar works" }), calls)
    expect(text(calls)).toEqual(["/sources test gmail", "/sources test calendar"])
  })

  test("Test is offered only for the sources the server can test", async () => {
    // `/sources test` knows gmail, calendar and whatsapp; Telegram and watched sites are refused.
    const row = (name: string) => ({ name, state: "ok", last_sync_at: null, next_due_at: null, problem: null, fix: null })
    mockApi({ ...ON, "/sources": ok({ schema: 1, sources: ["Gmail", "Calendar", "WhatsApp", "Telegram", "Leho", "Course portal"].map(row) }) })
    const controls = await sources()
    const names = within(controls)
      .getAllByRole("button", { name: /^Check that / })
      .map((b) => b.textContent)
    expect(names).toEqual(["Check that Gmail works", "Check that Calendar works", "Check that WhatsApp works"])
  })

  test("Pause asks the router for its choices, then sends the chosen connection's own line", async () => {
    const reply = "Send /pause <connection id> to stop.\n\n/pause conn_gmail01 · Gmail\n/pause conn_cal01 · Google Calendar"
    const { calls } = api({
      "POST /chat/messages": (call) =>
        ok({ ...answers.command, reply: (call.body as { text: string }).text === "/pause" ? reply : "Paused Gmail." }),
    })
    const controls = await sources()
    fireEvent.click(within(controls).getByRole("button", { name: "Pause reading" }))
    const choice = await within(controls).findByRole("button", { name: "Gmail" })
    fireEvent.click(choice)
    await waitFor(() => expect(text(calls)).toHaveLength(2))
    expect(text(calls)).toEqual(["/pause", "/pause conn_gmail01"])
    expect(within(controls).queryByRole("button", { name: "Google Calendar" })).toBeNull()
  })

  test("Resume names its own choices, and says so when none is paused", async () => {
    const { calls } = api({
      "POST /chat/messages": (call) =>
        ok({ ...answers.command, reply: (call.body as { text: string }).text === "/resume" ? "No connection is paused right now." : "x" }),
    })
    const controls = await sources()
    fireEvent.click(within(controls).getByRole("button", { name: "Start reading again" }))
    expect(await within(controls).findByText("No source is paused.")).toBeInTheDocument()
    expect(text(calls)).toEqual(["/resume"])
  })

  test("Senders: list, exclude (asked first), include (held, shows the card)", async () => {
    const { calls } = api({
      "POST /chat/messages": (call) => ok((call.body as { text: string }).text.startsWith("/sources include") ? answers.held : answers.command),
    })
    const controls = await sources()
    await go(within(controls).getByRole("button", { name: "Show excluded senders" }), calls)
    const address = within(controls).getByLabelText(/Email or @company/)
    type(address, "@news.example.com")
    fireEvent.click(within(controls).getByRole("button", { name: "Exclude" }))
    expect(text(calls)).toEqual(["/sources senders"])
    await go(within(controls).getByRole("button", { name: "Yes, exclude" }), calls)
    await go(within(controls).getByRole("button", { name: "Include again" }), calls)
    expect(await within(controls).findByTestId("confirmation-card")).toBeInTheDocument()
    expect(text(calls)).toEqual([
      "/sources senders",
      "/sources exclude-sender @news.example.com",
      "/sources include-sender @news.example.com",
    ])
  })

  test("AUDIT6 B2: a tool line answers inline only, with no toast", async () => {
    const { calls } = api({ "POST /chat/messages": ok({ ...answers.command, reply: "No senders are excluded." }) })
    const controls = await sources()
    await go(within(controls).getByRole("button", { name: "Show excluded senders" }), calls)
    expect(await within(controls).findByText("No senders are excluded.")).toBeInTheDocument()
    expect(document.querySelector(".hy-toast")).toBeNull()
  })

  test("with the commands route waiting there are no controls to press", async () => {
    const { calls } = mockApi()
    const controls = await sources()
    expect(within(controls).queryByRole("button", { name: "Pause reading" })).toBeNull()
    expect(posts(calls)).toEqual([])
  })
})
