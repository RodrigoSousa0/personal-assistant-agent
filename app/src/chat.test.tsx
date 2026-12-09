import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import {
  answers,
  confirmations,
  me,
  refusals,
  turnAnswered,
  turnErased,
  turnExpired,
  turnQueued,
  turnRefused,
  turnsPage,
} from "@/api/fixtures"
import { fixtureQuestion, fixtureTurn, toolAnswer } from "@/api/fixtures/tools"
import type { Turn } from "@/api/types"
import { failure, isUuidV4, mockApi, ok, posts, renderApp, withFeatures } from "@/test/helpers"

// Acceptance 9, 10, 11 and 12: the chat, waiting and working.

const CHAT = withFeatures(["chat"])
const EMPTY = { "/chat/turns?limit=20": ok({ schema: 1, turns: [], more: false }) }
const box = () => screen.getByRole("textbox", { name: "Message John" })

function type(text: string) {
  fireEvent.change(box(), { target: { value: text } })
}
async function send(text: string) {
  type(text)
  fireEvent.click(screen.getByRole("button", { name: "Send" }))
}

describe("chat waiting", () => {
  test("the composer and chips are disabled with the chat line, and nothing is posted", async () => {
    const { calls } = mockApi()
    renderApp("#/chat")
    expect(await screen.findByText(/Chat in the app is coming in the next update/)).toBeInTheDocument()
    expect(box()).toBeDisabled()
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
    for (const chip of within(screen.getByRole("group", { name: "Suggestions" })).getAllByRole("button")) {
      expect(chip).toBeDisabled()
    }
    fireEvent.click(screen.getByRole("button", { name: "What needs me today?" }))
    expect(posts(calls)).toEqual([])
  })
})

