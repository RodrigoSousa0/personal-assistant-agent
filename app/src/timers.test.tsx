import { act, render } from "@testing-library/react"
import { Profiler } from "react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { POLL_MS, useResource } from "@/api/useResource"
import { useCountdown } from "@/lib/useNow"
import { mockApi, ok } from "@/test/helpers"

// Audit 3, findings 18c and 18d: an unchanged poll renders nothing, and a clock with nothing to
// count runs no timer.

beforeEach(() => vi.useFakeTimers({ now: new Date("2026-12-01T10:00:00Z") }))
afterEach(() => vi.useRealTimers())

describe("polling renders", () => {
  test("an unchanged answer does not render again, a changed one does", async () => {
    let body: unknown = { n: 1 }
    mockApi({ "/memory": () => ok(body) })
    // Commits, not function calls: React may call a component once more before it bails out.
    let renders = 0
    function Reader() {
      useResource("/memory")
      return null
    }
    render(
      <Profiler id="reader" onRender={() => (renders += 1)}>
        <Reader />
      </Profiler>,
    )
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })
    const settled = renders
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 3)
    })
    expect(renders).toBe(settled)
    body = { n: 2 }
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS)
    })
    expect(renders).toBe(settled + 1)
  })
})

describe("countdown timer", () => {
  function Probe({ deadline }: { deadline: string }) {
    useCountdown(deadline)
    return null
  }
  const timers = async (deadline: string) => {
    render(<Probe deadline={deadline} />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    return vi.getTimerCount()
  }

  test("runs no interval without a deadline", async () => {
    expect(await timers("")).toBe(0)
  })

  test("runs one interval while counting and none once the deadline has passed", async () => {
    expect(await timers("2026-12-01T10:00:05Z")).toBe(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000)
    })
    expect(vi.getTimerCount()).toBe(0)
  })

  test("runs no interval for a deadline already in the past", async () => {
    expect(await timers("2026-12-01T09:00:00Z")).toBe(0)
  })
})
