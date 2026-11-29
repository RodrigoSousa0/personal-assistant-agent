import "@testing-library/jest-dom/vitest"
import { configure } from "@testing-library/react"
import { afterEach, beforeEach, vi } from "vitest"

// The app polls and probes on mount; on a busy machine the default 1 s is too tight to be a test.
configure({ asyncUtilTimeout: 4000 })
import { resetEnvironment, installMatchMedia } from "./environment"

beforeEach(() => {
  installMatchMedia()
  window.localStorage.clear()
  window.history.replaceState(null, "", "/")
})

afterEach(() => {
  resetEnvironment()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  delete document.documentElement.dataset.glassTier
  document.documentElement.dataset.theme = "dusk"
})
