import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { afterEach, describe, expect, test, vi } from "vitest"
import { agents, approvalCard, status } from "@/api/fixtures"
import { setViewport } from "@/test/environment"
import { ALL, failure, mockApi, ok, openApproval, renderApp, withFeatures } from "@/test/helpers"

// AUDIT6 batch 3: the last frontend findings before the live presentation.

afterEach(() => {
  vi.restoreAllMocks()
})

const LAN = withFeatures(["chat"], { origin: "lan" })

describe("fixes point at Setup on the computer", () => {
  test("loopback: each failing source row links to its Setup screen", async () => {
    mockApi()
    renderApp("#/more/sources")
    const links = await screen.findAllByRole("link", { name: "Fix it in Setup" })
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["#/more/setup/google"])
    expect(screen.queryByText("Fix this on the computer.")).toBeNull()
  })

  test("loopback: the status footer links to the Doctor screen", async () => {
    mockApi({ "/checks": failure(404, "invalid_input", "Not found.") })
    renderApp("#/more/status")
    const link = await screen.findByRole("link", { name: "Run the full checks" })
    expect(link).toHaveAttribute("href", "#/more/setup/doctor")
    expect(screen.queryByText("For the full checks, use the computer.")).toBeNull()
  })

  test("loopback: a status problem with fix steps links into Setup", async () => {
    mockApi({ "/checks": failure(404, "invalid_input", "Not found.") })
    renderApp("#/more/status")
    const problems = await screen.findByRole("region", { name: "To fix" })
    expect(within(problems).getByRole("link", { name: "Fix it in Setup" })).toHaveAttribute("href", "#/more/setup")
    expect(within(problems).queryByText("Fix this on the computer.")).toBeNull()
  })

  test("lan: the old text stays", async () => {
    mockApi({ ...LAN, "/checks": failure(404, "invalid_input", "Not found.") })
    renderApp("#/more/status")
    expect(await screen.findByText("For the full checks, use the computer.")).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Run the full checks" })).toBeNull()
  })

  test("lan: a source row keeps 'Fix this on the computer.'", async () => {
    mockApi(LAN)
    renderApp("#/more/sources")
    expect(await screen.findByText("Fix this on the computer.")).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Fix it in Setup" })).toBeNull()
  })

  test("the sign-in-again hint shows on lan only", async () => {
    mockApi()
    const first = renderApp("#/more/settings")
    await screen.findByRole("heading", { level: 1, name: "Settings" })
    await waitFor(() => expect(screen.queryByText("To sign in again, open John AI on your computer.")).toBeNull())
    first.unmount()
    mockApi(LAN)
    renderApp("#/more/settings")
    expect(await screen.findByText("To sign in again, open John AI on your computer.")).toBeInTheDocument()
  })
})

describe("status wording", () => {
  test("a known condition and the model tag are labelled, not raw", async () => {
    mockApi()
    renderApp("#/more/status")
    expect(await screen.findByText(/Local model: pa-qwen3\.5-4b:8k/)).toBeInTheDocument()
    expect(screen.getAllByText("Standard test set").length).toBeGreaterThan(0)
    expect(screen.queryByText("baseline")).toBeNull()
  })

  test("an unknown condition falls back to 'Test set'", async () => {
    const base = status.evidence as { conditions: object[] }
    const evidence = { ...status.evidence, conditions: [{ ...base.conditions[0], condition: "weird_x" }] }
    mockApi({ "/status": ok({ ...status, evidence }) })
    renderApp("#/more/status")
    expect((await screen.findAllByText("Test set")).length).toBeGreaterThan(0)
    expect(screen.queryByText("weird_x")).toBeNull()
  })
})

describe("copy button", () => {
  async function open() {
    mockApi()
    Object.defineProperty(window, "isSecureContext", { configurable: true, value: true })
    renderApp("#/more/status")
    fireEvent.click(await screen.findByRole("button", { name: "Copy the command" }))
  }
  afterEach(() => {
    Object.defineProperty(window, "isSecureContext", { configurable: true, value: false })
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined })
  })

  test("success says Copied", async () => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn(async () => undefined) } })
    await open()
    expect(await screen.findByText("Copied.")).toBeInTheDocument()
  })

  test("failure says so", async () => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn(() => Promise.reject(new Error("denied"))) } })
    await open()
    expect(await screen.findByText("Could not copy. Select the text instead.")).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText("Copied.")).toBeNull())
  })
})

describe("What John did", () => {
  test("every Open the task link has its own name and keeps the visible text", async () => {
    // Three runs of the same role on one task: only the run itself tells the links apart.
    const run = agents.runs[0]!
    const runs = [0, 1, 2].map((n) => ({ ...run, id: `ep_x${n}`, task_id: "obl_trip01", started_at: `2026-11-2${n}T09:00:00Z` }))
    mockApi({ "/agents": ok({ ...agents, runs }) })
    renderApp("#/more/agents")
    const links = await screen.findAllByRole("link", { name: /^Open the task: / })
    expect(links).toHaveLength(3)
    const names = links.map((a) => a.getAttribute("aria-label"))
    expect(new Set(names).size).toBe(names.length)
    for (const a of links) expect(a).toHaveTextContent("Open the task")
  })
})

describe("phone", () => {
  test("the approval sheet says Waiting for your OK once", async () => {
    setViewport(390)
    mockApi({ ...withFeatures(ALL), "/approvals/act_demo01": ok(approvalCard) })
    renderApp("#/today")
    await openApproval()
    const sheet = await screen.findByTestId("approval-sheet")
    expect(within(sheet).getAllByText("Waiting for your OK")).toHaveLength(1)
  })

  test("Today does not say nothing else needs you while rows are folded away", async () => {
    setViewport(390)
    mockApi({ ...withFeatures(ALL) })
    renderApp("#/today")
    await screen.findByText("Needs you")
    const showAll = screen.queryByRole("button", { name: "Show all" })
    expect(showAll).not.toBeNull()
    expect(screen.queryByText("Nothing else needs you today.")).toBeNull()
    fireEvent.click(showAll!)
    expect(await screen.findByText("Nothing else needs you today.")).toBeInTheDocument()
  })
})
