import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { api, ApiError, readToken, setUnauthorizedHandler } from "@/api/client"

// The session is a bearer token in localStorage: stored from the sign-in answer, sent on every
// call, dropped on any 401 and after sign-out. No cookie is sent or relied on.

interface Sent {
  path: string
  headers: Record<string, string>
  credentials: RequestCredentials | undefined
}

function stubFetch(answers: Array<{ status: number; body: unknown }>): Sent[] {
  const sent: Sent[] = []
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string, init: RequestInit) => {
      sent.push({ path, headers: init.headers as Record<string, string>, credentials: init.credentials })
      const next = answers.shift() ?? { status: 200, body: {} }
      return { status: next.status, json: async () => next.body } as Response
    }),
  )
  return sent
}

describe("session token", () => {
  beforeEach(() => window.localStorage.clear())
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    setUnauthorizedHandler(null)
  })

  test("the token from the sign-in answer is stored and sent on every later call", async () => {
    const sent = stubFetch([
      { status: 200, body: { schema: 1, token: "tok-1" } },
      { status: 200, body: { schema: 1 } },
    ])
    await api("/session", { method: "POST", json: { code: "abc" } })
    expect(readToken()).toBe("tok-1")
    await api("/me")

    expect(sent[0]?.headers.Authorization).toBeUndefined()
    expect(sent[1]?.headers.Authorization).toBe("Bearer tok-1")
    expect(sent.every((s) => s.credentials === "omit")).toBe(true)
  })

  test("any 401 clears the token and calls the unauthorized handler", async () => {
    window.localStorage.setItem("john_session_token", "old")
    const onOut = vi.fn()
    setUnauthorizedHandler(onOut)
    stubFetch([{ status: 401, body: { error: { category: "permission_denied", message: "x" } } }])

    await expect(api("/me")).rejects.toBeInstanceOf(ApiError)
    expect(readToken()).toBeNull()
    expect(onOut).toHaveBeenCalledOnce()
  })

  test("a refused login link neither clears the stored token nor signs the app out", async () => {
    window.localStorage.setItem("john_session_token", "still-valid")
    const onOut = vi.fn()
    setUnauthorizedHandler(onOut)
    const sent = stubFetch([{ status: 401, body: { error: { category: "permission_denied", message: "x" } } }])

    await expect(api("/session", { method: "POST", json: { code: "old" } })).rejects.toBeInstanceOf(ApiError)
    expect(readToken()).toBe("still-valid")
    expect(onOut).not.toHaveBeenCalled()
    // The login request itself never carries the stored token.
    expect(sent[0]?.headers.Authorization).toBeUndefined()
  })

  test("the reason of an AD-38 refusal is kept, beside its category", async () => {
    stubFetch([{ status: 429, body: { error: { category: "rate_limited", reason: "queue_full", message: "x" } } }])
    await expect(api("/chat/messages", { method: "POST", json: {} })).rejects.toMatchObject({
      status: 429,
      category: "rate_limited",
      reason: "queue_full",
    })
  })

  test("signing out sends the token and then forgets it", async () => {
    window.localStorage.setItem("john_session_token", "tok-2")
    const sent = stubFetch([{ status: 204, body: null }])
    await api("/session", { method: "DELETE" })

    expect(sent[0]?.headers.Authorization).toBe("Bearer tok-2")
    expect(readToken()).toBeNull()
  })

  test("storage that throws means signed out, never an exception", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    const sent = stubFetch([
      { status: 200, body: { schema: 1, token: "tok-3" } },
      { status: 200, body: {} },
    ])
    await api("/session", { method: "POST", json: { code: "abc" } })
    await api("/me")

    expect(readToken()).toBeNull()
    expect(sent[1]?.headers.Authorization).toBeUndefined()
  })
})
