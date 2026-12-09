import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { me, resetSetupFixtures, setupHeld } from "@/api/fixtures"
import { setupTiming } from "@/api/setup"
import { mockApi, ok, posts, renderApp, type Call } from "@/test/helpers"

// APP-7c: the Setup screens (AD-40 rules 0, 2, 3, 4, 5) against docs/slices/APP-7-setup-contract.md.

// A synthetic, made-up value; the point is that it never shows up anywhere but its one request.
const KEY = "sk-test-not-a-real-key-0123456789" // pragma: allowlist secret

/** The held setup items, as `/confirmations` serves them with `?fixtures=all`. */
const held = { "/confirmations": () => ok({ schema: 1, items: [...setupHeld] }) }

const setupCalls = (calls: Call[]) => calls.filter((c) => c.path.startsWith("/setup"))

afterEach(() => {
  vi.useRealTimers()
})

beforeEach(() => {
  resetSetupFixtures()
  setupTiming.pollMs = 1
})

describe("the Setup hub", () => {
  test("shows the four essentials first, in plain words, each with one button", async () => {
    mockApi()
    renderApp("#/more/setup")
    const list = await screen.findByTestId("setup-essentials")
    expect(within(list).getByRole("heading", { name: "3 things still to set up" })).toBeInTheDocument()
    const rows = within(list).getAllByRole("listitem")
    expect(rows.map((r) => r.querySelector("b")?.textContent)).toEqual([
      "Connect email and calendar",
      "Link WhatsApp",
      "Link Telegram",
      "Where John thinks",
    ])
    expect(rows.map((r) => within(r).getAllByRole("link").length)).toEqual([1, 1, 1, 1])
    expect(within(rows[0] as HTMLElement).getByRole("link", { name: "Connect Gmail" })).toHaveAttribute("href", "#/more/setup/google")
    expect(within(rows[3] as HTMLElement).getByRole("link", { name: "Change: Where John thinks" })).toHaveAttribute("href", "#/more/setup/thinks")
    // The title's count is the number of rows marked "To do"; the done row says "Done".
    expect(rows.map((r) => within(r).queryByText(/^(Done|To do)$/)?.textContent)).toEqual(["To do", "To do", "To do", "Done"])
    // WhatsApp reads every chat; the owner picks the ones to leave out (setup.md section 3).
    expect(list.textContent).not.toMatch(/chats you choose/)
    expect(within(rows[1] as HTMLElement).getByText(/except any you choose to leave out/)).toBeInTheDocument()
    expect(screen.getByText(/Set these up one at a time/)).toBeInTheDocument()
    expect(screen.queryByText(/Four things/)).toBeNull()
    // One accent: only the next thing to do is the primary button.
    expect(list.querySelectorAll(".hy-btn--primary")).toHaveLength(1)
    // No technical words on the hub.
    expect(list.textContent).not.toMatch(/OAuth|[Cc]lient|[Bb]ridge|MCP|john [a-z]/)
  })

  test("in the demo, Gmail is not offered and the count matches the rows that remain", async () => {
    mockApi({ "/me": ok({ ...me, mode: "fixture" }) })
    renderApp("#/more/setup")
    const list = await screen.findByTestId("setup-essentials")
    expect(within(list).getByRole("heading", { name: "2 things still to set up" })).toBeInTheDocument()
    expect(within(list).getAllByRole("listitem").map((r) => r.querySelector("b")?.textContent)).toEqual(["Link WhatsApp", "Link Telegram", "Where John thinks"])
    expect(within(list).queryByRole("link", { name: "Connect Gmail" })).toBeNull()
    expect(within(list).getByText(/not available in the demo/)).toBeInTheDocument()
  })

  test("Advanced is collapsed by default and holds keys, other programs, the service, backups, updates, the check-up and the export", async () => {
    mockApi()
    renderApp("#/more/setup")
    const toggle = await screen.findByRole("button", { name: /Advanced/ })
    expect(toggle).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByRole("link", { name: /Keys/ })).toBeNull()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute("aria-expanded", "true")
    const nav = screen.getByRole("navigation", { name: "Advanced settings" })
    for (const name of ["Keys", "Other programs", "Start with Windows", "Backups", "Updates", "Check John works", "Save your memories"]) {
      expect(within(nav).getByText(name)).toBeInTheDocument()
    }
    expect(screen.getByTestId("setup-steps")).toBeInTheDocument()
  })

  test("Today shows the setup line on the computer while an essential is left, and hides it on request", async () => {
    mockApi()
    renderApp("#/today")
    const banner = await screen.findByTestId("setup-banner")
    expect(banner).toHaveTextContent("John is not fully set up yet: 3 things left.")
    fireEvent.click(within(banner).getByRole("button", { name: "Hide for now" }))
    expect(screen.queryByTestId("setup-banner")).toBeNull()
  })
})

