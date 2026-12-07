import { act, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { POLL_MS, useResource } from "@/api/useResource"
import { today, type Routed } from "@/api/fixtures"
import { failure, mockApi, ok, renderApp, withFeatures } from "@/test/helpers"

// Section 8: the visible screen is re-read every 5 s while the tab is visible and not when hidden.

function Reader() {
  useResource("/memory")
  return null
}

let visibility: DocumentVisibilityState = "visible"

beforeEach(() => {
  visibility = "visible"
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility })
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

describe("polling", () => {
  test("re-reads every 5 seconds while the tab is visible", async () => {
    const { calls } = mockApi()
    render(<Reader />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(calls).toHaveLength(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 2)
    })
    expect(calls).toHaveLength(3)
  })

  test("stops while the tab is hidden and catches up when it is shown", async () => {
    const { calls } = mockApi()
    render(<Reader />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    visibility = "hidden"
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 3)
    })
    expect(calls).toHaveLength(1)
    visibility = "visible"
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(calls).toHaveLength(2)
  })

  test("stops for good when the screen goes away", async () => {
    const { calls } = mockApi()
    const view = render(<Reader />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    view.unmount()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 3)
    })
    expect(calls).toHaveLength(1)
  })

  test("a slow read is not started again while it is open", async () => {
    let answer: (value: Routed) => void = () => undefined
    const { calls } = mockApi({
      "/today": () => new Promise<Routed>((resolve) => (answer = resolve)),
    })
    function Today() {
      useResource("/today")
      return null
    }
    render(<Today />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 4)
    })
    expect(calls.filter((c) => c.path === "/today")).toHaveLength(1)
    // Once it answers, the next tick reads again.
    await act(async () => {
      answer(ok(today))
      await vi.advanceTimersByTimeAsync(POLL_MS)
    })
    expect(calls.filter((c) => c.path === "/today").length).toBeGreaterThan(1)
  })

  test("a visibility change while a read is open does not start a second one", async () => {
    const { calls } = mockApi({ "/today": () => new Promise<Routed>(() => undefined) })
    function Today() {
      useResource("/today")
      return null
    }
    render(<Today />)
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(calls.filter((c) => c.path === "/today")).toHaveLength(1)
  })
})

describe("the feature probes", () => {
  const probes = (calls: { path: string }[], path: string) => calls.filter((c) => c.path === path).length
  const flush = async (ms: number) => {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms)
    })
  }

  test("run at sign-in and at most once per 5 minutes, however often the screen is re-read", async () => {
    const { calls } = mockApi()
    renderApp("#/today")
    await flush(0)
    expect(probes(calls, "/confirmations")).toBe(1)
    expect(probes(calls, "/chat/turns?limit=1")).toBe(1)
    await flush(4 * 60_000) // 12 re-reads of /me later (20 s poll)
    expect(calls.filter((c) => c.path === "/me").length).toBeGreaterThan(10)
    expect(probes(calls, "/confirmations")).toBe(1)
    await flush(61_000)
    expect(probes(calls, "/confirmations")).toBe(2)
  })

  test("/me.features overrides the probes", async () => {
    const { calls } = mockApi(withFeatures(["chat"]))
    renderApp("#/chat")
    await flush(0)
    await flush(6 * 60_000)
    expect(probes(calls, "/confirmations")).toBe(0)
    expect(probes(calls, "/chat/turns?limit=1")).toBe(0)
    // Chat is on from the list alone: the composer is enabled.
    expect(screen.getByRole("textbox", { name: "Message John" })).toBeEnabled()
  })

  test("a 500 from a probe keeps the last value and shows no error screen", async () => {
    let round = 0
    mockApi({
      "/chat/turns?limit=1": () => {
        round += 1
        return round === 1 ? ok({ schema: 1, turns: [], more: false }) : failure(500, "source_unavailable", "x")
      },
      "/chat/turns?limit=20": ok({ schema: 1, turns: [], more: false }),
    })
    renderApp("#/chat")
    await flush(0)
    expect(screen.getByRole("textbox", { name: "Message John" })).toBeEnabled()
    await flush(5 * 60_000 + 1000)
    expect(round).toBeGreaterThan(1)
    expect(screen.getByRole("textbox", { name: "Message John" })).toBeEnabled()
    expect(screen.queryByText("Something went wrong. Reload John AI.")).toBeNull()
  })

  test("a 404 is waiting, never an error screen", async () => {
    mockApi()
    renderApp("#/chat")
    await flush(0)
    expect(screen.getByRole("textbox", { name: "Message John" })).toBeDisabled()
    expect(screen.queryByText("Something went wrong. Reload John AI.")).toBeNull()
  })
})


describe("custom poll interval", () => {
  test("a resource given a longer interval is not re-read at the default one", async () => {
    const { calls } = mockApi()
    function Slow() {
      useResource("/memory", POLL_MS * 4)
      return null
    }
    render(<Slow />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 3)
    })
    expect(calls).toHaveLength(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS)
    })
    expect(calls).toHaveLength(2)
  })
})
