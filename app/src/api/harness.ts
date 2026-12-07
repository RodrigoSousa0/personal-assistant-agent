import { recordApproval } from "@/lib/witness"
import { api, ApiError } from "./client"
import type {
  ApprovalAnswer,
  ApprovalCardData,
  ChatAnswer,
  CodeAnswer,
  ConfirmAnswer,
  Confirmations,
  Feature,
  Pairing,
  Turn,
  TurnsPage,
} from "./types"

// The one module that talks to the AD-38 routes (docs/slices/APP-api-v1.md, "AD-38 additions").
// Every write to chat, commands, confirmations and approvals is here, so the rules sit in one
// place: the body of each request is built here and nowhere else, a command's text comes from a
// builder, the code and the payload hash are sent exactly as the contract says, and no request
// carries a nonce, an `/approve` line or a path to `reissue`. Screens never call `api()` for a
// write; they call these functions, and only while the matching feature is on.

export type FeatureState = "on" | "waiting"
export type Language = "en" | "pt" | null

/** Delay between the retries of a lost request. Tests set it to 0. */
export const timing = { retryMs: 400 }

const RETRIES = 3
const FINAL: ReadonlySet<string> = new Set(["answered", "refused", "expired", "stopped", "erased"])

export function isFinal(state: string): boolean {
  return FINAL.has(state)
}

// --- ids and shapes --------------------------------------------------------------------------

/**
 * A UUID v4 for one chat line, from `crypto.getRandomValues`. `randomUUID` exists only in a secure
 * context, and the phone reaches the app over plain HTTP. The id is an idempotency key: a retry
 * after a lost answer sends the same one.
 */
export function clientId(): string {
  const bytes = new Uint8Array(16)
  window.crypto.getRandomValues(bytes)
  bytes[6] = ((bytes[6] ?? 0) & 0x0f) | 0x40
  bytes[8] = ((bytes[8] ?? 0) & 0x3f) | 0x80
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0"))
  return [hex.slice(0, 4), hex.slice(4, 6), hex.slice(6, 8), hex.slice(8, 10), hex.slice(10)]
    .map((part) => part.join(""))
    .join("-")
}

const REF = /^[A-Za-z0-9_-]{1,80}$/

/** An id from the server goes into a command line, so it is checked for shape first: one token. */
function ref(value: string): string {
  if (!REF.test(value)) throw new ApiError(0, "invalid_input", "")
  return value
}

const path = (value: string): string => encodeURIComponent(ref(value))

// --- command text: the only builders ----------------------------------------------------------

/** Snooze presets the app offers; anything else is the owner's own words. */
export type SnoozePreset = "3h" | "tomorrow"

function oneLine(words: string): string {
  return words.replace(/\s+/g, " ").trim()
}

export const command = {
  done: (id: string): string => `/done ${ref(id)}`,
  accept: (id: string): string => `/accept ${ref(id)}`,
  dismiss: (id: string): string => `/dismiss ${ref(id)}`,
  /** "3h" is sent as `in 3h`: a bare `3h` reads as 03:00 and is asked back (`HOURS_OR_CLOCK`). */
  snooze: (id: string, when: SnoozePreset | string): string => {
    if (when === "3h") return `/snooze ${ref(id)} in 3h`
    if (when === "tomorrow") return `/snooze ${ref(id)} tomorrow 09:00`
    return command.snoozeWords(id, when)
  },
  /** The owner's own words, one line; John's router reads them. */
  snoozeWords: (id: string, words: string): string => {
    const line = oneLine(words)
    if (line === "") throw new ApiError(0, "invalid_input", "")
    return `/snooze ${ref(id)} ${line}`
  },
  /** Comes back `held`: without `confirm` the router only previews, and nothing is forgotten. */
  memoryForget: (note: string): string => `/memory forget ${ref(note)} confirm`,
  memoryPin: (note: string): string => `/memory pin ${ref(note)}`,
  memoryUnpin: (note: string): string => `/memory unpin ${ref(note)}`,
  forgetChat: (): string => "/forget chat",
  /** Comes back `held`: the owner confirms it with the app code. */
  forgetChatConfirm: (): string => "/forget chat confirm",
} as const

/**
 * A structural check for the shapes the server refuses as secrets (contract, step 5): an
 * `/approve` command, `sha256:` and 64 hex digits, a `/sites confirm` or `/sources confirm` line.
 * It looks at shapes, never at meaning. A line like this is refused here, before any request, so
 * it is neither sent nor stored nor echoed.
 */