describe("on a paired phone", () => {
  test("Setup is absent from More, its screen only says to use the computer, and no setup route is read", async () => {
    const { calls } = mockApi({ "/me": ok({ ...me, origin: "lan" }) })
    renderApp("#/more")
    const nav = await screen.findByRole("navigation", { name: "More" })
    await act(async () => new Promise((resolve) => window.setTimeout(resolve, 50))) // /me applied
    expect(within(nav).queryByText("Setup")).toBeNull()
    window.location.hash = "#/more/setup/thinks"
    expect(await screen.findByText("Do this on the computer. Setup only opens there.")).toBeInTheDocument()
    expect(screen.queryByRole("radio")).toBeNull()
    window.location.hash = "#/today"
    await act(async () => new Promise((resolve) => window.setTimeout(resolve, 50)))
    expect(screen.queryByTestId("setup-banner")).toBeNull()
    expect(setupCalls(calls)).toEqual([])
  })
})

describe("keys are write-only", () => {
  test("the value goes in its one request, the field is cleared, and it is never in the DOM or any other request", async () => {
    const { calls } = mockApi()
    renderApp("#/more/setup/keys")
    const field = await screen.findByLabelText("Telegram bot token")
    expect(field).toHaveAttribute("type", "password")
    fireEvent.change(field, { target: { value: KEY } })
    await act(async () => {
      fireEvent.click(within(screen.getByTestId("secret-telegram_token")).getByRole("button", { name: "Save" }))
    })
    expect(await screen.findByText("Saved")).toBeInTheDocument()
    expect(field).toHaveValue("")
    const carrying = calls.filter((c) => JSON.stringify(c).includes(KEY))
    expect(carrying.map((c) => `${c.method} ${c.path}`)).toEqual(["POST /setup/secrets/telegram_token"])
    expect(carrying[0]?.body).toEqual({ value: KEY })
    expect(document.body.innerHTML).not.toContain(KEY)
    expect(window.location.href).not.toContain(KEY)
  })

  test("replacing a stored Claude key opens the confirmation card, not Saved, and the value is not shown", async () => {
    const item = {
      id: "set_key1",
      kind: "command",
      confirm_with: "code",
      asked_in: "app",
      turn_id: null,
      task_id: null,
      preview: [{ t: "fixed", origin: null, text: "Replace the stored Claude key with the one you just typed.", altered: false }],
      digest: `sha256:${"d4".repeat(32)}`,
      expires_at: "2099-01-01T00:00:00Z",
    }
    mockApi({
      "POST /setup/secrets/claude_key": { status: 202, body: { schema: 1, confirmation_id: "set_key1" } },
      "GET /confirmations": ok({ schema: 1, items: [item] }),
    })
    renderApp("#/more/setup/keys")
    const field = await screen.findByLabelText(/Claude/)
    fireEvent.change(field, { target: { value: KEY } })
    await act(async () => {
      fireEvent.click(within(screen.getByTestId("secret-claude_key")).getByRole("button", { name: "Save" }))
    })
    expect(await screen.findByTestId("held-card")).toBeInTheDocument()
    expect(screen.queryByText("Saved")).toBeNull()
    expect(document.body.innerHTML).not.toContain(KEY)
  })

  test("an empty field sends nothing", async () => {
    const { calls } = mockApi()
    renderApp("#/more/setup/keys")
    fireEvent.click(within(await screen.findByTestId("secret-claude_key")).getByRole("button", { name: "Save" }))
    await act(async () => new Promise((resolve) => window.setTimeout(resolve, 20)))
    expect(posts(calls)).toEqual([])
  })
})