describe("chat on", () => {
  test("a send posts the line, shows the question and the typing dots", async () => {
    const { calls } = mockApi({
      ...CHAT,
      ...EMPTY,
      "POST /chat/messages": ok(answers.question),
      "/chat/turns/turn_216": ok(turnQueued),
    })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("What is on tomorrow?")
    expect(await screen.findByText("What is on tomorrow?")).toBeInTheDocument()
    expect(await screen.findByRole("status", { name: "John is writing" })).toBeInTheDocument()
    const body = posts(calls)[0]?.body as { client_id: string; text: string; language: string }
    expect(body.text).toBe("What is on tomorrow?")
    expect(isUuidV4(body.client_id)).toBe(true)
    expect(body.language).toBe("en")
    await waitFor(() => expect(box()).toHaveValue(""))
  })

  test("Enter sends, Shift+Enter makes a new line, and the box takes 4,096 characters", async () => {
    const { calls } = mockApi({ ...CHAT, ...EMPTY, "POST /chat/messages": ok(answers.question), "/chat/turns/turn_216": ok(turnQueued) })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    expect(box()).toHaveAttribute("maxlength", "4096")
    type("one line")
    fireEvent.keyDown(box(), { key: "Enter", shiftKey: true })
    expect(posts(calls)).toHaveLength(0)
    fireEvent.keyDown(box(), { key: "Enter" })
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
  })

  test("the chips are real questions in the language shown, and count as owner turns", async () => {
    const { calls } = mockApi({ ...CHAT, ...EMPTY, "POST /chat/messages": ok(answers.question), "/chat/turns/turn_216": ok(turnQueued) })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    fireEvent.click(screen.getByRole("button", { name: "What did you do today?" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect((posts(calls)[0]?.body as { text: string }).text).toBe("What did you do today?")
  })

  test("a chip answered on the chat screen does not toast Open chat", async () => {
    mockApi({ ...CHAT, ...EMPTY, "POST /chat/messages": ok(answers.question), "/chat/turns/turn_216": ok({ ...turnAnswered, turn_id: "turn_216", question: "x" }) })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    fireEvent.click(screen.getByRole("button", { name: "What did you do today?" }))
    expect(await screen.findByText(/I found three flights/, {}, { timeout: 3000 })).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Open chat" })).toBeNull()
  })

  test("a final answer shows the reply as text and a task citation links to the task", async () => {
    mockApi({
      ...CHAT,
      ...EMPTY,
      "POST /chat/messages": ok(answers.question),
      "/chat/turns/turn_216": ok({ ...turnAnswered, turn_id: "turn_216", question: "x" }),
    })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("When is my flight?")
    expect(await screen.findByText("I found three flights for the Christmas trip; the cheapest leaves 22 December at 21:05. Nothing has been booked: the three options are on the task.", {}, { timeout: 3000 })).toBeInTheDocument()
    const link = screen.getByRole("link", { name: "Christmas trip to Lisbon" })
    expect(link).toHaveAttribute("href", "#/tasks/obl_trip01")
    // Other citation kinds show their label as text, not as a link.
    expect(screen.getByText("Prefers morning flights").closest("a")).toBeNull()
  })

  test("refused, expired and erased turns show their own lines", async () => {
    mockApi({
      ...CHAT,
      "/chat/turns?limit=20": ok({ schema: 1, turns: [turnRefused, turnExpired, turnErased], more: false }),
    })
    renderApp("#/chat")
    expect(await screen.findByText(/John ran out of steps before it could answer/)).toBeInTheDocument()
    expect(screen.getByText("Sorry, this was too old to answer. Ask again.")).toBeInTheDocument()
    expect(screen.getAllByText("This was erased.").length).toBeGreaterThan(0)
  })
})

describe("polling", () => {
  let hidden = false
  beforeEach(() => {
    hidden = false
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => (hidden ? "hidden" : "visible") })
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })
  const flush = async (ms = 0) => {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms)
    })
  }
  const turnReads = (calls: { path: string }[]) => calls.filter((c) => c.path === "/chat/turns/turn_216")

  async function startQuestion(read: () => Promise<{ status: number; body: unknown }>) {
    const api = mockApi({
      ...CHAT,
      ...EMPTY,
      "POST /chat/messages": ok(answers.question),
      "/chat/turns/turn_216": read,
    })
    renderApp("#/chat")
    await flush()
    fireEvent.change(box(), { target: { value: "What is on tomorrow?" } })
    fireEvent.click(screen.getByRole("button", { name: "Send" }))
    await flush()
    return api
  }

  test("polls after poll_after_ms, one request at a time, and stops at a final state", async () => {
    let open = 0
    let most = 0
    const queued = ok(turnQueued)
    const final = ok({ ...turnAnswered, turn_id: "turn_216", question: "What is on tomorrow?" })
    let reads = 0
    const { calls } = await startQuestion(async () => {
      open += 1
      most = Math.max(most, open)
      reads += 1
      // Each read takes 3 s: a second poll would overlap it if the app did not wait.
      await new Promise((resolve) => setTimeout(resolve, 3000))
      open -= 1
      return reads < 3 ? queued : final
    })
    expect(turnReads(calls)).toHaveLength(0) // not before poll_after_ms
    await flush(1000)
    expect(turnReads(calls)).toHaveLength(1)
    await flush(2900) // the first read is still open
    expect(turnReads(calls)).toHaveLength(1)
    await flush(30_000)
    expect(most).toBe(1)
    expect(screen.getByText("I found three flights for the Christmas trip; the cheapest leaves 22 December at 21:05. Nothing has been booked: the three options are on the task.")).toBeInTheDocument()
    const done = turnReads(calls).length
    await flush(60_000)
    expect(turnReads(calls)).toHaveLength(done) // polling stopped at the final state
  })

  test("a finished reply keeps its budget line: steps of the cap, seconds and where it ran", async () => {
    let reads = 0
    await startQuestion(async () => {
      reads += 1
      return reads < 2 ? ok(turnQueued) : ok({ ...turnAnswered, turn_id: "turn_216", question: "What is on tomorrow?", activity: null })
    })
    await flush(1000)
    await flush(5000)
    expect(screen.getByTestId("budget-line")).toHaveTextContent("2 of 8 steps · 4 s · on this computer")
  })

  test("writes what John is doing from the activity fields, without steps", async () => {
    await startQuestion(async () => ok(turnQueued))
    await flush(1000)
    // While John works the line says what he is doing; steps and seconds wait for Details.
    expect(screen.getByTestId("activity")).toHaveTextContent(/^Reading your calendar$/)
  })

  test("pauses while the tab is hidden and goes on when it is shown", async () => {
    const { calls } = await startQuestion(async () => ok(turnQueued))
    await flush(1000)
    expect(turnReads(calls)).toHaveLength(1)
    hidden = true
    await flush(10_000)
    expect(turnReads(calls)).toHaveLength(1)
    hidden = false
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"))
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(turnReads(calls).length).toBeGreaterThan(1)
  })

  test("a turn that is gone (404) stops polling", async () => {
    const { calls } = await startQuestion(async () => failure(404, "invalid_input", "Not found."))
    await flush(1000)
    await flush(30_000)
    expect(turnReads(calls)).toHaveLength(1)
  })
})

