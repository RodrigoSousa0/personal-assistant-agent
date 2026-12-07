import { deviceKey, forgetDevice, pairProof, readDevice, signedHeaders, writeDevice } from "./device"
import { hasFixtureFlag } from "./fixtureFlag"

// The one place that talks to the server. Reads and the session routes; every other write call
// lives in `harness.ts` and goes through `api()` below, so a 401 and an error are handled once.

export class ApiError extends Error {
  readonly status: number
  readonly category: string
  /** `error.reason` of the AD-38 routes, `null` where the category says enough. */
  readonly reason: string | null
  constructor(status: number, category: string, message: string, reason: string | null = null) {
    super(message)
    this.status = status
    this.category = category
    this.reason = reason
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

export function writeToken(token: string): void {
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

/** The two calls made before there is a token: the login code, and a phone's pairing (AD-39). */
function isSignIn(path: string, init: Init): boolean {
  return (path === "/session" || path === "/pair") && init.method === "POST"
}

async function send(path: string, init: Init): Promise<Answer> {
  // Dev only: `npm run dev` with `?fixtures` answers from recorded fixtures. The demo bundle
  // (`npm run build:demo`, Vite mode "demo") always answers from them and never fetches. Both are
  // constants in the built app (`DEV` false, `MODE` "production"), so this branch and the fixtures
  // leave the production bundle.
  if (import.meta.env.MODE === "demo" || (import.meta.env.DEV && hasFixtureFlag(window.location.search))) {
    const { fixtureRoute } = await import("./fixtures")
    return fixtureRoute(init.method ?? "GET", path, init.json)
  }
  const method = init.method ?? "GET"
  // Serialised once, so the signature covers exactly the bytes sent.
  const sent = init.json === undefined ? undefined : JSON.stringify(init.json)
  const response = await fetch(`/api/v1${path}`, {
    method,
    credentials: "omit",
    headers: {
      Accept: "application/json",
      ...(isSignIn(path, init) || readToken() === null ? {} : { Authorization: `Bearer ${readToken()}` }),
      ...(sent === undefined ? {} : { "Content-Type": "application/json" }),
      // A paired phone signs every request, reads included (AD-39), so a sniffed token reads nothing.
      ...(isSignIn(path, init) ? {} : signedHeaders(method, `/api/v1${path}`, sent ?? "")),
    },
    body: sent,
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
  const error = (
    answer.body as { error?: { category?: unknown; message?: unknown; reason?: unknown } } | null
  )?.error
  const category = typeof error?.category === "string" ? error.category : "source_unavailable"
  const message = typeof error?.message === "string" ? error.message : ""
  const reason = typeof error?.reason === "string" ? error.reason : null
  return new ApiError(answer.status, category, message, reason)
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
  // A refused login link is not a sign-out: a token the owner already holds may still be valid
  // (the link was old, or used in another tab). Any other 401 means the token itself is refused.
  if (answer.status === 401 && !isSignIn(path, init)) {
    // A paired phone forgets its key and token only when the token is refused (unknown or revoked).
    // A refused signature (a clock more than 120 s off, or a request someone else sent) keeps both:
    // forgetting would let anyone on the Wi-Fi unpair the phone with one forged write.
    if (readDevice() !== null && error.reason === "device_signature") {
      throw new ApiError(401, error.category, error.message, "signature")
    }
    if (readDevice() !== null) forgetDevice()
    clearToken()
    onUnauthorized?.()
  }
  throw error
}

// The session routes: the only writes besides the AD-38 ones in `harness.ts`. They are here so the
// 401 rule above (a refused login is not a sign-out) sits next to the code that makes the call.

/** `POST /session`: redeems a one-time login code and stores the token it answers with. */
export async function exchangeLoginCode(code: string): Promise<void> {
  await api<null>("/session", { method: "POST", json: { code } })
}

/** `POST /pair` from the phone (AD-39): sends the code, the label and the proof, never the secret.
 * The answer's token is stored by `api()` like a session token; the key stays on this phone. */
export async function pairDevice(code: string, secret: Uint8Array, label: string): Promise<void> {
  const key = deviceKey(secret)
  // A refused pairing keeps whatever token this browser already had: `api()` writes the new one only
  // on success, so the answer itself (not storage, which may hold an older token) proves it came.
  const answer = await api<{ device_id?: unknown; token?: unknown } | null>("/pair", {
    method: "POST",
    json: { code, label, proof: pairProof(key, code, label) },
  })
  const id = answer?.device_id
  const token = answer?.token
  if (typeof id !== "string" || id === "" || typeof token !== "string" || token === "") {
    // a new token without a device id is useless here: no key signs for it
    if (typeof token === "string" && token !== "") clearToken()
    throw new ApiError(0, "source_unavailable", "")
  }
  writeDevice(id, key)
}

/** `DELETE /session`: ends this session on the server and forgets the token here. */
export async function endSession(): Promise<void> {
  await api<null>("/session", { method: "DELETE" })
}
