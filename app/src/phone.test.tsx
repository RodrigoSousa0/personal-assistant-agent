import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { forgetDevice, writeDevice } from "@/api/device"
import { approvalCard, codeAnswer, taskDetails } from "@/api/fixtures"
import { approve } from "@/api/harness"
import type { TaskDetail } from "@/api/types"
import { HoldButton, holdTiming } from "@/components/HoldButton"
import { MAX_SPOKEN, spokenToday } from "@/components/ReadAloud"
import { makeT } from "@/i18n"
import { resetReach } from "@/lib/reach"
import { render } from "@testing-library/react"
import { recordApproval, witnessOf, WITNESS_CAP } from "@/lib/witness"
import { setViewport } from "@/test/environment"
import { ALL, failure, mockApi, ok, openApproval, posts, renderApp, withFeatures } from "@/test/helpers"

// SF-d: the phone keeps its own copy of what it approved (12), "John lives at home" (13), read
// Today aloud (14), hold to approve (15, AD-43) and the contract's `awaiting`, `same_source_as`
// and action fingerprints.

const HASH = approvalCard.payload_hash
const FP = "c3c3c3"
const ACT = "act_demo01"
const CARD = { [`/approvals/${ACT}`]: ok(approvalCard) }
const KEY = "john_approved"

function pair() {
  writeDevice("dev_phone1", new Uint8Array(32).fill(1))
}

const stored = (): { action_id: string; payload_hash: string; at: string }[] =>
  JSON.parse(window.localStorage.getItem(KEY) ?? "[]")

beforeEach(() => {
  resetReach()
})