export function secretShaped(text: string): boolean {
  return (
    /(^|\s)\/approve(\s|$)/i.test(text) ||
    /sha256:[0-9a-f]{64}/i.test(text) ||
    /\/(sites|sources)\s+confirm(\s|$)/i.test(text)
  )
}

// --- sending ----------------------------------------------------------------------------------

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

function retryable(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 0 || error.status === 503)
}

/** Runs a call, repeating it up to three times after a network failure or a 503. The caller keeps
 * the same body, so a repeated chat line carries the same `client_id`. */
async function withRetry<T>(call: () => Promise<T>): Promise<T> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await call()
    } catch (error) {
      if (!retryable(error) || attempt >= RETRIES) throw error
      await wait(timing.retryMs)
    }
  }
}

function checkedAnswer(body: unknown): ChatAnswer {
  const kind = (body as { kind?: unknown } | null)?.kind
  if (kind === "command" || kind === "held" || kind === "question") return body as ChatAnswer
  throw new ApiError(0, "source_unavailable", "")
}

/**
 * `POST /chat/messages`: one line the owner typed. The server decides whether it is a command, a
 * held command or a question. `id` is given on a manual retry so the first outcome comes back.
 */
export async function sendLine(
  text: string,
  language: Language,
  id: string = clientId(),
): Promise<ChatAnswer> {
  const body = { client_id: id, text, language }
  const call = () => api<unknown>("/chat/messages", { method: "POST", json: body })
  // A question is safe to repeat: the same `client_id` returns the first outcome. A command line is
  // never repeated by the app on its own (no hidden retries in a write path, AGENTS.md); the owner
  // taps Retry, which sends the same `client_id`.
  const answer = text.startsWith("/") ? await call() : await withRetry(call)
  return checkedAnswer(answer)
}

/** A question: the owner's words verbatim. A `/` line is never a question, so it is refused here. */
export async function ask(text: string, language: Language, id?: string) {
  if (text.startsWith("/")) throw new ApiError(0, "invalid_input", "")
  const answer = await sendLine(text, language, id)
  if (answer.kind !== "question") throw new ApiError(0, "source_unavailable", "")
  return answer
}

export const getTurn = async (turnId: string): Promise<Turn> => api<Turn>(`/chat/turns/${path(turnId)}`)

export async function history(before?: string, limit = 20): Promise<TurnsPage> {
  const query = before === undefined ? `limit=${limit}` : `before=${path(before)}&limit=${limit}`
  return api<TurnsPage>(`/chat/turns?${query}`)
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(done, ms)
    signal.addEventListener("abort", done, { once: true })
    function done() {
      window.clearTimeout(timer)
      signal.removeEventListener("abort", done)
      resolve()
    }
  })
}

function untilVisible(signal: AbortSignal): Promise<void> {
  if (document.visibilityState === "visible") return Promise.resolve()
  return new Promise((resolve) => {
    const done = () => {
      if (document.visibilityState === "visible" || signal.aborted) {
        document.removeEventListener("visibilitychange", done)
        signal.removeEventListener("abort", done)
        resolve()
      }
    }
    document.addEventListener("visibilitychange", done)
    signal.addEventListener("abort", done, { once: true })
  })
}

export interface PollHandlers {
  onTurn: (turn: Turn) => void
  /** The turn is gone (404): the conversation was forgotten. */
  onGone: () => void
  signal: AbortSignal
}

/**
 * Polls one turn at the server's `poll_after_ms`, one request at a time, paused while the tab is
 * hidden, and stops at a final state, a 404 or an abort. A poll is a read: it never wakes the
 * server's ask step and never counts against a cap.
 */
export async function pollTurn(turnId: string, firstDelayMs: number | null, h: PollHandlers) {
  let delay = firstDelayMs ?? 1000
  while (!h.signal.aborted) {
    await sleep(delay, h.signal)
    await untilVisible(h.signal)
    if (h.signal.aborted) return
    try {
      const turn = await getTurn(turnId)
      if (h.signal.aborted) return
      h.onTurn(turn)
      if (isFinal(turn.state)) return
      delay = turn.poll_after_ms ?? delay
    } catch (error) {
      if (h.signal.aborted) return
      if (error instanceof ApiError && error.status === 404) {
        h.onGone()
        return
      }
      if (error instanceof ApiError && error.status === 401) return // the sign-in screen is up
      delay = 3000
    }
  }
}

// --- approvals and confirmations ---------------------------------------------------------------

export const approvalCard = async (actionId: string): Promise<ApprovalCardData> =>
  api<ApprovalCardData>(`/approvals/${path(actionId)}`)