describe("the activity line", () => {
  test("is written in the app's language", async () => {
    const { activityLine } = await import("@/screens/Chat")
    const { makeT } = await import("@/i18n")
    expect(activityLine(makeT(), { ...turnQueued.activity!, stage: "waiting", seconds: null, calls_used: null })).toBe(
      "Waiting for an earlier question",
    )
  })
})

describe("history", () => {
  test("loads the newest 20, labels turns asked elsewhere, and Show earlier sends before", async () => {
    const older: Turn = { ...turnTelegram(), turn_id: "turn_100", asked_at: "2026-11-01T10:00:00Z", question: "An old question" }
    const { calls } = mockApi({
      ...CHAT,
      "/chat/turns?limit=20": ok(turnsPage),
      "/chat/turns?before=turn_212&limit=20": ok({ schema: 1, turns: [older], more: false }),
    })
    renderApp("#/chat")
    expect(await screen.findByText("Move my reminder to Friday")).toBeInTheDocument()
    expect(calls.some((c) => c.path === "/chat/turns?limit=20")).toBe(true)
    expect(screen.getByText(/from Telegram/)).toBeInTheDocument()
    expect(screen.getByText(/from the computer/)).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/terminal/i) // no technical word in an origin label
    fireEvent.click(screen.getByRole("button", { name: "Show earlier" }))
    expect(await screen.findByText("An old question")).toBeInTheDocument()
    expect(calls.some((c) => c.path === "/chat/turns?before=turn_212&limit=20")).toBe(true)
    expect(screen.queryByRole("button", { name: "Show earlier" })).toBeNull()
  })
})

function turnTelegram(): Turn {
  return turnsPage.turns[0] as Turn
}

