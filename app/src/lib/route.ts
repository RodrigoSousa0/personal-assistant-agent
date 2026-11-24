import { useSyncExternalStore } from "react"

// Hash routes: the server only has to serve index.html, and `#login=` never collides with them.
export type Place = "today" | "chat" | "tasks" | "memory" | "more"
export type MoreSub = "sources" | "agents" | "settings" | "about"

export interface Route {
  place: Place
  /** A task id under tasks, a `MoreSub` under more. */
  sub: string | null
}

const places: Place[] = ["today", "chat", "tasks", "memory", "more"]
const moreSubs: MoreSub[] = ["sources", "agents", "settings", "about"]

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