describe("idea 12: the phone's own copy of what it approved", () => {
  test("an approval that went through is recorded, with the hash that was sent", async () => {
    pair()
    mockApi({ [`POST /approvals/${ACT}`]: ok({ schema: 1, action_id: ACT, state: "ready", repeated: false, reply: null }) })
    await approve(ACT, HASH, "K7Q-4MZ")
    expect(stored()).toHaveLength(1)
    expect(stored()[0]).toMatchObject({ action_id: ACT, payload_hash: HASH })
  })

  test("a replayed answer records nothing: the server answers a repeat before it checks the hash", async () => {
    pair()
    mockApi({ [`POST /approvals/${ACT}`]: ok({ schema: 1, action_id: ACT, state: "ready", repeated: true, reply: null }) })
    await approve(ACT, HASH, "K7Q-4MZ")
    expect(window.localStorage.getItem(KEY)).toBeNull()
  })

  test("forgetting the device forgets what it approved", () => {
    pair()
    recordApproval(ACT, HASH)
    expect(stored()).toHaveLength(1)
    forgetDevice()
    expect(window.localStorage.getItem(KEY)).toBeNull()
  })

  test("a refused approval records nothing", async () => {
    pair()
    mockApi({ [`POST /approvals/${ACT}`]: failure(403, "permission_denied", "x", "wrong_code") })
    await expect(approve(ACT, HASH, "K7Q4MZ")).rejects.toBeTruthy()
    expect(window.localStorage.getItem(KEY)).toBeNull()
  })

  test("an unpaired browser records nothing and never shows a witness", () => {
    recordApproval(ACT, HASH)
    expect(window.localStorage.getItem(KEY)).toBeNull()
    expect(witnessOf(ACT, HASH)).toBeNull()
  })

  test("only the newest 200 are kept", () => {
    pair()
    for (let i = 0; i < WITNESS_CAP + 5; i += 1) recordApproval(`act_${i}`, HASH)
    expect(stored()).toHaveLength(WITNESS_CAP)
    expect(stored()[0]?.action_id).toBe("act_5")
    expect(stored().at(-1)?.action_id).toBe(`act_${WITNESS_CAP + 4}`)
  })

  test.each(["{not json", '{"a":1}', '[1,"x",{"action_id":3}]'])("corrupt storage (%s) never throws", (junk) => {
    pair()
    window.localStorage.setItem(KEY, junk)
    expect(witnessOf(ACT, HASH)).toBeNull()
    expect(() => recordApproval(ACT, HASH)).not.toThrow()
    expect(stored()).toHaveLength(1)
  })

  test("storage that refuses a write does not throw", () => {
    pair()
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("full")
    })
    expect(() => recordApproval(ACT, HASH)).not.toThrow()
  })

  test("the hash that was approved matches or differs", () => {
    pair()
    recordApproval(ACT, HASH)
    expect(witnessOf(ACT, HASH)).toEqual({ state: "match", approved: FP })
    expect(witnessOf(ACT, `sha256:${"e5".repeat(32)}`)).toEqual({ state: "differs", approved: FP })
    expect(witnessOf("act_other", HASH)).toBeNull()
  })

  function detailWith(hash: string): TaskDetail {
    const base = taskDetails.obl_trip01 as TaskDetail
    return { ...base, actions: [{ ...(base.actions[0] as TaskDetail["actions"][number]), id: ACT, payload_hash: hash }] }
  }

  test("the task shows 'Approved from this phone' when the hashes match", async () => {
    pair()
    recordApproval(ACT, HASH)
    mockApi({ "/tasks/obl_trip01": ok(detailWith(HASH)) })
    renderApp("#/tasks/obl_trip01")
    const witness = await screen.findByTestId("witness")
    expect(witness).toHaveTextContent("Approved from this phone · change c3c3c3")
    expect(screen.getByTestId("action-fingerprint")).toHaveTextContent("Change c3c3c3")
  })

  test("the task shows a danger badge when the change differs from what the phone approved", async () => {
    pair()
    recordApproval(ACT, HASH)
    mockApi({ "/tasks/obl_trip01": ok(detailWith(`sha256:${"e5".repeat(32)}`)) })
    renderApp("#/tasks/obl_trip01")
    const witness = await screen.findByTestId("witness")
    expect(witness).toHaveTextContent("Differs from what this phone approved (c3c3c3)")
    expect(witness.querySelector(".hy-badge--danger")).not.toBeNull()
    expect(screen.getByTestId("action-fingerprint")).toHaveTextContent("Change e5e5e5")
  })

  test("an unpaired browser sees the fingerprint and no witness", async () => {
    window.localStorage.setItem(KEY, JSON.stringify([{ action_id: ACT, payload_hash: HASH, at: "2026-11-24T08:00:00Z" }]))
    mockApi({ "/tasks/obl_trip01": ok(detailWith(HASH)) })
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByTestId("action-fingerprint")).toBeInTheDocument()
    expect(screen.queryByTestId("witness")).toBeNull()
  })

  test("the change code sits in a closed Details fold on the phone too", async () => {
    setViewport(390)
    mockApi({ "/tasks/obl_trip01": ok(detailWith(HASH)) })
    renderApp("#/tasks/obl_trip01")
    const print = await screen.findByTestId("action-fingerprint")
    const fold = print.closest("details")
    expect(fold).not.toBeNull()
    expect(fold?.open).toBe(false)
    expect(fold?.querySelector("summary")).toHaveTextContent("Details")
  })
})

