import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import {
  answers,
  approvalCard,
  codeAnswer,
  confirmations,
  inbox,
  sources,
  tasks,
  today,
  turnAnswered,
  turnQueued,
} from "@/api/fixtures"
import { ApiError } from "@/api/client"
import { secretShaped } from "@/api/harness"
import { refusalKey } from "@/api/refusals"
import { makeT } from "@/i18n"
import { lookup } from "@/lib/lookup"
import { activityLine } from "@/screens/Chat"
import { refusedLine } from "@/state/chat"
import { ALL, mockApi, ok, posts, renderApp, withFeatures } from "@/test/helpers"

// Review fixes: the security review (secret shapes, lan, digest, retries, bidi, lookups, i18n) and
// the slice review (one count for the header, the badge, the tab title and "Needs you").

// The fixtures' windows are on 24 Nov 2026: hold the clock there so no card has expired.
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] })
  vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
})
afterEach(() => {
  vi.useRealTimers()
})

const HEX = "ab".repeat(32)
const CHAT = { ...withFeatures(["chat", "commands"]), "/chat/turns?limit=20": ok({ schema: 1, turns: [], more: false }) }
const box = () => screen.getByRole("textbox", { name: "Message John" })

async function typeAndSend(text: string) {
  await waitFor(() => expect(box()).toBeEnabled())
  fireEvent.change(box(), { target: { value: text } })
  fireEvent.keyDown(box(), { key: "Enter" })
}

describe("secret shapes are refused before any request", () => {
  test.each([
    `/approve act_1 sha256:${HEX} abcdef`,
    `look: sha256:${HEX.toUpperCase()} please`,
    `sha256:${HEX}`,
    "/sites confirm K7Q4MZ",
    "/sources confirm K7Q4MZ",
    "/approve",
  ])("%s is not sent, not shown, and the field is cleared", async (line) => {
    const { calls } = mockApi({ ...CHAT, "POST /chat/messages": ok(answers.command) })
    renderApp("#/chat")
    await typeAndSend(line)
    expect(await screen.findByText("That looks like a secret code, so John did not take it. Nothing was saved.")).toBeInTheDocument()
    expect(posts(calls)).toEqual([])
    await waitFor(() => expect(box()).toHaveValue(""))
    expect(document.body.textContent).not.toContain(HEX)
    expect(screen.queryByText(line)).toBeNull()
  })

  test("the shapes are structural: ordinary words and short digests pass", () => {
    expect(secretShaped("approve the invoice")).toBe(false)
    expect(secretShaped("sha256:abc")).toBe(false)
    expect(secretShaped("please confirm the sites page")).toBe(false)
    expect(secretShaped("/sites list")).toBe(false)
  })

  test("the quick add and the palette take the same path", async () => {
    const { calls } = mockApi({ ...withFeatures(["chat"]), "POST /chat/messages": ok(answers.question) })
    renderApp("#/today")
    const field = await screen.findByRole("textbox", { name: "Tell or ask John" })
    await waitFor(() => expect(field).toBeEnabled())
    fireEvent.change(field, { target: { value: `sha256:${HEX}` } })
    fireEvent.submit(field.closest("form") as HTMLElement)
    expect(await screen.findAllByText(/looks like a secret code/)).not.toHaveLength(0)
    await waitFor(() => expect(field).toHaveValue(""))

    await new Promise((resolve) => setTimeout(resolve, 30))
    fireEvent.keyDown(document.body, { key: "k", ctrlKey: true })
    const dialog = await screen.findByRole("dialog")
    fireEvent.change(within(dialog).getByRole("combobox"), { target: { value: `/sites confirm ${HEX}` } })
    fireEvent.keyDown(within(dialog).getByRole("combobox"), { key: "Enter" })
    expect(posts(calls)).toEqual([])
  })

  test("a command the server refused as not allowed is shown as a placeholder, never as typed", async () => {
    mockApi({
      ...CHAT,
      "POST /chat/messages": ok({ ...answers.command, executed: false, category: "permission_denied", reply: "Not allowed here." }),
    })
    renderApp("#/chat")
    await typeAndSend("/done obl_secretish")
    expect(await screen.findByText("(line not shown)")).toBeInTheDocument()
    expect(screen.getByText("Not allowed here.")).toBeInTheDocument()
    expect(screen.queryByText("/done obl_secretish")).toBeNull()
  })

  test("a replayed command after a restart shows its line and the already-decided text", async () => {
    mockApi({
      ...CHAT,
      "POST /chat/messages": ok({
        ...answers.command,
        executed: false,
        category: "permission_denied",
        repeated: true,
        reply: null,
      }),
    })
    renderApp("#/chat")
    await typeAndSend("/done obl_bill01")
    expect(await screen.findByText("This was already decided, here or somewhere else.")).toBeInTheDocument()
    expect(screen.getByText("/done obl_bill01")).toBeInTheDocument()
    expect(screen.queryByText("(line not shown)")).toBeNull()
    expect(screen.queryByText("John could not do that.")).toBeNull()
  })
})

