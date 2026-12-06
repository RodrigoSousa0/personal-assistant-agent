import { useSyncExternalStore } from "react"
import { readPlace } from "./theme"

// Hash routes: the server only has to serve index.html, and `#login=` never collides with them.
export type Place = "today" | "chat" | "tasks" | "memory" | "more"
export type MoreSub = "status" | "sources" | "tools" | "agents" | "devices" | "settings" | "browser" | "about" | "setup"

export interface Route {
  place: Place
  /** A task id under tasks, a `MoreSub` under more. */
  sub: string | null
  /** The screen under More → Setup (APP-7), e.g. `whatsapp` in `#/more/setup/whatsapp`. */
  part?: string | null
}

const places: Place[] = ["today", "chat", "tasks", "memory", "more"]
const moreSubs: MoreSub[] = ["status", "sources", "tools", "agents", "devices", "settings", "browser", "about", "setup"]

export function parseRoute(hash: string): Route {
  const [, first, second, third] = hash.replace(/^#/, "").split("/")
  const place = places.find((p) => p === first) ?? "today"
  if (place === "more") {
    const sub = moreSubs.find((s) => s === second) ?? null
    return sub === "setup" && third ? { place, sub, part: third } : { place, sub }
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

// When the address cannot be written (the demo bundle inside a sandboxed frame), routes live here
// instead, and the same subscribers hear about them. In the served app this stays null.
let memoryHash: string | null = null
const memoryListeners = new Set<() => void>()

function subscribe(callback: () => void): () => void {
  window.addEventListener("hashchange", callback)
  memoryListeners.add(callback)
  return () => {
    window.removeEventListener("hashchange", callback)
    memoryListeners.delete(callback)
  }
}

function currentHash(): string {
  return memoryHash ?? window.location.hash
}

/** Go to a hash route. Falls back to in-memory routing when `location.hash` cannot be written. */
export function navigate(hash: string): void {
  try {
    window.location.hash = hash
    if (window.location.hash === hash || window.location.hash === `#${hash.replace(/^#/, "")}`) {
      memoryHash = null
      return
    }
  } catch {
    // A frame that refuses the write: keep the route in memory.
  }
  memoryHash = hash.startsWith("#") ? hash : `#${hash}`
  for (const listener of [...memoryListeners]) listener()
}

/** Demo bundle only: every in-app hash link goes through `navigate`, so routes keep working in a
 * frame whose address cannot be written. */
export function installDemoRouting(): void {
  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey) return
    const link = (event.target as Element | null)?.closest?.("a[href^='#/'], a[href='#main']")
    const href = link?.getAttribute("href")
    if (!href || href === "#main") return
    event.preventDefault()
    navigate(href)
  })
}

export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, currentHash)
  return parseRoute(hash)
}

/** On a first visit to the bare address, go to the screen the owner was last on (a per-viewer
 * preference; the place word is all that is kept). A route already in the address always wins. */
export function restorePlace(): void {
  if (window.location.hash !== "" && window.location.hash !== "#" && window.location.hash !== "#/") return
  const saved = readPlace()
  if (saved !== null && saved !== "today") navigate(`#/${saved}`)
}