describe("Where John thinks", () => {
  test("two plain choices; Claude shows the disclosure and asks for the key before it can be chosen", async () => {
    const { calls } = mockApi(held)
    renderApp("#/more/setup/thinks")
    expect(await screen.findByTestId("thinks-current")).toHaveTextContent("Right now: On this computer (private, free)")
    const local = screen.getByRole("radio", { name: /On this computer \(private, free\)/ })
    const hosted = screen.getByRole("radio", { name: /Claude by Anthropic \(smarter, costs money, your messages leave this computer\)/ })
    expect(local).toBeChecked()
    expect(screen.queryByTestId("hosted-disclosure")).toBeNull()
    fireEvent.click(hosted)
    expect(screen.getByTestId("hosted-disclosure")).toHaveTextContent("sent to Anthropic")
    const use = screen.getByRole("button", { name: "Use Claude" })
    expect(use).toBeDisabled()
    expect(posts(calls)).toEqual([])

    fireEvent.change(screen.getByLabelText("Your Claude key"), { target: { value: KEY } })
    await act(async () => {
      fireEvent.click(within(screen.getByTestId("secret-claude_key")).getByRole("button", { name: "Save" }))
    })
    await waitFor(() => expect(screen.getByRole("button", { name: "Use Claude" })).toBeEnabled())
    expect(document.body.innerHTML).not.toContain(KEY)

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Use Claude" }))
    })
    const settingsWrite = posts(calls).find((c) => c.path === "/setup/settings")
    expect(settingsWrite?.body).toEqual({ provider: "anthropic" })
    expect(JSON.stringify(settingsWrite)).not.toContain(KEY)
    // The switch waits for the confirmation card, with one plain sentence of what happens.
    const card = await screen.findByTestId("confirmation-card")
    expect(card).toHaveTextContent("John will think with Claude by Anthropic")
    expect(screen.getByTestId("held-what")).toHaveTextContent("sends the messages it reads to Anthropic")
    expect(screen.getByTestId("thinks-current")).toHaveTextContent("On this computer")
  })

  test("after the switch is confirmed, the header says Claude and Restart John asks first", async () => {
    mockApi(held)
    renderApp("#/more/setup/thinks")
    fireEvent.click(await screen.findByRole("radio", { name: /Claude by Anthropic/ }))
    fireEvent.change(screen.getByLabelText("Your Claude key"), { target: { value: KEY } })
    await act(async () => {
      fireEvent.click(within(screen.getByTestId("secret-claude_key")).getByRole("button", { name: "Save" }))
    })
    await waitFor(() => expect(screen.getByRole("button", { name: "Use Claude" })).toBeEnabled())
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Use Claude" }))
    })
    await screen.findByTestId("confirmation-card")
    // The owner's Yes, as the card sends it (the code step is the card's own, tested elsewhere).
    const id = setupHeld[0]?.id ?? ""
    await act(async () => {
      await fetch(`/api/v1/confirmations/${id}`, { method: "POST", body: JSON.stringify({ answer: "yes" }) })
    })
    const { refreshAll } = await import("@/api/useResource")
    act(() => refreshAll())
    await waitFor(() => expect(screen.getByTestId("thinks-current")).toHaveTextContent("Right now: Claude by Anthropic"))
    expect(document.body.textContent).toContain("Claude")
    const restart = await screen.findByTestId("restart")
    await act(async () => {
      fireEvent.click(within(restart).getByRole("button", { name: "Restart John" }))
    })
    expect((await screen.findAllByTestId("held-what")).map((e) => e.textContent)).toContain(
      "John stops and starts again; it is back in about a minute.",
    )
  })

  test("a declined switch leaves John on this computer and Use Claude can be asked again", async () => {
    mockApi({ ...held, "GET /setup/settings": () => ok({ schema: 1, home_airport: null, provider: "local", hosted_disclosure: "x", claude_key_stored: true }) })
    renderApp("#/more/setup/thinks")
    fireEvent.click(await screen.findByRole("radio", { name: /Claude by Anthropic/ }))
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Use Claude" }))
    })
    await screen.findByTestId("confirmation-card")
    await act(async () => {
      await fetch(`/api/v1/confirmations/${setupHeld[0]?.id ?? ""}`, { method: "POST", body: JSON.stringify({ answer: "no" }) })
    })
    expect(screen.getByTestId("thinks-current")).toHaveTextContent("On this computer")
    expect(screen.getByRole("button", { name: "Use Claude" })).toBeEnabled()
  })

  test("back to this computer: {saved, restart_needed} shows Restart John, which is confirmed", async () => {
    const { calls } = mockApi({
      ...held,
      "/setup/settings": () => ok({ schema: 1, home_airport: "BRU", provider: "anthropic", hosted_disclosure: "x", claude_key_stored: true }),
      "POST /setup/settings": () => ok({ schema: 1, saved: true, restart_needed: true }),
    })
    renderApp("#/more/setup/thinks")
    fireEvent.click(await screen.findByRole("radio", { name: /On this computer/ }))
    expect(screen.queryByTestId("hosted-disclosure")).toBeNull()
    expect(screen.getByTestId("thinks-what")).toHaveTextContent("nothing leaves it")
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Use this computer" }))
    })
    const restart = await screen.findByTestId("restart")
    expect(posts(calls).map((c) => c.path)).toEqual(["/setup/settings"])
    await act(async () => {
      fireEvent.click(within(restart).getByRole("button", { name: "Restart John" }))
    })
    expect(posts(calls).map((c) => c.path)).toEqual(["/setup/settings", "/setup/restart"])
    expect(await screen.findByTestId("confirmation-card")).toHaveTextContent("Restart John AI")
  })

  test("{saved: true} alone needs no restart", async () => {
    mockApi({
      ...held,
      "/setup/settings": () => ok({ schema: 1, home_airport: null, provider: "anthropic", hosted_disclosure: "x" }),
      "POST /setup/settings": () => ok({ schema: 1, saved: true }),
    })
    renderApp("#/more/setup/thinks")
    fireEvent.click(await screen.findByRole("radio", { name: /On this computer/ }))
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Use this computer" }))
    })
    await act(async () => new Promise((resolve) => window.setTimeout(resolve, 30)))
    expect(screen.queryByTestId("restart")).toBeNull()
  })
})

