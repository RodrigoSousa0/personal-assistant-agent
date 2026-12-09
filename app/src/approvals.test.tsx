import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { approvalCard, codeAnswer, confirmations, refusals } from "@/api/fixtures"
import type { PreviewPart } from "@/api/types"
import { ALL, failure, mockApi, ok, openHeld, posts, renderApp, withFeatures } from "@/test/helpers"

// Acceptance 13, 14 and 15 (approvals and held changes, the code flow, the lan rule).

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] })
  vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
})
afterEach(() => {
  vi.useRealTimers()
})

const HASH = approvalCard.payload_hash
const CARD = { "/approvals/act_demo01": ok(approvalCard) }

// UX-A: on a computer the approval's Yes/No and code step are on the focus card itself.
async function openCard() {
  const focus = await screen.findByTestId("focus-card")
  return within(focus).findByTestId("approval-card")
}

function typeCode(code: string) {
  const field = screen.getByLabelText("Type the code")
  fireEvent.change(field, { target: { value: code } })
}

async function getCode() {
  fireEvent.click(screen.getByRole("button", { name: "Get a code" }))
  return screen.findByTestId("app-code")
}

describe("approval cards", () => {
  test("while the route is waiting: the approval line, and no code button", async () => {
    mockApi()
    renderApp("#/today")
    const row = await screen.findByTestId("focus-card")
    expect(within(row).getByText("Approving in the app is coming in the next update. Until then, approve it in Telegram.")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Get a code|Answer/ })).toBeNull()
  })

  test("renders the preview parts, quoted parts boxed with their origin", async () => {
    mockApi({ ...withFeatures(ALL), ...CARD })
    renderApp("#/today")
    const card = await openCard()
    expect(within(card).getByText("Move a calendar event")).toBeInTheDocument()
    const preview = within(card).getByTestId("preview")
    expect(preview).toHaveTextContent(/^Move .*Team sync.* from today 14:00 to 15:00$/)
    const quoted = preview.querySelector("[data-part=quoted]") as HTMLElement
    expect(quoted).toHaveAttribute("data-origin", "third_party")
    expect(quoted).toHaveTextContent("From someone else")
    // A clock time in Brussels, not a ring; red only in the last five minutes.
    const by = within(card).getByTestId("answer-by")
    expect(by).toHaveTextContent("Answer by 09:14")
    expect(by).not.toHaveClass("text-danger")
    expect(card.querySelector(".hy-expiry, .john-ring, [role=timer]")).toBeNull()
  })

  test("the answer-by time turns red in its last five minutes", async () => {
    vi.setSystemTime(new Date("2026-11-24T08:11:00Z"))
    mockApi({ ...withFeatures(ALL), ...CARD })
    renderApp("#/today")
    const card = await openCard()
    expect(within(card).getByTestId("answer-by")).toHaveClass("text-danger")
  })

  test("a part changed for display says so, and a long quoted part is folded with Show full", async () => {
    const long = "x".repeat(500)
    const preview: PreviewPart[] = [
      { t: "fixed", origin: null, text: "Add ", altered: false },
      { t: "quoted", origin: "model", text: long, altered: false },
      { t: "quoted", origin: "owner", text: "docs.example.org", altered: true },
    ]
    mockApi({ ...withFeatures(ALL), "/approvals/act_demo01": ok({ ...approvalCard, preview }) })
    renderApp("#/today")
    const card = await openCard()
    expect(within(card).queryByText(long)).toBeNull()
    expect(within(card).getByText("Message John will send")).toBeInTheDocument()
    expect(within(card).getByText(/Changed for display/)).toBeInTheDocument()
    fireEvent.click(within(card).getByRole("button", { name: "Show full" }))
    expect(within(card).getByText(long)).toBeInTheDocument()
    expect(within(card).getByRole("button", { name: "Show less" })).toHaveAttribute("aria-expanded", "true")
  })

  test("Get a code posts {payload_hash}, and the code shows on the card", async () => {
    const { calls } = mockApi({ ...withFeatures(ALL), ...CARD, "POST /approvals/act_demo01/code": ok(codeAnswer) })
    renderApp("#/today")
    await openCard()
    expect(await getCode()).toHaveTextContent("K7Q-4MZ")
    expect(posts(calls)).toEqual([
      { method: "POST", path: "/approvals/act_demo01/code", body: { payload_hash: HASH } },
    ])
  })

  test("Approve posts exactly {payload_hash, code}, and ready collapses the card to one row", async () => {
    const { calls } = mockApi({
      ...withFeatures(ALL),
      ...CARD,
      "POST /approvals/act_demo01/code": ok(codeAnswer),
      "POST /approvals/act_demo01": ok({ schema: 1, action_id: "act_demo01", state: "ready", repeated: false, reply: "Approved. John AI will move 'Team sync'." }),
    })
    renderApp("#/today")
    await openCard()
    await getCode()
    const approve = screen.getByRole("button", { name: "Yes" })
    // Six characters first: a short code is said in words and nothing is sent.
    // AUDIT6 B6: Yes stays off until all six are typed, and says why through aria-describedby.
    typeCode("K7Q")
    expect(approve).toBeDisabled()
    expect(approve.getAttribute("aria-describedby")).toBe(screen.getByText("Type all six characters of the code first.").id)
    // Guidance, not an error: neutral secondary text, never the warning colour.
    expect(screen.getByText("Type all six characters of the code first.")).not.toHaveClass("text-warning")
    fireEvent.click(approve)
    expect(posts(calls).filter((c) => c.path === "/approvals/act_demo01")).toEqual([])
    typeCode("k7q-4mz")
    expect(approve).toBeEnabled()
    expect(screen.queryByText("Type all six characters of the code first.")).toBeNull()
    expect(screen.getByLabelText("Type the code")).toBeEnabled()
    fireEvent.click(approve)
    const decided = await screen.findByTestId("approval-decided")
    expect(decided).toHaveTextContent("Approved. John AI will move 'Team sync'.")
    expect(screen.queryByTestId("approval-card")).toBeNull()
    const approveCall = posts(calls).find((c) => c.path === "/approvals/act_demo01")
    expect(approveCall?.body).toEqual({ payload_hash: HASH, code: "K7Q4MZ" })
  })

  test.each([
    ["hash_mismatch", "This changed since you opened it. Open it again.", false],
    ["wrong_code", "That code is not right. Check it and try again.", false],
    ["recovery_hold", "John is recovering from a restart and cannot do this yet. Try again in a moment.", false],
    ["already_decided", "This was already decided, here or somewhere else.", true],
    ["superseded_or_decided", "A decision was recorded just before yours, so nothing was changed.", true],
    ["approval_expired", "This has expired. Nothing was changed.", true],
  ])("a %s refusal shows its own line", async (name, line, ends) => {
    const r = refusals[name]!
    mockApi({
      ...withFeatures(ALL),
      ...CARD,
      "POST /approvals/act_demo01/code": ok(codeAnswer),
      "POST /approvals/act_demo01": failure(r.status, r.category, "x", r.reason),
    })
    renderApp("#/today")
    await openCard()
    await getCode()
    typeCode("K7Q4MZ")
    fireEvent.click(screen.getByRole("button", { name: "Yes" }))
    // An ending answer is also a toast, since the card may leave the screen with the next read.
    expect((await screen.findAllByText(line)).length).toBeGreaterThan(0)
    // A decision that exists or a window that ended collapses the card; the others keep it open.
    await waitFor(() => expect(screen.queryByTestId("approval-card") === null).toBe(ends))
  })

  test("a changed card voids the code: the owner asks for a new one", async () => {
    const r = refusals.hash_mismatch!
    mockApi({
      ...withFeatures(ALL),
      ...CARD,
      "POST /approvals/act_demo01/code": ok(codeAnswer),
      "POST /approvals/act_demo01": failure(r.status, r.category, "x", r.reason),
    })
    renderApp("#/today")
    await openCard()
    await getCode()
    typeCode("K7Q4MZ")
    fireEvent.click(screen.getByRole("button", { name: "Yes" }))
    await screen.findByText("This changed since you opened it. Open it again.")
    expect(screen.queryByTestId("app-code")).toBeNull()
    expect(screen.getByRole("button", { name: "Get a code" })).toBeInTheDocument()
  })

  test("Deny posts {payload_hash} and needs no code", async () => {
    const { calls } = mockApi({
      ...withFeatures(ALL),
      ...CARD,
      "POST /approvals/act_demo01/deny": ok({ schema: 1, action_id: "act_demo01", state: "denied", repeated: false, reply: "Not approved. John AI will not propose this again." }),
    })
    renderApp("#/today")
    await openCard()
    fireEvent.click(screen.getByRole("button", { name: "No" }))
    expect((await screen.findAllByText("Not approved. John AI will not propose this again.")).length).toBeGreaterThan(0)
    expect(posts(calls)).toEqual([
      { method: "POST", path: "/approvals/act_demo01/deny", body: { payload_hash: HASH } },
    ])
  })

  test("no request carries a nonce or an /approve line, and none goes to reissue", async () => {
    const { calls } = mockApi({
      ...withFeatures(ALL),
      ...CARD,
      "POST /approvals/act_demo01/code": ok(codeAnswer),
      "POST /approvals/act_demo01": ok({ schema: 1, action_id: "act_demo01", state: "ready", repeated: false, reply: "ok" }),
    })
    renderApp("#/today")
    await openCard()
    await getCode()
    typeCode("K7Q4MZ")
    fireEvent.click(screen.getByRole("button", { name: "Yes" }))
    await screen.findByTestId("approval-decided")
    expect(posts(calls).length).toBeGreaterThan(0)
    for (const call of calls) {
      expect(call.path).not.toMatch(/reissue/i)
      expect(JSON.stringify(call.body ?? null)).not.toMatch(/nonce|\/approve/i)
    }
  })

  test("an open card whose window ends says so and offers no code", async () => {
    mockApi({ ...withFeatures(ALL), ...CARD })
    renderApp("#/today")
    const card = await openCard()
    vi.setSystemTime(new Date("2026-11-24T08:30:00Z"))
    expect(await within(card).findByText("This approval has expired. Nothing was changed.", {}, { timeout: 3000 })).toBeInTheDocument()
    expect(within(card).queryByRole("button", { name: "Get a code" })).toBeNull()
  })
})