describe("idea 13: John lives at home", () => {
  const down = () => vi.spyOn(window, "fetch").mockRejectedValue(new TypeError("offline"))
  const poll = () => act(async () => { document.dispatchEvent(new Event("visibilitychange")) })

  test("a paired phone with data on screen shows one banner with the last good time, and no partial note", async () => {
    pair()
    mockApi(withFeatures(ALL, { origin: "lan" }))
    renderApp("#/today")
    await screen.findByTestId("timeline")
    vi.setSystemTime(new Date("2026-11-24T12:30:00Z"))
    down()
    await poll()
    const banner = await screen.findByTestId("away-banner")
    expect(banner).toHaveTextContent("Can't reach your computer.")
    expect(banner).toHaveTextContent("John keeps working there; this phone catches up when it is back.")
    // The time is the last good read (08:00 UTC is 09:00 in Brussels), not the time of the failure.
    expect(banner).toHaveTextContent("Showing what it saw at 09:00.")
    expect(screen.queryByText(/could not be refreshed/)).toBeNull()
    expect(screen.getAllByTestId("away-banner")).toHaveLength(1)
  })

  test("it clears by itself on the next good read", async () => {
    pair()
    mockApi(withFeatures(ALL, { origin: "lan" }))
    renderApp("#/today")
    await screen.findByTestId("timeline")
    down()
    await poll()
    await screen.findByTestId("away-banner")
    mockApi(withFeatures(ALL, { origin: "lan" }))
    await poll()
    await waitFor(() => expect(screen.queryByTestId("away-banner")).toBeNull())
  })

  test("on the desktop there is no banner: the refresh error stays", async () => {
    mockApi(withFeatures(ALL))
    renderApp("#/today")
    await screen.findByTestId("timeline")
    down()
    await poll()
    expect(await screen.findAllByText(/could not be refreshed/)).not.toHaveLength(0)
    expect(screen.queryByTestId("away-banner")).toBeNull()
  })

  test("a server that answers with an error clears 'away', and the last good time stays", async () => {
    pair()
    mockApi(withFeatures(ALL, { origin: "lan" }))
    renderApp("#/today")
    await screen.findByTestId("timeline")
    down()
    await poll()
    await screen.findByTestId("away-banner")
    mockApi({ ...withFeatures(ALL, { origin: "lan" }), "/today": failure(503, "source_unavailable", "busy"), "/tasks": failure(503, "source_unavailable", "busy") })
    await poll()
    await waitFor(() => expect(screen.queryByTestId("away-banner")).toBeNull())
  })

  test("a server that answers with an error is not 'away'", async () => {
    pair()
    mockApi(withFeatures(ALL, { origin: "lan" }))
    renderApp("#/today")
    await screen.findByTestId("timeline")
    mockApi({ ...withFeatures(ALL, { origin: "lan" }), "/today": failure(503, "source_unavailable", "busy") })
    await poll()
    expect(screen.queryByTestId("away-banner")).toBeNull()
  })
})

