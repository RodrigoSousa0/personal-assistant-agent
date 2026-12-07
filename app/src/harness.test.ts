import { afterEach, describe, expect, test, vi } from "vitest"
import { ApiError } from "@/api/client"
import {
  answer,
  approve,
  approvalCode,
  ask,
  clientId,
  command,
  confirmationCode,
  deny,
  displayCode,
  featuresFromMe,
  history,
  normaliseCode,
  probeFeatures,
  sendLine,
  timing,
} from "@/api/harness"
import { refusalKey } from "@/api/refusals"
import { en } from "@/i18n/en"
import { mockApi, ok, failure, isUuidV4 } from "@/test/helpers"

// Acceptance 7, 8 and 13 at the module level: the one place that builds requests.

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("client_id", () => {
  test("is a valid UUID v4 even with crypto.randomUUID undefined", () => {
    const real = window.crypto
    vi.stubGlobal("crypto", { getRandomValues: real.getRandomValues.bind(real) })
    Object.defineProperty(window, "crypto", { configurable: true, value: { getRandomValues: real.getRandomValues.bind(real) } })
    try {
      expect((window.crypto as { randomUUID?: unknown }).randomUUID).toBeUndefined()
      const ids = Array.from({ length: 50 }, () => clientId())
      for (const id of ids) {
        expect(id).toHaveLength(36)
        expect(isUuidV4(id)).toBe(true)
      }
      expect(new Set(ids).size).toBe(50)
    } finally {
      Object.defineProperty(window, "crypto", { configurable: true, value: real })
    }
  })

  test("never comes from Math.random", () => {
    const spy = vi.spyOn(Math, "random")
    clientId()
    expect(spy).not.toHaveBeenCalled()
    spy.mockRestore()
  })
})

describe("command text comes from the builders", () => {
  test("the exact texts", () => {
    expect(command.done("obl_bill01")).toBe("/done obl_bill01")
    expect(command.accept("obl_trip01")).toBe("/accept obl_trip01")
    expect(command.dismiss("obl_trip01")).toBe("/dismiss obl_trip01")
    expect(command.snooze("obl_x", "3h")).toBe("/snooze obl_x in 3h")
    expect(command.snooze("obl_x", "tomorrow")).toBe("/snooze obl_x tomorrow 09:00")
    expect(command.snooze("obl_x", "next Monday")).toBe("/snooze obl_x next Monday")
    expect(command.memoryForget("n3")).toBe("/memory forget n3 confirm")
    expect(command.memoryPin("n3")).toBe("/memory pin n3")
    expect(command.memoryUnpin("n3")).toBe("/memory unpin n3")
    expect(command.forgetChat()).toBe("/forget chat")
    expect(command.forgetChatConfirm()).toBe("/forget chat confirm")
  })

  test("the owner's own snooze words are one line", () => {
    expect(command.snoozeWords("obl_x", "  after\nthe   weekend ")).toBe("/snooze obl_x after the weekend")
    expect(() => command.snoozeWords("obl_x", "   ")).toThrow(ApiError)
  })

  test("an id that is not one token never reaches a command line", () => {
    for (const bad of ["obl_x done", "obl_x\n/forget chat confirm", "", "a".repeat(81), "obl_x;"]) {
      expect(() => command.done(bad)).toThrow(ApiError)
      expect(() => command.memoryForget(bad)).toThrow(ApiError)
    }
  })
})