describe("held changes", () => {
  const items = {
    ...withFeatures(ALL),
    "/confirmations": ok(confirmations),
    "/approvals/act_demo01": ok(approvalCard),
  }
  const card = (id: "tap" | "code") => openHeld(id)
  const DIGEST_TAP = confirmations.items[0]!.digest
  const DIGEST_CODE = confirmations.items[1]!.digest

  test("a tap item: Yes posts {answer, digest} with no code", async () => {
    const { calls } = mockApi({
      ...items,
      "POST /confirmations/cnf_tap01": ok({ schema: 1, id: "cnf_tap01", outcome: "done", repeated: false, reply: "Reminder moved to Fri 27 Nov 09:00." }),
    })
    renderApp("#/today")
    const tap = await card("tap")
    expect(within(tap).queryByRole("button", { name: "Get a code" })).toBeNull()
    fireEvent.click(within(tap).getByRole("button", { name: "Yes" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect(posts(calls)[0]).toEqual({
      method: "POST",
      path: "/confirmations/cnf_tap01",
      body: { answer: "yes", digest: DIGEST_TAP },
    })
    expect((await screen.findAllByText("Reminder moved to Fri 27 Nov 09:00.")).length).toBeGreaterThan(0)
  })

  test("a code item asks for a code first, then posts it; there is no Yes without one", async () => {
    const { calls } = mockApi({
      ...items,
      "POST /confirmations/cnf_code01/code": ok({ ...codeAnswer, subject: "cnf_code01" }),
      "POST /confirmations/cnf_code01": ok({ schema: 1, id: "cnf_code01", outcome: "done", repeated: false, reply: "Added to trusted sites." }),
    })
    renderApp("#/today")
    const held = await card("code")
    const yes = within(held).getByRole("button", { name: "Yes" })
    // AUDIT6 B6: Yes is off, with the reason in words, until a code is typed.
    expect(yes).toBeDisabled()
    expect(within(held).getByText("Get a code first, then type it here.")).toBeInTheDocument()
    expect(within(held).getByText("Get a code first, then type it here.")).not.toHaveClass("text-warning")
    fireEvent.click(yes)
    expect(posts(calls)).toEqual([])
    fireEvent.click(within(held).getByRole("button", { name: "Get a code" }))
    await within(held).findByTestId("app-code")
    expect(posts(calls)[0]).toEqual({ method: "POST", path: "/confirmations/cnf_code01/code", body: { digest: DIGEST_CODE } })
    // One field takes the code as shown, hyphen and lower case included.
    fireEvent.change(within(held).getByLabelText("Type the code"), { target: { value: "k7q-4mz" } })
    fireEvent.click(within(held).getByRole("button", { name: "Yes" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(2))
    expect(posts(calls)[1]?.body).toEqual({ answer: "yes", digest: DIGEST_CODE, code: "K7Q4MZ" })
  })

  test("No posts {answer, digest} with no code, even on a code item", async () => {
    const { calls } = mockApi({
      ...items,
      "POST /confirmations/cnf_code01": ok({ schema: 1, id: "cnf_code01", outcome: "declined", repeated: false, reply: "Nothing changed." }),
    })
    renderApp("#/today")
    const held = await card("code")
    fireEvent.click(within(held).getByRole("button", { name: "No" }))
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect(posts(calls)[0]?.body).toEqual({ answer: "no", digest: DIGEST_CODE })
  })

  test("the list is read again after every answer, and already_decided removes the card with its line", async () => {
    let answered = false
    const { calls } = mockApi({
      ...items,
      "/confirmations": () => ok(answered ? { ...confirmations, items: [confirmations.items[1]] } : confirmations),
      "POST /confirmations/cnf_tap01": () => {
        answered = true
        const r = refusals.already_decided!
        return failure(r.status, r.category, "x", r.reason)
      },
    })
    renderApp("#/today")
    const tap = await card("tap")
    const before = calls.filter((c) => c.path === "/confirmations").length
    fireEvent.click(within(tap).getByRole("button", { name: "Yes" }))
    expect((await screen.findAllByText("This was already decided, here or somewhere else.")).length).toBeGreaterThan(0)
    await waitFor(() => expect(calls.filter((c) => c.path === "/confirmations").length).toBeGreaterThan(before))
    // The answered change leaves "Needs you"; the other is still one row there.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Move the reminder to tomorrow at 09:00" })).toBeNull())
    expect(screen.getAllByTestId("need-held")).toHaveLength(1)
  })
})

describe("in a lan session", () => {
  test("approvals and held changes show the computer line and no controls", async () => {
    mockApi({
      ...withFeatures(ALL, { origin: "lan" }),
      "/confirmations": ok(confirmations),
      ...CARD,
    })
    renderApp("#/today")
    const row = await screen.findByTestId("focus-card")
    expect(within(row).getByText("Approve on the computer.")).toBeInTheDocument()
    for (const name of [/Get a code/, /Approve/, /Deny/, /^Yes$/, /^No$/, /^Answer/]) {
      expect(screen.queryByRole("button", { name })).toBeNull()
    }
    expect((await screen.findAllByText("Do this on the computer.")).length).toBeGreaterThan(0)
  })

  test("a 403 lan_read_only from an approval write shows 'Approve on the computer.'", async () => {
    const r = refusals.lan_read_only!
    mockApi({
      ...withFeatures(ALL),
      ...CARD,
      "POST /approvals/act_demo01/code": failure(r.status, r.category, "x", r.reason),
    })
    renderApp("#/today")
    await openCard()
    fireEvent.click(screen.getByRole("button", { name: "Get a code" }))
    expect((await screen.findAllByText("Approve on the computer.")).length).toBeGreaterThan(0)
  })
})