describe("idea 14: read Today aloud", () => {
  class Utterance {
    lang = ""
    voice: unknown = null
    onend: (() => void) | null = null
    onerror: (() => void) | null = null
    constructor(readonly text: string) {}
  }
  let speak: ReturnType<typeof vi.fn>
  let cancel: ReturnType<typeof vi.fn>

  beforeEach(() => {
    speak = vi.fn()
    cancel = vi.fn()
    vi.stubGlobal("SpeechSynthesisUtterance", Utterance)
    stubVoices([{ name: "Local en", lang: "en-GB", localService: true }, { name: "Local pt", lang: "pt-PT", localService: true }])
  })

  type Voice = { name: string; lang: string; localService: boolean }
  let loaded: (() => void) | null = null
  function stubVoices(voices: Voice[]) {
    loaded = null
    vi.stubGlobal("speechSynthesis", {
      speak,
      cancel,
      getVoices: () => voices,
      addEventListener: (_: string, fn: () => void) => (loaded = fn),
      removeEventListener: () => undefined,
    })
  }

  test("it speaks with an on-device voice and never a network one", async () => {
    stubVoices([{ name: "Cloud en", lang: "en-GB", localService: false }, { name: "Local en", lang: "en-US", localService: true }])
    mockApi(withFeatures(ALL))
    renderApp("#/today")
    fireEvent.click(await screen.findByRole("button", { name: "Read aloud" }))
    expect((speak.mock.calls[0]?.[0] as Utterance).voice).toMatchObject({ name: "Local en" })
  })

  test("it is an icon button in the header's tools, with its name as label and tooltip, not in Today's prime spot", async () => {
    stubVoices([{ name: "Local en", lang: "en-US", localService: true }])
    mockApi(withFeatures(ALL))
    renderApp("#/today")
    const button = await screen.findByRole("button", { name: "Read aloud" })
    expect(within(screen.getByRole("toolbar", { name: "Tools" })).getByRole("button", { name: "Read aloud" })).toBe(button)
    expect(button).toHaveAttribute("aria-label", "Read aloud")
    expect(button.textContent).toBe("")
    expect(button.closest(".john-tip")).toHaveTextContent("Read aloud")
    // What it reads is Today's own text, in the order of the screen.
    fireEvent.click(button)
    expect((speak.mock.calls[0]?.[0] as Utterance).text).toMatch(/things need you|thing needs you/)
  })

  test("it is hidden when only network voices exist, or none", async () => {
    stubVoices([{ name: "Cloud en", lang: "en-GB", localService: false }])
    mockApi(withFeatures(ALL))
    renderApp("#/today")
    await screen.findByTestId("timeline")
    expect(screen.queryByRole("button", { name: "Read aloud" })).toBeNull()
    stubVoices([])
    renderApp("#/today")
    expect(screen.queryByRole("button", { name: "Read aloud" })).toBeNull()
  })

  test("voices that load late make the control appear", async () => {
    const voices: Voice[] = []
    vi.stubGlobal("speechSynthesis", {
      speak,
      cancel,
      getVoices: () => voices,
      addEventListener: (_: string, fn: () => void) => (loaded = fn),
      removeEventListener: () => undefined,
    })
    mockApi(withFeatures(ALL))
    renderApp("#/today")
    await screen.findByTestId("timeline")
    expect(screen.queryByRole("button", { name: "Read aloud" })).toBeNull()
    voices.push({ name: "Local en", lang: "en-GB", localService: true })
    act(() => loaded?.())
    expect(await screen.findByRole("button", { name: "Read aloud" })).toBeInTheDocument()
  })

  test("speaks the greeting, the count and the titles, then becomes Stop, and Stop cancels", async () => {
    mockApi(withFeatures(ALL))
    renderApp("#/today")
    fireEvent.click(await screen.findByRole("button", { name: "Read aloud" }))
    expect(speak).toHaveBeenCalledTimes(1)
    const utterance = speak.mock.calls[0]?.[0] as Utterance
    expect(utterance.text).toMatch(/^Good (morning|afternoon|evening)\. \d+ things? need/)
    expect(utterance.text).toContain("Pay the electricity bill")
    expect(utterance.lang).toBe("en-GB")
    const stop = screen.getByRole("button", { name: "Stop" })
    fireEvent.click(stop)
    expect(cancel).toHaveBeenCalled()
    expect(screen.getByRole("button", { name: "Read aloud" })).toBeInTheDocument()
  })

  test("the control returns to Read aloud when the voice finishes", async () => {
    mockApi(withFeatures(ALL))
    renderApp("#/today")
    fireEvent.click(await screen.findByRole("button", { name: "Read aloud" }))
    const utterance = speak.mock.calls[0]?.[0] as Utterance
    act(() => utterance.onend?.())
    expect(screen.getByRole("button", { name: "Read aloud" })).toBeInTheDocument()
  })

  test("it is hidden where the browser has no speech synthesis", async () => {
    vi.unstubAllGlobals()
    mockApi(withFeatures(ALL))
    renderApp("#/today")
    await screen.findByTestId("timeline")
    expect(screen.queryByRole("button", { name: "Read aloud" })).toBeNull()
  })

  test("at most ten titles are spoken, each once, and a count of zero or one has its own words", () => {
    const t = makeT()
    const titles = Array.from({ length: 15 }, (_, i) => `Task ${i}`)
    const text = spokenToday(t, "Good morning", 15, [...titles, "Task 0"])
    expect(text.match(/Task \d+\./g)).toHaveLength(MAX_SPOKEN)
    expect(text).toContain("15 things need you.")
    expect(spokenToday(t, "Hi", 0, [])).toBe("Hi. Nothing needs you right now.")
    expect(spokenToday(t, "Hi", 1, [])).toBe("Hi. One thing needs you.")
  })
})