export const approvalCode = async (actionId: string, payloadHash: string): Promise<CodeAnswer> =>
  api<CodeAnswer>(`/approvals/${path(actionId)}/code`, {
    method: "POST",
    json: { payload_hash: payloadHash },
  })

/** The body is exactly `{payload_hash, code}`. The code is what the owner typed from the card. */
export async function approve(actionId: string, payloadHash: string, code: string): Promise<ApprovalAnswer> {
  const answer = await api<ApprovalAnswer>(`/approvals/${path(actionId)}`, {
    method: "POST",
    json: { payload_hash: payloadHash, code: normaliseCode(code) },
  })
  // The phone's own copy (idea 12). A failed call threw above; a replayed answer says nothing about
  // this hash (the server answers a repeat before it checks the hash), so it is not recorded.
  if (!answer.repeated) recordApproval(actionId, payloadHash)
  return answer
}

export const deny = async (actionId: string, payloadHash: string): Promise<ApprovalAnswer> =>
  api<ApprovalAnswer>(`/approvals/${path(actionId)}/deny`, {
    method: "POST",
    json: { payload_hash: payloadHash },
  })

export const confirmations = (): Promise<Confirmations> => api<Confirmations>("/confirmations")

export const confirmationCode = async (id: string, digest: string): Promise<CodeAnswer> =>
  api<CodeAnswer>(`/confirmations/${path(id)}/code`, { method: "POST", json: { digest } })

/** A code goes with a `yes` to a `code` item and nothing else (a tap item refuses one with 400). */
export async function answer(
  id: string,
  choice: "yes" | "no",
  digest: string,
  code?: string,
): Promise<ConfirmAnswer> {
  const body =
    choice === "yes" && code !== undefined
      ? { answer: choice, digest, code: normaliseCode(code) }
      : { answer: choice, digest }
  return api<ConfirmAnswer>(`/confirmations/${path(id)}`, { method: "POST", json: body })
}

/** Typed back, case, spaces and hyphens are ignored (the contract); the app sends it plain. */
export function normaliseCode(typed: string): string {
  return typed.replace(/[\s-]/g, "").toUpperCase()
}

/** The code as the card shows it, `XXX-XXX`. */
export function displayCode(code: string): string {
  const plain = normaliseCode(code)
  return plain.length === 6 ? `${plain.slice(0, 3)}-${plain.slice(3)}` : plain
}

// --- paired phones (AD-39, loopback only) -------------------------------------------------------

/** `POST /devices/pairing`: a new one-use code; the server starts its home-network listener. */
export const startPairing = (): Promise<Pairing> => api<Pairing>("/devices/pairing", { method: "POST" })

/** `DELETE /devices/pairing`: the open code stops working now, not when it expires. */
export const cancelPairing = async (): Promise<void> => {
  await api<null>("/devices/pairing", { method: "DELETE" })
}

/** `DELETE /devices/{id}`: the phone's token and key are deleted at once. */
export const revokeDevice = async (id: string): Promise<void> => {
  await api<null>(`/devices/${path(id)}`, { method: "DELETE" })
}

// --- which routes the server has ---------------------------------------------------------------

export type Features = Record<Feature, FeatureState>

export const WAITING: Features = {
  chat: "waiting",
  commands: "waiting",
  confirmations: "waiting",
  approvals: "waiting",
}

/** `/me.features` (gap G1) when the server sends it: it wins over every probe. */
export function featuresFromMe(list: string[] | undefined): Features | null {
  if (list === undefined) return null
  const has = (name: string): FeatureState => (list.includes(name) ? "on" : "waiting")
  return {
    chat: has("chat"),
    commands: has("commands"),
    confirmations: has("confirmations"),
    approvals: has("approvals"),
  }
}

async function probe(route: string): Promise<FeatureState | null> {
  try {
    await api<unknown>(route)
    return "on"
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return "waiting"
    return null // any other failure keeps the last known value; a 401 already went to sign-in
  }
}

/**
 * Probes without writing. `chat` is on when the history route answers, and `confirmations` and
 * `approvals` when the confirmations list does. `commands` has no safe read (a probe would have to
 * send a `/` line), so it stays waiting until `/me.features` says otherwise (gap G6).
 */
export async function probeFeatures(): Promise<Partial<Features>> {
  const [chat, confirm] = await Promise.all([probe("/chat/turns?limit=1"), probe("/confirmations")])
  const found: Partial<Features> = {}
  if (chat !== null) found.chat = chat
  if (confirm !== null) {
    found.confirmations = confirm
    found.approvals = confirm
  }
  return found
}
