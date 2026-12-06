import { fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { vi } from "vitest"
import { App } from "@/App"
import { fixtureRoute, me, type Routed } from "@/api/fixtures"
import { timing } from "@/api/harness"

export interface Call {
  method: string
  path: string
  body: unknown
}

/** A route's answer, or a function of the call. A key is `/path` (any method) or `POST /path`. */
export type Override = Routed | ((call: Call) => Routed | Promise<Routed>)
export type Overrides = Record<string, Override>

/**
 * Answers `/api/v1/...` from the fixtures, with per-route overrides, and records every call. The
 * fetch stub is the only network the tests have. A route the fixtures do not know answers 404, so
 * a server with only the read API (the AD-38 routes not built) is the default.
 */
export function mockApi(overrides: Overrides = {}) {
  const calls: Call[] = []
  timing.retryMs = 0
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const path = url.replace(/^\/api\/v1/, "")
    const method = init?.method ?? "GET"
    const call: Call = { method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined }
    calls.push(call)
    const override = overrides[`${method} ${path}`] ?? overrides[path]
    const routed = override
      ? typeof override === "function"
        ? await override(call)
        : override
      : fixtureRoute(method, path, call.body)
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

export function failure(status: number, category: string, message: string, reason?: string | null): Routed {
  return {
    status,
    body: { schema: 1, error: { category, message, ...(reason ? { reason } : {}) } },
  }
}

/** `/me` that says which AD-38 route groups the server serves (gap G1). */
export function withFeatures(
  features: string[],
  extra: Partial<typeof me> = {},
): Record<string, Routed> {
  return { "/me": ok({ ...me, features, ...extra }) }
}

export const ALL = ["chat", "commands", "confirmations", "approvals"]

/**
 * APP-7: on a desktop Memory opens on its Map; the List is the view with the rows, Pin and Forget.
 * Tests of the rows pick it first, as an owner would.
 */
export async function showMemoryList(): Promise<void> {
  const group = await screen.findByRole("group", { name: "View" })
  fireEvent.click(within(group).getByRole("button", { name: "List" }))
}

/**
 * UX-A: Today shows one decision at a time, in the focus card. A row of "Needs you" (named by its
 * title) opens its decision there; this returns the focus card once it shows it.
 */
export async function openNeed(title: string | RegExp): Promise<HTMLElement> {
  const row = () => {
    const heading = screen.queryByRole("heading", { name: /^Needs you/ })
    return heading ? within(heading.closest("section") as HTMLElement).queryByRole("button", { name: title }) : null
  }
  const shown = () => {
    const focus = screen.queryByTestId("focus-card")
    return focus !== null && within(focus).queryAllByText(title).length > 0
  }
  // Already the focus (it was first), or one row below it.
  await waitFor(() => {
    if (row() === null && !shown()) throw new Error(`no need named ${String(title)}`)
  })
  const button = row()
  if (button) fireEvent.click(button)
  return screen.findByTestId("focus-card")
}

/** The held change "tap" (cnf_tap01) or "code" (cnf_code01) of the fixtures, opened in the focus card. */
export async function openHeld(which: "tap" | "code"): Promise<HTMLElement> {
  const focus = await openNeed(which === "tap" ? "Move the reminder to tomorrow at 09:00" : /^Add to trusted sites/)
  return within(focus).findByTestId("confirmation-card")
}

/** The focus card's approval: on a computer it is on the card; on a phone "Answer" opens its sheet. */
export async function openApproval(): Promise<HTMLElement> {
  await waitFor(() => {
    const focus = screen.getByTestId("focus-card")
    if (!within(focus).queryByTestId("approval-card") && !within(focus).queryByRole("button", { name: /^Answer/ })) throw new Error("no approval yet")
  })
  const answer = within(screen.getByTestId("focus-card")).queryByRole("button", { name: /^Answer/ })
  if (answer) fireEvent.click(answer)
  return screen.findByTestId("approval-card")
}

export function renderApp(hash = "#/today") {
  window.location.hash = hash
  return render(<App />)
}

/** The calls of one kind, for assertions on what was written. */
export function posts(calls: Call[]): Call[] {
  return calls.filter((c) => c.method === "POST")
}

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
export const isUuidV4 = (value: unknown): boolean => typeof value === "string" && UUID_V4.test(value)
