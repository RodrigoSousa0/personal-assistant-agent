import { useSyncExternalStore } from "react"

// Breakpoints from 03-layout.md. Read through matchMedia (not CSS alone) so the same components
// lay out as a tab bar, a nav bar or a sidebar, and tests can set the viewport.
export type Layout = "phone" | "tablet" | "desktop"

const DESKTOP = "(min-width: 1024px)"
const TABLET = "(min-width: 720px)"

function subscribe(callback: () => void): () => void {
  const lists = [window.matchMedia(DESKTOP), window.matchMedia(TABLET)]
  for (const list of lists) list.addEventListener("change", callback)
  return () => {
    for (const list of lists) list.removeEventListener("change", callback)
  }
}

function snapshot(): Layout {
  if (window.matchMedia(DESKTOP).matches) return "desktop"
  return window.matchMedia(TABLET).matches ? "tablet" : "phone"
}

export function useLayout(): Layout {
  return useSyncExternalStore(subscribe, snapshot)
}