describe("a lan session sends no command line", () => {
  test("a `/` line shows the computer line and sends nothing; a question still goes", async () => {
    const { calls } = mockApi({
      ...withFeatures(ALL, { origin: "lan" }),
      "/chat/turns?limit=20": ok({ schema: 1, turns: [], more: false }),
      "POST /chat/messages": ok(answers.question),
      "/chat/turns/turn_216": ok(turnQueued),
    })
    renderApp("#/chat")
    await typeAndSend("/done obl_bill01")
    expect(await screen.findByText("Do this on the computer.")).toBeInTheDocument()
    expect(posts(calls)).toEqual([])
    fireEvent.change(box(), { target: { value: "What is on tomorrow?" } })
    fireEvent.keyDown(box(), { key: "Enter" })
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
  })
})

describe("a held change's code is bound to its digest", () => {
  test("the code is void when the item's digest changes", async () => {
    const item = confirmations.items[1]!
    let digest = item.digest
    const { calls } = mockApi({
      ...withFeatures(ALL),
      "/confirmations": () => ok({ ...confirmations, items: [{ ...item, digest }] }),
      "/approvals/act_demo01": ok(approvalCard),
      "POST /confirmations/cnf_code01/code": ok({ ...codeAnswer, subject: "cnf_code01" }),
    })
    renderApp("#/today")
    const card = await screen.findByTestId("confirmation-card")
    fireEvent.click(within(card).getByRole("button", { name: "Get a code" }))
    await within(card).findByTestId("app-code")
    fireEvent.change(within(card).getByLabelText("Type the code"), { target: { value: "K7Q4MZ" } })
    // The held change is replaced by a newer proposal: same id, another digest.
    digest = `sha256:${"f9".repeat(32)}`
    fireEvent.keyDown(document.body, { key: "k", ctrlKey: true })
    fireEvent.click(await screen.findByRole("option", { name: "Refresh" }))
    await waitFor(() => expect(within(screen.getByTestId("confirmation-card")).queryByTestId("app-code")).toBeNull())
    const again = screen.getByTestId("confirmation-card")
    expect(within(again).getByRole("button", { name: "Get a code" })).toBeInTheDocument()
    fireEvent.click(within(again).getByRole("button", { name: "Yes" }))
    expect(within(again).getByRole("alert")).toHaveTextContent("Get a code first")
    expect(posts(calls).filter((c) => c.path === "/confirmations/cnf_code01")).toEqual([])
  })
})

describe("untrusted inline text is isolated for bidirectional text", () => {
  const hostile = "evil ‮ txt.exe"

  test("titles, replies, quotes and citation labels sit in <bdi>", async () => {
    const turn = {
      ...turnAnswered,
      question: hostile,
      reply: { at: "2026-11-24T07:14:09Z", text: `reply ${hostile}`, citations: [{ kind: "note" as const, label: hostile, task_id: null }] },
    }
    mockApi({
      ...withFeatures(ALL),
      "/chat/turns?limit=20": ok({ schema: 1, turns: [turn], more: false }),
      "/tasks": ok({ ...tasks, tasks: tasks.tasks.map((t, i) => (i === 1 ? { ...t, title: hostile } : t)) }),
    })
    renderApp("#/chat")
    expect((await screen.findAllByText(hostile)).every((el) => el.tagName === "BDI")).toBe(true)
    expect(screen.getByText(`reply ${hostile}`).tagName).toBe("BDI")
    window.location.hash = "#/tasks"
    const title = await screen.findByText(hostile, { selector: "a bdi" })
    expect(title.tagName).toBe("BDI")
  })

  test("a quoted preview part with no origin shows 'Unknown source'", async () => {
    const preview = [{ t: "quoted" as const, origin: null, text: "mystery", altered: false }]
    mockApi({ ...withFeatures(ALL), "/approvals/act_demo01": ok({ ...approvalCard, preview }) })
    renderApp("#/today")
    fireEvent.click((await screen.findAllByRole("button", { name: /^Open the approval/ }))[0] as HTMLElement)
    const card = await screen.findByTestId("approval-card")
    expect(within(card).getByText("Unknown source")).toBeInTheDocument()
    expect(within(card).getByText("mystery").tagName).toBe("BDI")
  })

  test("the Portuguese label exists too", async () => {
    const { pt } = await import("@/i18n/pt")
    expect(pt.originUnknown).toBe("Origem desconhecida")
  })
})