describe("WhatsApp", () => {
  test("draws the QR from the job's result.qr, and stops polling once linked", async () => {
    const { calls } = mockApi()
    renderApp("#/more/setup/whatsapp")
    fireEvent.click(await screen.findByRole("button", { name: "Show the code" }))
    const panel = await screen.findByTestId("whatsapp-pairing")
    const qr = await within(panel).findByRole("img", { name: "Code to scan with WhatsApp" })
    expect(qr.querySelector("path")?.getAttribute("d")).toMatch(/^M\d/)
    // The QR text is only drawn, never printed.
    expect(document.body.textContent).not.toContain("2@sample")
    expect(await within(panel).findByText("WhatsApp is linked", {}, { timeout: 4000 })).toBeInTheDocument()
    const polls = calls.filter((c) => c.path.startsWith("/setup/jobs/")).length
    await act(async () => new Promise((resolve) => window.setTimeout(resolve, 50)))
    expect(calls.filter((c) => c.path.startsWith("/setup/jobs/")).length).toBe(polls)
    expect(within(panel).queryByRole("img")).toBeNull()
    expect(within(panel).getByRole("link", { name: "Choose the chats John reads" })).toHaveAttribute("href", "#/more/setup/whatsapp-chats")
  })

  test("a failed pairing job says so and offers to try again", async () => {
    mockApi({
      "/setup/jobs/job_whatsapp_pair_1": ok({ schema: 1, job_id: "job_whatsapp_pair_1", kind: "whatsapp_pair", state: "failed", detail: null, result: null }),
    })
    renderApp("#/more/setup/whatsapp")
    fireEvent.click(await screen.findByRole("button", { name: "Show the code" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("That step did not finish.")
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument()
  })

  test("forgetting a chat opens the card, and nothing is erased before Yes", async () => {
    const { calls } = mockApi(held)
    renderApp("#/more/setup/whatsapp-chats")
    fireEvent.click(await screen.findByRole("button", { name: "Forget what John kept from Five-a-side football" }))
    expect(await screen.findByTestId("confirmation-card")).toBeInTheDocument()
    expect(screen.getByTestId("held-what")).toHaveTextContent("erases everything it kept from that chat")
    expect(posts(calls).map((c) => [c.path, c.body])).toEqual([["/setup/whatsapp/chats/chat_football01", { excluded: true, forget: true }]])
  })
})

describe("the other confirmed routes open the card with one plain sentence", () => {
  test("Telegram approval", async () => {
    mockApi(held)
    renderApp("#/more/setup/telegram")
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }))
    expect(await screen.findByTestId("confirmation-card")).toHaveTextContent("Pair the Telegram account")
    expect(screen.getByTestId("held-what")).toHaveTextContent("can then talk to John")
  })

  test("Telegram without a bot names the step that creates it, not a bot to message", async () => {
    mockApi({ "/setup/telegram/pairing": ok({ schema: 1, requests: [], paired: null, bot: false }) })
    renderApp("#/more/setup/telegram")
    expect(await screen.findByTestId("telegram-no-bot")).toHaveTextContent("John has no Telegram bot yet")
    expect(screen.getByText("john onboard telegram")).toBeInTheDocument()
    expect(screen.queryByText("No requests waiting.")).toBeNull()
  })

  test("Start with Windows", async () => {
    mockApi(held)
    renderApp("#/more/setup/service")
    fireEvent.click(await screen.findByRole("button", { name: "Start with Windows" }))
    expect(await screen.findByTestId("confirmation-card")).toHaveTextContent("Install the Windows service")
    expect(screen.getByTestId("held-what")).toHaveTextContent("start by itself each time you sign in")
  })

  test("Update", async () => {
    mockApi(held)
    renderApp("#/more/setup/update")
    fireEvent.click(await screen.findByRole("button", { name: "Update to 2.7.0" }))
    expect(await screen.findByTestId("confirmation-card")).toHaveTextContent("Update John AI from 2.6.2 to 2.7.0")
    expect(screen.getByTestId("held-what")).toHaveTextContent("downloads the new version")
  })

  test("Update reads the check once and again only on Check again, never on the poll interval", async () => {
    vi.useFakeTimers({ toFake: ["setInterval"] }) // the 5 s poll is fake; waitFor keeps real timers
    const { calls } = mockApi(held)
    renderApp("#/more/setup/update")
    await screen.findByRole("button", { name: "Update to 2.7.0" })
    const reads = () => calls.filter((c) => c.path === "/setup/update" && c.method === "GET").length
    expect(reads()).toBe(1)
    act(() => {
      vi.advanceTimersByTime(30_000)
    })
    expect(reads()).toBe(1)
    fireEvent.click(screen.getByRole("button", { name: "Check again" }))
    await waitFor(() => expect(reads()).toBe(2))
  })

  test("Add a program: the card shows the exact command; its secret variable is a write-only field", async () => {
    const { calls } = mockApi(held)
    renderApp("#/more/setup/mcp")
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "notes" } })
    fireEvent.change(screen.getByLabelText("Command"), { target: { value: "notes-server\n--stdio" } })
    fireEvent.change(screen.getByLabelText("Secret settings (optional)"), { target: { value: "NOTES_TOKEN" } })
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Add a program" }))
    })
    expect(await screen.findByTestId("confirmation-card")).toHaveTextContent("notes-server --stdio")
    expect(posts(calls)[0]?.body).toEqual({ name: "notes", command: ["notes-server", "--stdio"], env: {}, secret_env: ["NOTES_TOKEN"] })
    expect(screen.getByLabelText("NOTES_TOKEN")).toHaveAttribute("type", "password")
  })

  test("Disconnect names the account and whether the Google sign-in goes", async () => {
    mockApi(held)
    renderApp("#/more/setup/google")
    fireEvent.click(await screen.findByLabelText("Also remove the Google sign-in from this computer"))
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }))
    expect(await screen.findByTestId("confirmation-card")).toHaveTextContent("remove the Google sign-in")
    expect(screen.getByTestId("held-what")).toHaveTextContent("removes the Google sign-in from this computer")
  })
})

