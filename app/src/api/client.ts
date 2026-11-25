import { hasFixtureFlag } from "./fixtureFlag"

// The one place that talks to the server. Reads and the session routes only: actions are APP-3.

export class ApiError extends Error {
  readonly status: number
  readonly category: string
  constructor(status: number, category: string, message: string) {
    super(message)
    this.status = status
    this.category = category
  }
}

const TOKEN_KEY = "john_session_token"

/** The session token, kept in `localStorage` (scoped to this origin, port included). Storage that
 * is unavailable or refuses a write means "signed out", never an exception. */
export function readToken(): string | null {
  try {
    return window.localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

function writeToken(token: string): void {
  try {
    window.localStorage.setItem(TOKEN_KEY, token)
  } catch {
    // storage unavailable: the app stays signed out
  }
}

export function clearToken(): void {
  try {
    window.localStorage.removeItem(TOKEN_KEY)
  } catch {
    // nothing to clear
  }
}

let onUnauthorized: (() => void) | null = null

/** One handler for every 401: the app shows its sign-in screen. */
export function setUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorized = handler
}

interface Answer {
  status: number
  body: unknown
}

interface Init {
  method?: string
  json?: unknown
}

function isSignIn(path: string, init: Init): boolean {
  return path === "/session" && init.method === "POST"
}

async function send(path: string, init: Init): Promise<Answer> {
  // Dev only: `npm run dev` with `?fixtures` answers from recorded fixtures. `import.meta.env.DEV`
  // is a constant false in the built app, so this branch and the fixtures leave the bundle.
  if (import.meta.env.DEV && hasFixtureFlag(window.location.search)) {
    const { fixtureRoute } = await import("./fixtures")
    return fixtureRoute(init.method ?? "GET", path)
  }
  const response = await fetch(`/api/v1${path}`, {
    method: init.method ?? "GET",
    credentials: "omit",
    headers: {
      Accept: "application/json",
      ...(isSignIn(path, init) || readToken() === null ? {} : { Authorization: `Bearer ${readToken()}` }),
      ...(init.json === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: init.json === undefined ? undefined : JSON.stringify(init.json),
  })
  if (response.status === 204) return { status: 204, body: null }
  let body: unknown = null
  try {
    body = await response.json()
  } catch {
    body = null
  }
  return { status: response.status, body }
}

function errorFrom(answer: Answer): ApiError {
  const error = (answer.body as { error?: { category?: unknown; message?: unknown } } | null)?.error
  const category = typeof error?.category === "string" ? error.category : "source_unavailable"
  const message = typeof error?.message === "string" ? error.message : ""
  return new ApiError(answer.status, category, message)
}

export async function api<T>(path: string, init: Init = {}): Promise<T> {
  let answer: Answer
  try {
    answer = await send(path, init)
  } catch {
    // The server is not reachable (John stopped, or the network is down).
    throw new ApiError(0, "source_unavailable", "")
  }
  if (answer.status >= 200 && answer.status < 300) {
    if (isSignIn(path, init)) {
      const token = (answer.body as { token?: unknown } | null)?.token
      if (typeof token === "string" && token !== "") writeToken(token)
    } else if (path === "/session" && init.method === "DELETE") {
      clearToken()
    }
    return answer.body as T
  }
  const error = errorFrom(answer)
  if (answer.status === 401) {
    clearToken()
    onUnauthorized?.()
  }
  throw error
}