describe("chat refusals", () => {
  test.each([
    ["hourly_cap", "You have reached this hour's limit of questions. Try again later."],
    ["interface_cap", "The app has asked as much as it can this hour. Telegram still works."],
    ["queue_full", "Five questions are already waiting. Wait for an answer first."],
    ["session_rate", "That was too many requests in a minute. Wait a moment."],
    ["secret_shaped", "That looks like a secret code, so John did not take it. Nothing was saved."],
    ["lan_read_only", "Do this on the computer."],
  ])("%s shows its own line and nothing is shown as sent", async (reason, line) => {
    const r = refusals[reason]!
    mockApi({ ...CHAT, ...EMPTY, "POST /chat/messages": failure(r.status, r.category, "x", r.reason) })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("A question")
    expect(await screen.findByText(line)).toBeInTheDocument()
    expect(screen.queryAllByTestId("turn")).toHaveLength(0)
    // The text stays in the box so the owner can change it.
    expect(box()).toHaveValue("A question")
  })

  test("a 503 offers Retry, which sends the same client_id", async () => {
    let down = true
    const { calls } = mockApi({
      ...CHAT,
      ...EMPTY,
      "POST /chat/messages": () =>
        down ? failure(503, "source_unavailable", "John is starting.") : ok(answers.question),
      "/chat/turns/turn_216": ok(turnQueued),
    })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("Is anyone there?")
    const retry = await screen.findByRole("button", { name: "Retry" })
    const first = new Set(posts(calls).map((c) => (c.body as { client_id: string }).client_id))
    expect(first.size).toBe(1)
    down = false
    fireEvent.click(retry)
    await waitFor(() => expect(box()).toHaveValue(""))
    const ids = new Set(posts(calls).map((c) => (c.body as { client_id: string }).client_id))
    expect(ids.size).toBe(1) // never a new key for the same line
  })

  test("a `/` line is not sent while commands are waiting, and the commands line shows", async () => {
    const { calls } = mockApi({ ...CHAT, ...EMPTY })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("/done obl_bill01")
    expect(await screen.findByText(/coming in the next update/)).toBeInTheDocument()
    expect(posts(calls)).toEqual([])
  })

  test("with commands on, a held answer shows its confirmation card inline", async () => {
    mockApi({
      ...withFeatures(["chat", "commands", "confirmations"]),
      ...EMPTY,
      "/confirmations": ok(confirmations),
      "POST /chat/messages": ok(answers.held),
    })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("/forget chat confirm")
    const card = await screen.findByTestId("confirmation-card")
    expect(within(card).getByText("docs.example.org")).toBeInTheDocument()
    expect(screen.getByText("Confirm it on the card with a code.")).toBeInTheDocument()
  })

  test("with commands on, a command's reply is shown in the thread", async () => {
    mockApi({ ...withFeatures(["chat", "commands"]), ...EMPTY, "POST /chat/messages": ok(answers.command) })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("/done obl_bill01")
    expect(await screen.findByText("Done: Pay the electricity bill.")).toBeInTheDocument()
    expect(screen.getAllByText("/done obl_bill01").length).toBeGreaterThan(0)
  })

  test("a lan session may still ask a question", async () => {
    const { calls } = mockApi({
      ...withFeatures(["chat"], { origin: "lan" }),
      ...EMPTY,
      "POST /chat/messages": ok(answers.question),
      "/chat/turns/turn_216": ok(turnQueued),
    })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("What is on tomorrow?")
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect(me.origin).toBe("loopback") // the default fixture is not a lan session
  })
})

describe("the thread follows the newest message (M1)", () => {
  // jsdom has no layout: give every element a tall content box and a scrollTop that sticks.
  const tops = new WeakMap<Element, number>()
  beforeEach(() => {
    Object.defineProperty(HTMLElement.prototype, "scrollHeight", { configurable: true, get: () => 1000 })
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => 300 })
    Object.defineProperty(HTMLElement.prototype, "scrollTop", {
      configurable: true,
      get(this: Element) {
        return tops.get(this) ?? 0
      },
      set(this: Element, value: number) {
        tops.set(this, value)
      },
    })
  })
  afterEach(() => {
    for (const key of ["scrollHeight", "clientHeight", "scrollTop"]) Reflect.deleteProperty(HTMLElement.prototype, key)
  })
  const thread = () => screen.getByRole("log", { name: "Conversation" })

  test("opens at the newest message", async () => {
    mockApi({ ...CHAT, "/chat/turns?limit=20": ok(turnsPage) })
    renderApp("#/chat")
    await screen.findByText("Move my reminder to Friday")
    await waitFor(() => expect(thread().scrollTop).toBe(1000))
  })

  test("scrolled up to read, it stays put when more turns arrive", async () => {
    const older: Turn = { ...turnTelegram(), turn_id: "turn_100", asked_at: "2026-11-01T10:00:00Z", question: "An old question" }
    mockApi({
      ...CHAT,
      "/chat/turns?limit=20": ok(turnsPage),
      "/chat/turns?before=turn_212&limit=20": ok({ schema: 1, turns: [older], more: false }),
    })
    renderApp("#/chat")
    await screen.findByText("Move my reminder to Friday")
    thread().scrollTop = 0
    fireEvent.scroll(thread())
    fireEvent.click(screen.getByRole("button", { name: "Show earlier" }))
    expect(await screen.findByText("An old question")).toBeInTheDocument()
    expect(thread().scrollTop).toBe(0)
  })

  test("after the owner sends, it goes to the bottom even when scrolled up", async () => {
    mockApi({ ...CHAT, "/chat/turns?limit=20": ok(turnsPage), "POST /chat/messages": ok(answers.question), "/chat/turns/turn_216": ok(turnQueued) })
    renderApp("#/chat")
    await screen.findByText("Move my reminder to Friday")
    thread().scrollTop = 0
    fireEvent.scroll(thread())
    await send("What is on tomorrow?")
    expect(await screen.findByText("What is on tomorrow?")).toBeInTheDocument()
    await waitFor(() => expect(thread().scrollTop).toBe(1000))
  })
})