describe("AUDIT6 B1: disconnect sends the key the server accepts", () => {
  const realSources = ok({
    schema: 1,
    sources: ["Gmail", "Google Calendar", "WhatsApp", "Telegram"].map((name) => ({ name, state: "ok", last_sync_at: null, next_due_at: null, problem: null, fix: null })),
  })

  test("only disconnectable sources are offered; Gmail and Google Calendar post their keys", async () => {
    const { calls } = mockApi({ "/sources": realSources })
    renderApp("#/more/setup/google")
    const select = await screen.findByLabelText("Which one")
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["Gmail", "Google Calendar", "WhatsApp"])
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Disconnect" }))
    })
    await waitFor(() => expect(posts(calls).some((c) => c.path === "/setup/sources/gmail/disconnect")).toBe(true))
    fireEvent.change(select, { target: { value: "calendar" } })
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Disconnect" }))
    })
    await waitFor(() => expect(posts(calls).some((c) => c.path === "/setup/sources/calendar/disconnect")).toBe(true))
  })

  test("the fixture refuses a display name like the server does", async () => {
    const { fixtureRoute } = await import("@/api/fixtures")
    expect(fixtureRoute("POST", "/setup/sources/Gmail/disconnect", {})?.status).toBe(404)
    expect(fixtureRoute("POST", "/setup/sources/gmail/disconnect", {})?.status).toBe(202)
  })
})

