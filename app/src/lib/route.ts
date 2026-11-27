import { useSyncExternalStore } from "react"
import { readPlace } from "./theme"

// Hash routes: the server only has to serve index.html, and `#login=` never collides with them.
export type Place = "today" | "chat" | "tasks" | "memory" | "more"
export type MoreSub = "status" | "sources" | "agents" | "settings" | "browser" | "about"

export interface Route {
  place: Place
  /** A task id under tasks, a `MoreSub` under more. */
  sub: string | null
}

const places: Place[] = ["today", "chat", "tasks", "memory", "more"]
const moreSubs: MoreSub[] = ["status", "sources", "agents", "settings", "browser", "about"]

export function parseRoute(hash: string): Route {
  const [, first, second] = hash.replace(/^#/, "").split("/")
  const place = places.find((p) => p === first) ?? "today"
  if (place === "more") {
    return { place, sub: moreSubs.find((s) => s === second) ?? null }
  }
  if (place === "tasks" && second) {
    try {
      return { place, sub: decodeURIComponent(second) }
    } catch {
      // A malformed address falls back to the list instead of breaking the page.
      return { place, sub: null }
    }
  }
  return { place, sub: null }
}

export function hrefFor(place: Place, sub?: string | null): string {
  return sub ? `#/${place}/${encodeURIComponent(sub)}` : `#/${place}`
}

function subscribe(callback: () => void): () => void {
  window.addEventListener("hashchange", callback)
  return () => window.removeEventListener("hashchange", callback)
}

export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash)
  return parseRoute(hash)
}

/** On a first visit to the bare address, go to the screen the owner was last on (a per-viewer
 * preference; the place word is all that is kept). A route already in the address always wins. */
export function restorePlace(): void {
  if (window.location.hash !== "" && window.location.hash !== "#" && window.location.hash !== "#/") return
  const saved = readPlace()
  if (saved !== null && saved !== "today") window.location.hash = `#/${saved}`
}
