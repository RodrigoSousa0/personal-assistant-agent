import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { afterEach, describe, expect, test, vi } from "vitest"
import { status } from "@/api/fixtures"
import { failure, mockApi, ok, renderApp, withFeatures } from "@/test/helpers"

// Acceptance 17: More, with the status, the checks line and "this browser".

afterEach(() => {
  vi.restoreAllMocks()
})

describe("More", () => {
  const done = ok({ schema: 1, sections: ["google", "whatsapp", "telegram", "model"].map((name) => ({ name, title: name, state: "done", next: null })) })
  const titles = (nav: HTMLElement) => within(nav).getAllByRole("link").map((a) => a.querySelector(".font-medium")?.textContent)

  test("lists status, sources, what John did, settings, this device's data and about", async () => {
    const { calls } = mockApi({ "/setup/onboarding": done })
    renderApp("#/more")
    const nav = await screen.findByRole("navigation", { name: "More" })
    await within(nav).findByText("Devices") // loopback only: shown once /me says so
    await waitFor(() => expect(calls.some((c) => c.path === "/setup/onboarding")).toBe(true))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(titles(nav)).toEqual([
      "John's status",
      "Sources",
      "Advanced",
      "What John did",
      "Devices",
      "Settings",
      "Setup",
      "This device's data",
      "About",
    ])
    expect(within(nav).getByRole("link", { name: /This device's data/ })).toHaveTextContent("What this device keeps for John AI, and how to clear it")
  })

  test("while setup has steps left, Setup leads the list with its count", async () => {
    mockApi() // the fixture leaves three of the four essentials to do
    renderApp("#/more")
    const nav = await screen.findByRole("navigation", { name: "More" })
    await waitFor(() => expect(titles(nav)[0]).toBe("Setup"))
    const setup = within(nav).getByRole("link", { name: /Setup/ })
    expect(setup).toHaveTextContent("3 things still to set up")
    expect(titles(nav)).toHaveLength(9) // moved, not duplicated
  })

  test("Status renders from /status: the verdict in words, the runtime, last active and each fix as text", async () => {
    mockApi()
    renderApp("#/more/status")
    expect(await screen.findByTestId("verdict")).toHaveTextContent("Something needs fixing.")
    expect(screen.getByText("John is running")).toBeInTheDocument()
    expect(screen.getByText("Tue 24 Nov, 08:59")).toBeInTheDocument() // 07:59Z in Brussels
    expect(screen.getByText("A source refused the saved sign-in")).toBeInTheDocument()
    const fix = screen.getByText("john onboard google")
    expect(fix.tagName).toBe("CODE")
    expect(screen.getByText("sign in to Google again")).toBeInTheDocument()
    expect(screen.getByText("Suggestions are waiting for you")).toBeInTheDocument()
  })

  test("Status shows how John was tested when evidence is sent, and nothing when it is missing", async () => {
    mockApi()
    const first = renderApp("#/more/status")
    const block = await screen.findByTestId("tested")
    expect(within(block).getByText("How John was tested")).toBeInTheDocument()
    expect(within(block).getByText("29 of 30 runs valid")).toBeInTheDocument()
    expect(within(block).getByText("18 of 20")).toBeInTheDocument()
    expect(within(block).getByText("No such cases in this test")).toBeInTheDocument() // denominator 0 is never 0 percent
    first.unmount()

    mockApi({ "/status": ok({ ...status, evidence: undefined }) })
    renderApp("#/more/status")
    await screen.findByTestId("verdict")
    expect(screen.queryByTestId("tested")).toBeNull()
  })

  test("a status code the app has no words for reads as a plain sentence, never as the raw code", async () => {
    const odd = { ...status, problems: [{ area: "brand_new_area", code: "brand_new_code", fix: [] }] }
    mockApi({ "/status": ok(odd) })
    renderApp("#/more/status")
    expect(await screen.findByText("Something needs a look on the computer")).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/brand_new/)
  })

  test("the verdict has a word for each state, and a stopped John is said so", async () => {
    mockApi({ "/status": ok({ ...status, verdict: "ok", runtime: { state: "stopped", last_tick: null } }) })
    renderApp("#/more/status")
    expect(await screen.findByTestId("verdict")).toHaveTextContent("Everything is working.")
    expect(screen.getByText("John is not running")).toBeInTheDocument()
    expect(screen.getByText("Not active yet")).toBeInTheDocument()
  })

  test("the checks line shows while /checks answers 404", async () => {
    mockApi({ ...withFeatures([], { origin: "lan" }), "/checks": failure(404, "invalid_input", "Not found.") })
    renderApp("#/more/status")
    expect(await screen.findByText("For the full checks, use the computer.")).toBeInTheDocument()
  })

  test("a copy button is offered only where the Clipboard API exists", async () => {
    mockApi()
    const first = renderApp("#/more/status")
    await screen.findByText("john onboard google")
    expect(screen.queryByRole("button", { name: "Copy the command" })).toBeNull() // jsdom has no clipboard
    first.unmount()

    const writeText = vi.fn(async () => undefined)
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } })
    Object.defineProperty(window, "isSecureContext", { configurable: true, value: true })
    mockApi()
    const second = renderApp("#/more/status")
    fireEvent.click(await screen.findByRole("button", { name: "Copy the command" }))
    expect(writeText).toHaveBeenCalledWith("john onboard google")
    second.unmount()

    Object.defineProperty(window, "isSecureContext", { configurable: true, value: false })
    mockApi()
    renderApp("#/more/status")
    await screen.findByText("john onboard google")
    expect(screen.queryByRole("button", { name: "Copy the command" })).toBeNull()
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined })
  })

  test("'Sign out and clear this browser' sends DELETE /session and removes only the app's own keys", async () => {
    window.localStorage.setItem("john_session_token", "tok")
    window.localStorage.setItem("john.theme", "day")
    window.localStorage.setItem("john.solid", "1")
    window.localStorage.setItem("john.place", "tasks")
    window.localStorage.setItem("unrelated", "keep")
    const { calls } = mockApi({ "/session": () => ({ status: 204, body: null }) })
    renderApp("#/more/browser")
    const clear = await screen.findByRole("button", { name: "Sign out and clear this device" })
    // Let the screen's own mount effects (it remembers the place) run before the owner taps.
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)))
    fireEvent.click(clear)
    expect(await screen.findByText("john app")).toBeInTheDocument()
    expect(calls.filter((c) => c.method === "DELETE")).toEqual([{ method: "DELETE", path: "/session", body: undefined }])
    for (const key of ["john_session_token", "john.theme", "john.solid", "john.place"]) {
      expect(window.localStorage.getItem(key)).toBeNull()
    }
    expect(window.localStorage.getItem("unrelated")).toBe("keep")
  })

  test("a plain sign-out in Settings keeps the preferences", async () => {
    window.localStorage.setItem("john.theme", "day")
    mockApi({ "/session": () => ({ status: 204, body: null }) })
    renderApp("#/more/settings")
    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }))
    expect(await screen.findByText("john app")).toBeInTheDocument()
    expect(window.localStorage.getItem("john.theme")).toBe("day")
  })

  test("This browser says what it keeps and that none of it is John's data", async () => {
    mockApi()
    renderApp("#/more/browser")
    expect(await screen.findByText("Your sign-in to John")).toBeInTheDocument()
    expect(screen.getByText("Your theme")).toBeInTheDocument()
    expect(screen.getByText("It keeps nothing John knows: no tasks, notes or messages.")).toBeInTheDocument()
    expect(screen.getByText("/forget chat")).toBeInTheDocument()
    // Not Telegram only: the app's own Chat takes the command, so a demo without a bot can too.
    expect(screen.getByText(/send this to John in Chat or Telegram/)).toBeInTheDocument()
  })

  test("there is no reminder lead-time control and no bell", async () => {
    mockApi()
    renderApp("#/more/settings")
    await screen.findByRole("heading", { level: 1, name: "Settings" })
    expect(document.body.textContent).not.toMatch(/lead time|before a deadline|bell|notification/i)
    expect(screen.queryByRole("button", { name: /bell|remind/i })).toBeNull()
  })

  test("About shows the version, the build, and the search shortcut", async () => {
    mockApi()
    renderApp("#/more/about")
    expect(await screen.findByText("c3c559e94f4a")).toBeInTheDocument()
    expect(screen.getByText(/^Search anywhere with (Ctrl K|⌘K)\.$/)).toBeInTheDocument()
    await waitFor(() => expect(screen.getByText("2.6.2")).toBeInTheDocument())
  })
})
