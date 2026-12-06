import { readDevice, WITNESS_KEY } from "@/api/device"
import { fingerprint } from "./proof"

// The phone's own copy of what it approved (SF-d idea 12): the action and the hash that went out
// with a successful approval, kept in this origin's localStorage. The server's trail says what
// happened; this says what this phone agreed to, so a change under an action ID shows up.

const KEY = WITNESS_KEY
export const WITNESS_CAP = 200

interface Entry {
  action_id: string
  payload_hash: string
  at: string
}

function read(): Entry[] {
  try {
    const held: unknown = JSON.parse(window.localStorage.getItem(KEY) ?? "[]")
    return Array.isArray(held)
      ? held.filter((e): e is Entry => typeof e?.action_id === "string" && typeof e?.payload_hash === "string" && typeof e?.at === "string")
      : []
  } catch {
    return [] // corrupt or unavailable storage is an empty copy, never an error
  }
}

/** Appends one approval, newest 200 kept. Does nothing on a browser that is not a paired phone. */
export function recordApproval(actionId: string, payloadHash: string): void {
  if (readDevice() === null) return
  try {
    const next = [...read(), { action_id: actionId, payload_hash: payloadHash, at: new Date().toISOString() }]
    window.localStorage.setItem(KEY, JSON.stringify(next.slice(-WITNESS_CAP)))
  } catch {
    // storage full or off: the proof is optional, the approval already happened
  }
}

export type Witness = { state: "match" | "differs"; approved: string }

/** Whether this phone approved this action, and whether the hash on the server is the one it approved. */
export function witnessOf(actionId: string, payloadHash: string | undefined): Witness | null {
  if (readDevice() === null || payloadHash === undefined) return null
  const mine = read().findLast((e) => e.action_id === actionId)
  if (!mine) return null
  return { state: mine.payload_hash === payloadHash ? "match" : "differs", approved: fingerprint(mine.payload_hash) }
}