describe("lookups keyed by a server string find only the table's own keys", () => {
  test.each(["constructor", "__proto__", "toString", "hasOwnProperty"])("%s resolves to nothing", (name) => {
    expect(lookup({ a: 1 }, name)).toBeUndefined()
    expect(refusalKey(new ApiError(409, "permission_denied", "", name))).toBe("refGeneral")
    expect(refusalKey(new ApiError(409, name, ""))).toBe("refGeneral")
    expect(refusedLine(makeT("en"), name)).toBe(makeT("en")("turnRefused"))
    expect(
      activityLine(makeT("en"), { stage: "tool", tool: name, calls_used: null, calls_cap: null, seconds: null, since: null }),
    ).toBe("Working")
  })

  test("an unknown preview origin and a known one", async () => {
    const preview = [{ t: "quoted" as const, origin: "constructor" as never, text: "x", altered: false }]
    mockApi({ ...withFeatures(ALL), "/approvals/act_demo01": ok({ ...approvalCard, preview }) })
    renderApp("#/today")
    fireEvent.click((await screen.findAllByRole("button", { name: /^Open the approval/ }))[0] as HTMLElement)
    expect(await screen.findByText("Unknown source")).toBeInTheDocument()
  })
})

describe("parameters are expanded in one pass", () => {
  test("a value that contains another placeholder is not expanded again", () => {
    const t = makeT("en")
    expect(t("steps", { used: "{cap}", cap: 8 })).toBe("{cap} of 8 steps")
    expect(t("steps", { used: 2, cap: "{used}" })).toBe("2 of {used} steps")
    expect(t("steps", { used: 2 })).toBe("2 of {cap} steps") // a missing parameter stays visible
  })
})

describe("one count for the header, the badge, the tab title and Needs you", () => {
  const empty = {
    "/inbox": ok({ ...inbox, items: [] }),
    "/tasks": ok({ ...tasks, tasks: [] }),
    "/sources": ok({ ...sources, sources: [] }),
  }
  const proposals = (n: number) =>
    ok({
      ...tasks,
      tasks: Array.from({ length: n }, (_, i) => ({ ...tasks.tasks[0]!, id: `obl_p${i}`, handle: `#p${i}0000`, title: `Suggested ${i}` })),
    })

  // `rows` is what the list shows: an approval in the focus card is counted but not repeated below.
  async function check(overrides: Record<string, ReturnType<typeof ok>>, expected: number, rows = expected) {
    mockApi({ ...withFeatures(ALL, { needs_attention: 99 }), "/confirmations": ok({ ...confirmations, items: [] }), ...empty, ...overrides })
    renderApp("#/today")
    const list = (await screen.findByRole("heading", { name: /^Needs you/ })).closest("section") as HTMLElement
    await waitFor(() => expect(within(list).queryAllByRole("listitem")).toHaveLength(rows))
    const title =
      expected === 1 ? "One thing needs you" : expected === 0 ? "You are all caught up" : `${expected} things need you`
    expect(await screen.findByRole("heading", { level: 1, name: title })).toBeInTheDocument()
    expect(document.title).toBe(expected === 0 ? "John AI" : `(${expected}) John AI`)
    if (expected > 0) expect(document.querySelector(".hy-sidebar__count")).toHaveTextContent(String(expected))
    else expect(document.querySelector(".hy-sidebar__count")).toBeNull()
    return list
  }

  test("approvals", async () => {
    await check({ "/inbox": ok(inbox) }, 1, 0)
  })

  test("held confirmations: the focus card never says 'Nothing needs you'", async () => {
    const quiet = ok({ ...today, sections: today.sections.map((s) => ({ ...s, items: [] })) })
    const list = await check({ "/today": quiet, "/confirmations": ok({ ...confirmations, items: [confirmations.items[0]!] }) }, 1)
    expect(within(list).queryByText("Nothing needs you right now.")).toBeNull()
    expect(screen.queryByText("Nothing needs you right now.")).toBeNull()
    expect(screen.getByTestId("focus-card")).toHaveTextContent("Something is waiting for your answer")
  })

  test("proposals", async () => {
    await check({ "/tasks": proposals(3) }, 3)
  })

  test("a failing source", async () => {
    await check({ "/sources": ok(sources) }, 1)
  })

  test("all four together, and the server's own count is not used", async () => {
    await check(
      {
        "/inbox": ok(inbox),
        "/confirmations": ok({ ...confirmations, items: [confirmations.items[0]!] }),
        "/tasks": proposals(2),
        "/sources": ok(sources),
      },
      5,
      4,
    )
  })

  test("with no list loaded yet the server's count shows, then the list's", async () => {
    mockApi({ ...withFeatures(ALL, { needs_attention: 7 }), "/inbox": () => new Promise(() => undefined) })
    renderApp("#/chat")
    expect(await screen.findByText("7")).toHaveClass("hy-sidebar__count")
  })
})
