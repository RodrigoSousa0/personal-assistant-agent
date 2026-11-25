import { act, render } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { POLL_MS, useResource } from "@/api/useResource"
import { mockApi } from "@/test/helpers"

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
})