describe("requests", () => {
  test("a chat line has exactly client_id, text and language", async () => {
    const { calls } = mockApi({ "POST /chat/messages": ok({ schema: 1, kind: "question", turn_id: "turn_1", state: "queued", repeated: false, poll_after_ms: 1000 }) })
    await sendLine("hello", "id-1")
    expect(calls[0]).toEqual({ method: "POST", path: "/chat/messages", body: { client_id: "id-1", text: "hello", language: "en" } })
  })

  test("a question is never a `/` line", async () => {
    const { calls } = mockApi()
    await expect(ask("/done obl_x")).rejects.toBeInstanceOf(ApiError)
    expect(calls).toHaveLength(0)
  })

  test("retries a question after a network failure or a 503, up to three times, with the same body", async () => {
    timing.retryMs = 0
    let tries = 0
    const { calls } = mockApi({
      "POST /chat/messages": () => {
        tries += 1
        if (tries === 1) throw new TypeError("down")
        if (tries <= 3) return failure(503, "source_unavailable", "x")
        return ok({ schema: 1, kind: "question", turn_id: "turn_1", state: "queued", repeated: false, poll_after_ms: 1000 })
      },
    })
    await expect(sendLine("What is on tomorrow?")).resolves.toMatchObject({ kind: "question" })
    expect(calls).toHaveLength(4)
    // No id given: the default makes one UUID, and every retry repeats it.
    const id = (calls[0]?.body as { client_id: string }).client_id
    expect(isUuidV4(id)).toBe(true)
    for (const call of calls) expect(call.body).toEqual({ client_id: id, text: "What is on tomorrow?", language: "en" })
  })

  test("never retries a command line by itself, whatever fails", async () => {
    for (const failing of [
      () => {
        throw new TypeError("down")
      },
      () => failure(503, "source_unavailable", "x"),
    ]) {
      const { calls } = mockApi({ "POST /chat/messages": failing })
      await expect(sendLine("/done obl_x")).rejects.toBeInstanceOf(ApiError)
      expect(calls).toHaveLength(1)
      expect(calls[0]?.body).toEqual({ client_id: expect.any(String), text: "/done obl_x", language: "en" })
    }
  })

  test("does not retry a refusal", async () => {
    const { calls } = mockApi({ "POST /chat/messages": failure(429, "rate_limited", "x", "hourly_cap") })
    await expect(sendLine("hello")).rejects.toMatchObject({ category: "rate_limited", reason: "hourly_cap" })
    expect(calls).toHaveLength(1)
    expect(isUuidV4((calls[0]?.body as { client_id: string }).client_id)).toBe(true)
  })

  test("an answer that is not a chat answer is a failure, not a success", async () => {
    mockApi({ "POST /chat/messages": ok({ schema: 1, something: "else" }) })
    await expect(sendLine("hello")).rejects.toMatchObject({ category: "source_unavailable" })
  })

  test("history pages with before and limit", async () => {
    const { calls } = mockApi({
      "/chat/turns?limit=20": ok({ schema: 1, turns: [], more: false }),
      "/chat/turns?before=turn_5&limit=20": ok({ schema: 1, turns: [], more: false }),
    })
    await history()
    await history("turn_5")
    expect(calls.map((c) => c.path)).toEqual(["/chat/turns?limit=20", "/chat/turns?before=turn_5&limit=20"])
  })

  test("approvals and confirmations send exactly the contract's fields", async () => {
    const { calls } = mockApi({
      "POST /approvals/act_1/code": ok({}),
      "POST /approvals/act_1": ok({}),
      "POST /approvals/act_1/deny": ok({}),
      "POST /confirmations/cnf_1/code": ok({}),
      "POST /confirmations/cnf_1": ok({}),
    })
    await approvalCode("act_1", "sha256:h")
    await approve("act_1", "sha256:h", "k7q-4mz")
    await deny("act_1", "sha256:h")
    await confirmationCode("cnf_1", "sha256:d")
    await answer("cnf_1", "yes", "sha256:d", "K7Q 4MZ")
    await answer("cnf_1", "yes", "sha256:d")
    await answer("cnf_1", "no", "sha256:d", "K7Q4MZ")
    expect(calls.map((c) => c.body)).toEqual([
      { payload_hash: "sha256:h" },
      { payload_hash: "sha256:h", code: "K7Q4MZ" },
      { payload_hash: "sha256:h" },
      { digest: "sha256:d" },
      { answer: "yes", digest: "sha256:d", code: "K7Q4MZ" },
      { answer: "yes", digest: "sha256:d" },
      { answer: "no", digest: "sha256:d" }, // a code goes with a yes only
    ])
  })

  test("an id with a slash or a dot never reaches a path", async () => {
    mockApi()
    await expect(approvalCode("../me", "h")).rejects.toBeInstanceOf(ApiError)
  })
})

describe("codes", () => {
  test("typed back, case, spaces and hyphens are ignored; shown as XXX-XXX", () => {
    expect(normaliseCode(" k7q-4mz ")).toBe("K7Q4MZ")
    expect(displayCode("K7Q4MZ")).toBe("K7Q-4MZ")
    expect(displayCode("K7Q-4MZ")).toBe("K7Q-4MZ")
  })
})

describe("features", () => {
  test("/me.features wins; an absent list means probe", () => {
    expect(featuresFromMe(undefined)).toBeNull()
    expect(featuresFromMe(["chat", "approvals"])).toEqual({
      chat: "on",
      commands: "waiting",
      confirmations: "waiting",
      approvals: "on",
    })
  })

  test("a probe only reads, a 404 is waiting, and commands is never probed", async () => {
    const { calls } = mockApi({ "/chat/turns?limit=1": ok({ schema: 1, turns: [], more: false }) })
    const found = await probeFeatures()
    expect(found).toEqual({ chat: "on", confirmations: "waiting", approvals: "waiting" })
    expect(calls.every((c) => c.method === "GET")).toBe(true)
    expect(calls.map((c) => c.path).sort()).toEqual(["/chat/turns?limit=1", "/confirmations"])
  })

  test("any other failure keeps the last value", async () => {
    mockApi({
      "/chat/turns?limit=1": failure(500, "source_unavailable", "x"),
      "/confirmations": () => {
        throw new TypeError("down")
      },
    })
    expect(await probeFeatures()).toEqual({})
  })
})

describe("refusals map from category and reason, never from status or message", () => {
  test("every reason of the contract has a line of its own", () => {
    const reasons = [
      "lan_read_only",
      "secret_shaped",
      "hourly_cap",
      "interface_cap",
      "queue_full",
      "session_rate",
      "code_rate",
      "too_many_codes",
      "already_decided",
      "hash_mismatch",
      "superseded_or_decided",
      "recovery_hold",
      "tap_item",
    ]
    const seen = new Set<string>()
    for (const reason of reasons) {
      const key = refusalKey(new ApiError(409, "permission_denied", "ignored", reason))
      expect(key).not.toBe("refGeneral")
      seen.add(key)
    }
    expect(seen.size).toBe(reasons.length)
  })

  test("the status and the message do not matter", () => {
    expect(refusalKey(new ApiError(200, "rate_limited", "Your question was fine", "queue_full"))).toBe("refQueue")
    expect(refusalKey(new ApiError(500, "approval_expired", ""))).toBe("refExpired")
  })

  test("an unknown reason gets the general line, and a lan refusal depends on where it came from", () => {
    expect(refusalKey(new ApiError(418, "permission_denied", "", "something_new"))).toBe("refGeneral")
    expect(refusalKey(new ApiError(403, "permission_denied", "", "lan_read_only"), "approval")).toBe("refLanApproval")
    expect(refusalKey(new ApiError(403, "permission_denied", "", "lan_read_only"), "other")).toBe("refLan")
    expect(refusalKey(new ApiError(400, "invalid_input", ""), "code")).toBe("refWrongCode")
    expect(en.refLan).toBe("Do this on the computer.")
    expect(en.refLanApproval).toBe("Approve on the computer.")
  })
})