describe("CHAT-FIX", () => {
  test("a command sent before a question stays above it in the thread", async () => {
    mockApi({
      ...withFeatures(["chat", "commands"]),
      ...EMPTY,
      "POST /chat/messages": (call) => ok((call.body as { text: string }).text.startsWith("/") ? answers.command : answers.question),
      "/chat/turns/turn_216": ok(turnQueued),
    })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("/done obl_bill01")
    await screen.findByText("Done: Pay the electricity bill.")
    await new Promise((resolve) => setTimeout(resolve, 5))
    await send("What is on tomorrow?")
    await screen.findByRole("status", { name: "John is writing" })
    const order = screen.getAllByTestId(/^(turn|local-entry)$/).map((el) => el.getAttribute("data-testid"))
    expect(order).toEqual(["local-entry", "turn"])
  })

  test("a held line whose card is gone says it was decided, not an empty prompt", async () => {
    mockApi({
      ...withFeatures(["chat", "commands", "confirmations"]),
      ...EMPTY,
      "/confirmations": ok({ ...confirmations, items: [] }),
      "POST /chat/messages": ok(answers.held),
    })
    renderApp("#/chat")
    await waitFor(() => expect(box()).toBeEnabled())
    await send("/forget chat confirm")
    expect(await screen.findByText("This was already decided, here or somewhere else.")).toBeInTheDocument()
    expect(screen.queryByText("Confirm it on the card with a code.")).not.toBeInTheDocument()
  })

  test("/new clears the old thread; the server's list then shows only the new conversation", async () => {
    let fresh = false
    mockApi({
      ...withFeatures(["chat", "commands"]),
      "/chat/turns?limit=20": () => ok(fresh ? { schema: 1, turns: [], more: false } : turnsPage),
      "POST /chat/messages": () => {
        fresh = true
        return ok({ ...answers.command, executed: true, reply: "Started a new conversation." })
      },
    })
    renderApp("#/chat")
    const old = turnsPage.turns[0]?.question ?? ""
    expect(await screen.findByText(old)).toBeInTheDocument()
    await waitFor(() => expect(box()).toBeEnabled())
    await send("/new")
    expect(await screen.findByText("Started a new conversation.")).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText(old)).not.toBeInTheDocument())
  })

  test("the fixture server gives each question its own turn and /new its own reply", () => {
    const a = fixtureQuestion("first")
    const b = fixtureQuestion("second")
    expect(a.kind === "question" && b.kind === "question" && a.turn_id !== b.turn_id).toBe(true)
    expect(fixtureTurn(b.kind === "question" ? b.turn_id : "")?.question).toBe("second")
    const reply = toolAnswer("/new")
    expect(reply?.kind === "command" && reply.reply).toMatch(/new conversation/)
    expect(JSON.stringify(reply)).not.toMatch(/electricity/)
  })
})

