import "@testing-library/jest-dom/vitest"
import { configure } from "@testing-library/react"
import { afterEach, beforeEach, vi } from "vitest"

// The app polls and probes on mount; on a busy machine the default 1 s is too tight to be a test.
configure({ asyncUtilTimeout: 4000 })
import { resetEnvironment, installMatchMedia } from "./environment"

beforeEach(() => {
  // The fixtures' morning (approvals still open), moving with real time; a test that needs its own
  // clock calls useFakeTimers again.
  vi.useFakeTimers({ toFake: ["Date"], shouldAdvanceTime: true })
  vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
  installMatchMedia()
  window.localStorage.clear()
  window.history.replaceState(null, "", "/")
})

afterEach(() => {
  vi.useRealTimers()
  resetEnvironment()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  delete document.documentElement.dataset.glassTier
  document.documentElement.dataset.theme = "dusk"
})
