import "@testing-library/jest-dom/vitest"
import { afterEach, beforeEach, vi } from "vitest"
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