describe("a question waiting for the model", () => {
  const waiting = (id: string, at: string): Turn => ({
    ...turnQueued,
    turn_id: id,
    asked_at: at,
    activity: { stage: "waiting", tool: null, calls_used: null, calls_cap: null, seconds: null, since: null },
  })
  // Polling re-reads each queued turn by id, so each is served there too.
  const page = (turns: Turn[]) => ({
    "/chat/turns?limit=20": ok({ schema: 1, turns, more: false }),
    ...Object.fromEntries(turns.map((x) => [`/chat/turns/${x.turn_id}`, ok(x)])),
  })

  test("the first question says the model is not reachable, not that an earlier question is ahead", async () => {
    mockApi({ ...CHAT, ...page([waiting("turn_301", "2026-11-24T07:20:00Z")]), "/me": ok({ ...me, features: ["chat"], model: "unavailable" }) })
    renderApp("#/chat")
    expect(await screen.findByText("John's model is not reachable. Start Ollama, then try again.")).toBeInTheDocument()
    expect(screen.queryByText("Waiting for an earlier question")).toBeNull()
    expect(screen.getByTestId("activity")).toHaveTextContent("Getting ready to answer")
    // Nothing is being written while the model is down, so the writing animation is not shown.
    expect(screen.queryByRole("status", { name: "John is writing" })).toBeNull()
  })

  test("a question nobody has picked up yet says the model is not reachable too", async () => {
    // The real personal-mode run: the turn had no activity yet, so it showed only "John is writing".
    const fresh: Turn = { ...waiting("turn_301", "2026-11-24T07:20:00Z"), activity: null }
    mockApi({ ...CHAT, ...page([fresh]), "/me": ok({ ...me, features: ["chat"], model: "unavailable" }) })
    renderApp("#/chat")
    expect(await screen.findByText("John's model is not reachable. Start Ollama, then try again.")).toBeInTheDocument()
    expect(screen.queryByRole("status", { name: "John is writing" })).toBeNull()
  })

  test("a second question nobody has picked up yet still says an earlier one is ahead", async () => {
    const fresh = (id: string, at: string): Turn => ({ ...waiting(id, at), activity: null })
    mockApi({ ...CHAT, ...page([fresh("turn_301", "2026-11-24T07:20:00Z"), fresh("turn_302", "2026-11-24T07:21:00Z")]), "/me": ok({ ...me, features: ["chat"], model: "unavailable" }) })
    renderApp("#/chat")
    expect(await screen.findByText("Waiting for an earlier question")).toBeInTheDocument()
    expect(screen.getAllByTestId("model-state")).toHaveLength(1)
  })

  test("the header says so too while the supervisor still runs", async () => {
    mockApi({ ...CHAT, "/me": ok({ ...me, features: ["chat"], model: "unavailable" }) })
    renderApp("#/chat")
    expect(await screen.findByTestId("run-state")).toHaveTextContent("John is running · its model is not reachable")
  })

  test("a second question really is behind an earlier one and says so, without the model line", async () => {
    mockApi({
      ...CHAT,
      ...page([waiting("turn_301", "2026-11-24T07:20:00Z"), waiting("turn_302", "2026-11-24T07:21:00Z")]),
      "/me": ok({ ...me, features: ["chat"], model: "loading" }),
    })
    renderApp("#/chat")
    await screen.findByText("Waiting for an earlier question")
    expect(screen.getAllByTestId("model-state")).toHaveLength(1)
    expect(screen.getByTestId("model-state")).toHaveTextContent("waiting for its model to load")
  })

  test("a resident model adds no line", async () => {
    mockApi({ ...CHAT, ...page([waiting("turn_301", "2026-11-24T07:20:00Z")]) })
    renderApp("#/chat")
    await screen.findByText("Getting ready to answer")
    expect(screen.queryByTestId("model-state")).toBeNull()
    expect(screen.getByRole("status", { name: "John is writing" })).toBeInTheDocument()
  })
})