describe("idea 15: hold to approve on a paired phone (AD-43)", () => {
  const saved = { ...holdTiming }
  beforeEach(() => {
    holdTiming.holdMs = 40
    holdTiming.armMs = 120
    holdTiming.minGapMs = 10
  })
  afterEach(() => Object.assign(holdTiming, saved))

  const READY = ok({ schema: 1, action_id: ACT, state: "ready", repeated: false, reply: "Approved. John AI will move 'Team sync'." })
  const routes = () => ({
    ...withFeatures(ALL, { origin: "lan" }),
    ...CARD,
    [`POST /approvals/${ACT}/code`]: ok(codeAnswer),
    [`POST /approvals/${ACT}`]: READY,
  })
  async function openCard() {
    await openApproval()
    return screen.findByRole("button", { name: /^(Hold to approve|Press again to approve)/ })
  }
  const sleep = (ms: number) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })

  test("the shipped timings are 1.5 s to hold and 5 s to press again", () => {
    expect(saved).toEqual({ holdMs: 1500, armMs: 5000, minGapMs: 600 })
  })

  test("the card offers the hold control, not the six code boxes", async () => {
    pair()
    mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    // The fingerprint is for matching, so it is in Details, not in the button's words (M11).
    expect(hold).toHaveAccessibleName("Hold to approve")
    expect(screen.getByTestId("fingerprint")).toHaveTextContent("Change c3c3c3")
    expect(screen.queryByRole("button", { name: "Get a code" })).toBeNull()
    expect(screen.queryAllByLabelText(/^Code character/)).toHaveLength(0)
    expect(screen.getByRole("button", { name: "No" })).toBeInTheDocument()
  })

  test("letting go early does nothing", async () => {
    pair()
    const { calls } = mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    holdTiming.holdMs = 600 // long enough that a loaded machine cannot turn the early release into a hold
    fireEvent.pointerDown(hold)
    await sleep(10)
    fireEvent.pointerUp(hold)
    fireEvent.click(hold, { detail: 1 })
    await sleep(700)
    expect(posts(calls)).toEqual([])
    expect(screen.getByTestId("approval-card")).toBeInTheDocument()
    // A tap is not an arming press either: it still needs the full hold.
    expect(screen.queryByRole("button", { name: /^Press again/ })).toBeNull()
  })

  test("a full hold asks for the code and approves with it and the hash, in that order, once", async () => {
    pair()
    const { calls } = mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.pointerDown(hold)
    expect(await screen.findByTestId("approval-decided", {}, { timeout: 2000 })).toHaveTextContent("Approved. John AI will move 'Team sync'.")
    fireEvent.pointerUp(hold)
    expect(posts(calls)).toEqual([
      { method: "POST", path: `/approvals/${ACT}/code`, body: { payload_hash: HASH } },
      { method: "POST", path: `/approvals/${ACT}`, body: { payload_hash: HASH, code: "K7Q4MZ" } },
    ])
    expect(stored()[0]).toMatchObject({ action_id: ACT, payload_hash: HASH }) // idea 12 on the way
  })

  test("the keyboard path: the first press arms and says so, the second approves", async () => {
    pair()
    const { calls } = mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.click(hold) // detail 0: the keyboard or a screen reader
    expect(await screen.findByRole("button", { name: "Press again to approve" })).toBeInTheDocument()
    expect(screen.getAllByRole("status").some((s) => s.textContent === "Press again to approve")).toBe(true)
    expect(posts(calls)).toEqual([])
    await sleep(30)
    fireEvent.click(screen.getByRole("button", { name: /^Press again/ }))
    await screen.findByTestId("approval-decided")
    expect(posts(calls).map((c) => c.path)).toEqual([`/approvals/${ACT}/code`, `/approvals/${ACT}`])
  })

  test("two back-to-back clicks do not approve: the second press must be a separate one", async () => {
    pair()
    holdTiming.minGapMs = 300
    holdTiming.armMs = 2000
    const { calls } = mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.click(hold)
    fireEvent.click(await screen.findByRole("button", { name: /^Press again/ }))
    await sleep(30)
    expect(posts(calls)).toEqual([])
    await sleep(320)
    fireEvent.click(screen.getByRole("button", { name: /^Press again/ }))
    await screen.findByTestId("approval-decided")
  })

  test("holding Enter does not approve: repeated keydowns are ignored", async () => {
    pair()
    const { calls } = mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    expect(fireEvent.keyDown(hold, { key: "Enter" })).toBe(true) // the first press goes through
    for (let i = 0; i < 5; i += 1) expect(fireEvent.keyDown(hold, { key: "Enter", repeat: true })).toBe(false) // cancelled: no click follows
    await sleep(30)
    expect(posts(calls)).toEqual([])
  })

  test("a screen reader that sends detail 1 and no pointer press still arms and confirms", async () => {
    pair()
    const { calls } = mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.click(hold, { detail: 1 })
    await screen.findByRole("button", { name: /^Press again/ })
    await sleep(30)
    fireEvent.click(screen.getByRole("button", { name: /^Press again/ }), { detail: 1 })
    await screen.findByTestId("approval-decided")
    expect(posts(calls)).toHaveLength(2)
  })

  test("a click that follows a pointer press is that gesture's, not a keyboard press", async () => {
    pair()
    mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.pointerDown(hold)
    fireEvent.pointerUp(hold)
    fireEvent.click(hold, { detail: 0 })
    expect(screen.queryByRole("button", { name: /^Press again/ })).toBeNull()
  })

  test("sliding off and a cancelled touch end the hold", async () => {
    pair()
    holdTiming.holdMs = 300
    const { calls } = mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.pointerDown(hold)
    fireEvent.pointerLeave(hold)
    fireEvent.pointerDown(hold)
    fireEvent.pointerCancel(hold)
    await sleep(400)
    expect(posts(calls)).toEqual([])
  })

  test("a right-click does not start a hold", async () => {
    pair()
    const { calls } = mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.pointerDown(hold, { button: 2 })
    await sleep(150)
    expect(posts(calls)).toEqual([])
    expect(hold).toHaveAttribute("data-holding", "false")
  })

  test("a completed hold fires once, however long it continues, and not again while busy", async () => {
    const confirm = vi.fn()
    const props = { label: "Hold", again: "Again", hint: "h", hintId: "h1", onConfirm: confirm }
    const view = render(<HoldButton {...props} disabled={false} />)
    const button = screen.getByRole("button", { name: "Hold" })
    fireEvent.pointerDown(button)
    await sleep(150) // well past the hold
    expect(confirm).toHaveBeenCalledTimes(1)
    view.rerender(<HoldButton {...props} disabled />)
    fireEvent.pointerDown(button)
    await sleep(150)
    expect(confirm).toHaveBeenCalledTimes(1)
  })

  test("a hash change during a hold in progress voids it", async () => {
    pair()
    holdTiming.holdMs = 400
    const other = `sha256:${"e5".repeat(32)}`
    let reads = 0
    const { calls } = mockApi({
      ...routes(),
      [`/approvals/${ACT}`]: () => ok(++reads > 1 ? { ...approvalCard, payload_hash: other } : approvalCard),
    })
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.pointerDown(hold)
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")) })
    await waitFor(() => expect(screen.getByTestId("fingerprint")).toHaveTextContent("Change e5e5e5"))
    await sleep(500)
    expect(posts(calls)).toEqual([])
  })

  test("the second press must come in time: after that the button is back to its first state", async () => {
    pair()
    const { calls } = mockApi(routes())
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.click(hold)
    await screen.findByRole("button", { name: /^Press again/ })
    await sleep(200)
    const back = screen.getByRole("button", { name: "Hold to approve" })
    fireEvent.click(back)
    expect(posts(calls)).toEqual([]) // this press only arms again
  })

  test("a changed card (a new hash) voids an armed press", async () => {
    pair()
    const other = `sha256:${"e5".repeat(32)}`
    let reads = 0
    const { calls } = mockApi({
      ...routes(),
      [`/approvals/${ACT}`]: () => ok(++reads > 1 ? { ...approvalCard, payload_hash: other } : approvalCard),
    })
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.click(hold)
    await screen.findByRole("button", { name: /^Press again/ })
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")) })
    await waitFor(() => expect(screen.getByTestId("fingerprint")).toHaveTextContent("Change e5e5e5"))
    const fresh = await screen.findByRole("button", { name: "Hold to approve" })
    fireEvent.click(fresh) // one press on the new card only arms it
    expect(posts(calls)).toEqual([])
  })

  test("a refusal shows as the card shows it today, and nothing is recorded", async () => {
    pair()
    mockApi({ ...routes(), [`POST /approvals/${ACT}/code`]: failure(429, "rate_limited", "x", "hourly_cap") })
    renderApp("#/today")
    const hold = await openCard()
    fireEvent.click(hold)
    await screen.findByRole("button", { name: /^Press again/ })
    await sleep(30)
    fireEvent.click(screen.getByRole("button", { name: /^Press again/ }))
    expect(await screen.findByRole("alert")).toBeInTheDocument()
    expect(window.localStorage.getItem(KEY)).toBeNull()
  })

  test("the desktop is unchanged: it types the code", async () => {
    mockApi({ ...routes(), ...withFeatures(ALL) })
    setViewport(1280)
    renderApp("#/today")
    await openApproval()
    expect(screen.getByRole("button", { name: "Get a code" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Hold to approve/ })).toBeNull()
  })
})

