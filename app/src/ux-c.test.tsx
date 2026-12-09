import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test } from "vitest"
import { ApiError } from "@/api/client"
import { readDevice, writeDevice } from "@/api/device"
import { approvalCard, codeAnswer, fixtureRoute, memory, me, refusals, sources, taskDetails, turnsPage } from "@/api/fixtures"
import type { Memory, TaskDetail } from "@/api/types"
import { holdTiming } from "@/components/HoldButton"
import { unreachableKey, resetReach } from "@/lib/reach"
import { setViewport } from "@/test/environment"
import { ALL, failure, mockApi, ok, renderApp, showMemoryList, withFeatures } from "@/test/helpers"

// UX-C: the design-audit fixes that a test can hold (the layout ones are checked by screenshot).

const ACT = "act_demo01"
const CARD = { [`/approvals/${ACT}`]: ok(approvalCard) }
const pair = () => writeDevice("dev_phone1", new Uint8Array(32).fill(1))

beforeEach(() => resetReach())

describe("the approval sheet on a paired phone", () => {
  const saved = { ...holdTiming }
  beforeEach(() => {
    holdTiming.holdMs = 40
    holdTiming.armMs = 2000
    holdTiming.minGapMs = 10
  })
  afterEach(() => Object.assign(holdTiming, saved))

  test("locks the page behind it, and closes on the decision with the toast saying it (M2, M4)", async () => {
    setViewport(390)
    pair()
    mockApi({
      ...withFeatures(ALL, { origin: "lan" }),
      ...CARD,
      [`POST /approvals/${ACT}/code`]: ok(codeAnswer),
      [`POST /approvals/${ACT}`]: ok({ schema: 1, action_id: ACT, state: "ready", repeated: false, reply: "Approved." }),
    })
    renderApp("#/today")
    const focus = await screen.findByTestId("focus-card")
    fireEvent.click(await within(focus).findByRole("button", { name: /^Answer/ }))
    const sheet = await screen.findByTestId("approval-sheet")
    expect(document.body.style.overflow).toBe("hidden")
    fireEvent.click(await within(sheet).findByRole("button", { name: "Hold to approve" }))
    await new Promise((resolve) => setTimeout(resolve, 30))
    fireEvent.click(screen.getByRole("button", { name: "Press again to approve" }))
    await waitFor(() => expect(screen.queryByTestId("approval-sheet")).toBeNull())
    expect((await screen.findAllByText("Approved.")).length).toBeGreaterThan(0)
    expect(document.body.style.overflow).toBe("")
    // Focus is back on the page, never lost on a node that left with the sheet.
    await waitFor(() => expect(document.activeElement).toBe(document.getElementById("main")))
  })
})

describe("words for a phone that cannot reach the computer (M10)", () => {
  test("a paired phone that cannot reach it is told to check the Wi-Fi, the computer to check John", () => {
    expect(unreachableKey(new ApiError(0, "source_unavailable", ""))).toBe("errorBody")
    pair()
    expect(unreachableKey(new ApiError(0, "source_unavailable", ""))).toBe("pairUnreachable")
    expect(unreachableKey(null)).toBe("pairUnreachable")
    // An answer from the server is not "unreachable", even on the phone.
    expect(unreachableKey(new ApiError(500, "source_unavailable", ""))).toBe("errorBody")
  })
})

describe("Setup off the computer (M13)", () => {
  test("has the way back to More", async () => {
    mockApi({ "/me": ok({ ...me, origin: "lan" }) })
    renderApp("#/more/setup")
    expect(await screen.findByText("Do this on the computer. Setup only opens there.")).toBeInTheDocument()
    expect(within(screen.getByRole("main")).getByRole("link", { name: "More" })).toHaveAttribute("href", "#/more")
  })
})

describe("the code field names its problem (M14)", () => {
  test("a refused code marks the field invalid, points it at the problem, and typing clears it", async () => {
    const r = refusals.wrong_code!
    mockApi({
      ...withFeatures(ALL),
      ...CARD,
      [`POST /approvals/${ACT}/code`]: ok(codeAnswer),
      [`POST /approvals/${ACT}`]: failure(r.status, r.category, "x", r.reason),
    })
    renderApp("#/today")
    const card = await screen.findByTestId("approval-card")
    fireEvent.click(within(card).getByRole("button", { name: "Get a code" }))
    const field = await screen.findByLabelText("Type the code")
    fireEvent.change(field, { target: { value: "K7Q4MZ" } })
    fireEvent.click(within(card).getByRole("button", { name: "Yes" }))
    const problem = await within(card).findByText("That code is not right. Check it and try again.")
    const banner = problem.closest("[role=alert]") as HTMLElement
    expect(field).toHaveAttribute("aria-invalid", "true")
    expect(field.getAttribute("aria-describedby")?.split(" ")).toContain(banner.id)
    fireEvent.change(field, { target: { value: "K7Q4M" } })
    expect(within(card).queryByText("That code is not right. Check it and try again.")).toBeNull()
    expect(field).not.toHaveAttribute("aria-invalid")
  })
})

