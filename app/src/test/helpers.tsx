import { render } from "@testing-library/react"
import { vi } from "vitest"
import { App } from "@/App"
import { fixtureRoute, type Routed } from "@/api/fixtures"

export type Overrides = Record<string, Routed | (() => Routed | Promise<Routed>)>

export interface Call {
  method: string
  path: string
  body: unknown
}

/**
 * Answers `/api/v1/...` from the fixtures, with per-route overrides, and records every call. The
 * fetch stub is the only network the tests have.
 */
export function mockApi(overrides: Overrides = {}) {
  const calls: Call[] = []
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const path = url.replace(/^\/api\/v1/, "")
    const method = init?.method ?? "GET"
    calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    const override = overrides[path]
    const routed = override ? (typeof override === "function" ? await override() : override) : fixtureRoute(method, path)
    if (routed.status === 204) return new Response(null, { status: 204 })
    return new Response(JSON.stringify(routed.body), {
      status: routed.status,
      headers: { "Content-Type": "application/json" },
    })
  })
  vi.stubGlobal("fetch", fetchMock)
  return { fetchMock, calls }
}

export function ok(body: unknown): Routed {
  return { status: 200, body }
}

export function failure(status: number, category: string, message: string): Routed {
  return { status, body: { schema: 1, error: { category, message } } }
}

export function renderApp(hash = "#/today") {
  window.location.hash = hash
  return render(<App />)
}
