import { useSyncExternalStore } from "react"
import type { ApiError } from "@/api/client"
import { readDevice } from "@/api/device"

// Whether the last read reached the computer (SF-d idea 13). A paired phone leaves the home Wi-Fi
// all the time; there an unreachable read means "away", not "John stopped", so one calm banner
// replaces the per-panel refresh errors.

let down = false
/** ISO time of the last read that worked, or null before the first one. */
let lastGood: string | null = null
const listeners = new Set<() => void>()

function setDown(next: boolean): void {
  if (down === next) return
  down = next
  for (const listener of [...listeners]) listener()
}

/** Called by every read: `true` when it answered, `false` when it could not reach the server.
 * Only a change of "away" wakes the screen, so a good poll costs nothing. */
export function reportRead(reached: boolean): void {
  if (reached) lastGood = new Date().toISOString()
  setDown(!reached)
}

/** A read that got an answer, even an error: the server is reachable. The last good time stays. */
export function reportAnswered(): void {
  setDown(false)
}

export function resetReach(): void {
  lastGood = null
  setDown(false)
}

const subscribe = (listener: () => void) => {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** The time of the last good read while a paired phone cannot reach its computer, else null. */
export function useAwayFrom(): string | null {
  const since = useSyncExternalStore(subscribe, () => (down ? lastGood : null))
  return since !== null && readDevice() !== null ? since : null
}

/** "Check that John is running on this computer" is wrong on a paired phone that cannot reach the
 * computer: there it is the Wi-Fi to check. */
export function unreachableKey(error: ApiError | null): "pairUnreachable" | "errorBody" {
  return readDevice() !== null && (error === null || error.status === 0) ? "pairUnreachable" : "errorBody"
}