describe("Memory wording and timeline", () => {
  test("a note John may forget is offered Keep, under one name for its state (D7)", async () => {
    mockApi(withFeatures(["chat", "commands"]))
    renderApp("#/memory")
    await showMemoryList()
    const row = (await screen.findByText("Prefers morning flights")).closest("li") as HTMLElement
    expect(within(row).getByText("John may forget this")).toBeInTheDocument()
    fireEvent.click(within(row).getByRole("button", { name: /^Options for/ }))
    expect(within(screen.getByRole("menu")).getAllByRole("menuitem").map((i) => i.textContent)).toEqual(["Keep", "Forget…"])
  })

  test("a window with only an end is drawn, and fading never touches the label (D8, D9)", async () => {
    const data: Memory = {
      ...memory,
      facts: [{ ...memory.facts[0]!, id: "e1", valid_from: null, valid_to: "2027-03-01" }],
      notes: [{ ...memory.notes[0]!, last_used_at: null }],
    }
    mockApi({ "/memory": ok(data) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Timeline" }))
    const timeline = await screen.findByTestId("memory-timeline")
    expect(timeline.querySelectorAll("rect[data-valid]")).toHaveLength(1)
    // The axis runs to the window's end, so the newest tick is in 2027.
    const ticks = [...timeline.querySelectorAll(".jc-tl__tick")].map((n) => n.textContent)
    expect(ticks).toContain("1 Mar")
    const faded = timeline.querySelector("g[data-glow='0.4']") as SVGGElement
    expect(faded.getAttribute("opacity")).toBeNull()
    expect(faded.querySelector("[data-marks]")?.getAttribute("opacity")).toBe("0.4")
    expect(faded.querySelector("[data-marks] text")).toBeNull()
  })
})

describe("a task's follow-through", () => {
  test("the change fingerprint is under Details, not on the line itself (D18)", async () => {
    // The sample trip is only Suggested (no action yet), so give it the one the line is about.
    const trip = taskDetails.obl_trip01 as TaskDetail
    const action = { id: "act_x1", label: "Add a calendar event", state: "unknown", outcome: "unknown", at: "2026-11-22T10:05:00Z", receipt: null, payload_hash: `sha256:${"a1".repeat(32)}` }
    mockApi({ "/tasks/obl_trip01": ok({ ...trip, actions: [action] } as TaskDetail) })
    renderApp("#/tasks/obl_trip01")
    const prints = await screen.findAllByTestId("action-fingerprint")
    for (const print of prints) expect(print.closest("details")).not.toBeNull()
  })
})

describe("plurals and origins", () => {
  test("two failing sources are spoken of in the plural (D19)", async () => {
    const failing = sources.sources.map((s) => ({ ...s, state: "failing" as const, problem: "Sign-in expired", fix: null }))
    mockApi({ "/sources": ok({ ...sources, sources: failing }) })
    renderApp("#/more/sources")
    expect(await screen.findByText(/John cannot see new items from these sources until they are fixed\./)).toBeInTheDocument()
  })

  test("a question asked in the app says so (D22)", async () => {
    mockApi({ ...withFeatures(["chat"]), "/chat/turns?limit=20": ok(turnsPage) })
    renderApp("#/chat")
    const turn = (await screen.findByText("Did you find flights to Lisbon?")).closest("[data-testid=turn]") as HTMLElement
    expect(within(turn).getByText("in the app")).toBeInTheDocument()
  })
})

describe("the phone fixture flag (dev only)", () => {
  afterEach(() => window.history.replaceState(null, "", "/"))

  test("?fixtures=all&phone is a paired phone on the lan, and leaving it drops only the fixture device", () => {
    window.history.replaceState(null, "", "/?fixtures=all&phone")
    expect((fixtureRoute("GET", "/me").body as { origin: string }).origin).toBe("lan")
    expect(readDevice()?.id).toBe("dev_fixture_phone")
    window.history.replaceState(null, "", "/?fixtures=all")
    expect((fixtureRoute("GET", "/me").body as { origin: string }).origin).toBe("loopback")
    expect(readDevice()).toBeNull()
    // A real pairing is never touched.
    pair()
    fixtureRoute("GET", "/me")
    expect(readDevice()?.id).toBe("dev_phone1")
  })
})

// Keep the phone viewport from leaking into other files' defaults.
afterEach(() => act(() => setViewport(1280)))
