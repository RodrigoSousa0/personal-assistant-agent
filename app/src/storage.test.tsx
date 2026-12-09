import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import {
  answers,
  approvalCard,
  codeAnswer,
  confirmations,
  memory,
  taskDetails,
  tasks,
  turnAnswered,
  turnQueued,
  turnsPage,
} from "@/api/fixtures"
import { ALL, mockApi, ok, openApproval, renderApp, withFeatures } from "@/test/helpers"

// Acceptance 20: the browser keeps no John data, and uses no notification, database or worker.

// APP-7 adds the collapsed-sidebar preference, a layout word like the theme ("1" or "0").
// DESKUX adds the folded sections, a list of fixed section words ("today.overdue").
const ALLOWED = ["john_session_token", "john.theme", "john.solid", "john.place", "john.rail", "john.folds"]

const spies = {
  notification: vi.fn(),
  permission: vi.fn(),
  indexedDbOpen: vi.fn(),
  register: vi.fn(),
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] })
  vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
  const Notification = Object.assign(spies.notification, { requestPermission: spies.permission, permission: "default" })
  vi.stubGlobal("Notification", Notification)
  vi.stubGlobal("indexedDB", { open: spies.indexedDbOpen })
  Object.defineProperty(navigator, "serviceWorker", { configurable: true, value: { register: spies.register } })
  window.sessionStorage.clear()
})
afterEach(() => {
  vi.useRealTimers()
  for (const spy of Object.values(spies)) spy.mockReset()
})

const forbidden = [
  "Christmas trip to Lisbon",
  "Lives in Kortrijk",
  "Prefers morning flights",
  "Pay the electricity bill",
  "Did you find flights to Lisbon?",
  "I found three flights for the Christmas trip; the cheapest leaves 22 December at 21:05. Nothing has been booked: the three options are on the task.",
  "Team sync",
  "docs.example.org",
  "vamos a Lisboa",
  "K7Q",
]

describe("storage", () => {
  test("every screen and every action leaves only the allowed keys, and nothing of John's", async () => {
    mockApi({
      ...withFeatures(ALL),
      "/chat/turns?limit=20": ok(turnsPage),
      "/confirmations": ok(confirmations),
      "/approvals/act_demo01": ok(approvalCard),
      "POST /approvals/act_demo01/code": ok(codeAnswer),
      "POST /chat/messages": (call) =>
        ok((call.body as { text: string }).text.startsWith("/") ? answers.command : answers.question),
      "/chat/turns/turn_216": ok({ ...turnAnswered, turn_id: "turn_216" }),
    })
    window.localStorage.setItem("john_session_token", "token-for-the-test")
    renderApp("#/today")
    await screen.findByTestId("focus-card")

    // Every place and a task detail and every More page.
    for (const hash of [
      "#/tasks",
      `#/tasks/${tasks.tasks[0]?.id}`,
      "#/memory",
      "#/more",
      "#/more/status",
      "#/more/sources",
      "#/more/agents",
      "#/more/settings",
      "#/more/browser",
      "#/more/about",
      "#/chat",
      "#/today",
    ]) {
      window.location.hash = hash
      await waitFor(() => expect(screen.getByTestId("header")).toBeInTheDocument())
      await new Promise((resolve) => setTimeout(resolve, 20))
    }
    expect(taskDetails.obl_trip01).toBeDefined()
    expect(memory.notes.length).toBeGreaterThan(0)

    // Actions: a command, a question, a held change, an approval's code.
    window.location.hash = "#/tasks"
    await screen.findByText("Pay the electricity bill")
    fireEvent.click(screen.getAllByRole("button", { name: "Done" })[0] as HTMLElement)
    window.location.hash = "#/chat"
    const box = await screen.findByRole("textbox", { name: "Message John" })
    await waitFor(() => expect(box).toBeEnabled())
    fireEvent.change(box, { target: { value: "Did you find flights to Lisbon?" } })
    fireEvent.click(screen.getByRole("button", { name: "Send" }))
    await screen.findByText("I found three flights for the Christmas trip; the cheapest leaves 22 December at 21:05. Nothing has been booked: the three options are on the task.", {}, { timeout: 4000 })
    window.location.hash = "#/today"
    const card = await openApproval()
    fireEvent.click(within(card).getByRole("button", { name: "Get a code" }))
    await within(card).findByTestId("app-code")
    window.location.hash = "#/memory"
    fireEvent.click(await screen.findByRole("button", { name: "Tell John something to remember" }))
    // A folded section keeps its section word only (DESKUX).
    window.location.hash = "#/memory"
    fireEvent.click(within(await screen.findByRole("heading", { name: /^About you/ })).getByRole("button"))
    expect(window.localStorage.getItem("john.folds")).toBe('["memory.about"]')

    const keys = Object.keys(window.localStorage)
    expect(keys.filter((k) => !ALLOWED.includes(k))).toEqual([])
    const values = keys.map((k) => window.localStorage.getItem(k) ?? "").join("\n")
    for (const text of forbidden) expect(values).not.toContain(text)
    expect(window.sessionStorage.length).toBe(0)
    expect(spies.indexedDbOpen).not.toHaveBeenCalled()
    expect(spies.register).not.toHaveBeenCalled()
    expect(turnQueued.question).toBeTruthy()
  })

  test("with no browser notifications chosen, nothing is constructed and no permission is asked", async () => {
    mockApi(withFeatures(ALL))
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    await new Promise((resolve) => setTimeout(resolve, 30))
    expect(spies.notification).not.toHaveBeenCalled()
    expect(spies.permission).not.toHaveBeenCalled()
  })

  test("the last screen is kept as a place word and restored on the bare address", async () => {
    mockApi()
    const { restorePlace } = await import("@/lib/route")
    window.localStorage.setItem("john.place", "memory")
    window.history.replaceState(null, "", "/")
    restorePlace()
    expect(window.location.hash).toBe("#/memory")
    // A route already in the address wins, and a value that is not a place is ignored.
    window.location.hash = "#/tasks"
    restorePlace()
    expect(window.location.hash).toBe("#/tasks")
    window.localStorage.setItem("john.place", "javascript:alert(1)")
    window.history.replaceState(null, "", "/")
    restorePlace()
    expect(window.location.hash).toBe("")
  })

  test("storage that throws never breaks the app", async () => {
    mockApi()
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    renderApp("#/today")
    expect(await screen.findByTestId("focus-card")).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: "Switch theme" }))
    expect(document.documentElement.dataset.theme).toBe("day")
    vi.restoreAllMocks()
  })
})