describe("AUDIT6 B4/B5: the maintenance buttons say what they did", () => {
  test("the mail button says it applies the sender list and lets mail go for good", async () => {
    mockApi()
    renderApp("#/more/setup/google")
    expect((await screen.findAllByText("Apply my sender list")).length).toBeGreaterThan(0)
    expect(screen.getByRole("button", { name: "Apply now" })).toBeInTheDocument()
    expect(screen.queryByText("Check the mail again")).toBeNull()
  })

  test("Update: Check again then shows when it was checked", async () => {
    mockApi(held)
    renderApp("#/more/setup/update")
    await screen.findByRole("button", { name: "Update to 2.7.0" })
    expect(screen.queryByText(/^Checked at /)).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "Check again" }))
    expect(await screen.findByText(/^Checked at \d{2}:\d{2}/)).toBeInTheDocument()
  })
})

describe("jobs", () => {
  test("the check-up shows progress on the button, then each result", async () => {
    mockApi()
    renderApp("#/more/setup/doctor")
    fireEvent.click(await screen.findByRole("button", { name: "Run the checks" }))
    const results = await screen.findByRole("list", { name: "Check results" })
    expect(within(results).getAllByRole("listitem")).toHaveLength(5)
    expect(within(results).getByText("Needs a fix")).toBeInTheDocument()
  })

  test("a lost job says to start again", async () => {
    mockApi({ "/setup/jobs/job_backup_1": { status: 404, body: { schema: 1, error: { category: "job_not_found", message: "" } } } })
    renderApp("#/more/setup/backups")
    fireEvent.click(await screen.findByRole("button", { name: "Make a backup" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("John lost track of that step. Start it again.")
  })

  test("a desktop_only refusal says to use the computer", async () => {
    mockApi({ "POST /setup/doctor": { status: 403, body: { schema: 1, error: { category: "desktop_only", message: "" } } } })
    renderApp("#/more/setup/doctor")
    fireEvent.click(await screen.findByRole("button", { name: "Run the checks" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("Do this on the computer.")
  })
})