describe("the contract's fields", () => {
  test("a task row says it shares a message and links to the other task", async () => {
    mockApi()
    renderApp("#/tasks")
    const notes = await screen.findAllByTestId("same-source")
    expect(notes).toHaveLength(2) // the dentist and the group meeting point at each other
    expect(notes[0]).toHaveTextContent("Same message as another task")
    const hrefs = notes.map((n) => n.getAttribute("href")).sort()
    expect(hrefs).toEqual(["#/tasks/obl_den01", "#/tasks/obl_grp01"])
    // The title's ::after covers the whole row; only a positioned link stays above it and clickable.
    for (const note of notes) expect(note).toHaveClass("relative")
  })

  test("a server without the field shows no note", async () => {
    const base = (await import("@/api/fixtures")).tasks
    mockApi({ "/tasks": ok({ ...base, tasks: base.tasks.map(({ same_source_as: _, ...rest }) => rest) }) })
    renderApp("#/tasks")
    await screen.findAllByTestId("task-row")
    expect(screen.queryByTestId("same-source")).toBeNull()
  })

  test.each([
    ["booking_confirmation", "Closes when a booking confirmation arrives"],
    ["payment_match", "Closes when a payment matches"],
    ["calendar_readback", "Closes when the calendar shows it"],
    ["submission_receipt", "Closes when a submission receipt arrives"],
    ["owner_verified", "Closes when you say it is done"],
  ])("the task says %s as one line", async (closure, line) => {
    mockApi({ "/tasks/obl_trip01/trail": ok({ schema: 1, awaiting: closure }) })
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByTestId("closes-when")).toHaveTextContent(line)
  })

  test("the due date reads as a day, never as the stored ISO text", async () => {
    // The server sends either a stored date or its own words ("by 24 Dec"); only the date is reformatted.
    const base = taskDetails.obl_trip01 as TaskDetail
    mockApi({ "/tasks/obl_trip01": ok({ ...base, why: { ...base.why, due: "2026-12-24" } }) })
    renderApp("#/tasks/obl_trip01")
    const title = await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })
    expect(title.nextElementSibling).toHaveTextContent("Thu 24 Dec")
    expect(title.nextElementSibling).not.toHaveTextContent("2026-12-24")
  })

  test("a due the server already worded stays as sent", async () => {
    mockApi()
    renderApp("#/tasks/obl_trip01")
    const title = await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })
    expect(title.nextElementSibling).toHaveTextContent("by 24 Dec")
  })

  test.each([
    ["a null", ok({ schema: 1, awaiting: null })],
    ["a server without the field", ok({ schema: 1 })],
    ["an unknown value", ok({ schema: 1, awaiting: "something_new" })],
    ["a failed read", failure(500, "source_unavailable", "x")],
  ])("%s shows no line and no error", async (_name, routed) => {
    mockApi({ "/tasks/obl_trip01/trail": routed })
    renderApp("#/tasks/obl_trip01")
    await screen.findByTestId("task-story")
    expect(screen.queryByTestId("closes-when")).toBeNull()
    expect(screen.queryByRole("alert")).toBeNull()
  })
})
