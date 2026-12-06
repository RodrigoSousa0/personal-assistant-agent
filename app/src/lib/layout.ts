import { useSyncExternalStore } from "react"

// Breakpoints from 03-layout.md. Read through matchMedia (not CSS alone) so the same components
// lay out as a tab bar, a nav bar or a sidebar, and tests can set the viewport.
export type Layout = "phone" | "tablet" | "desktop"

const DESKTOP = "(min-width: 1024px)"
const TABLET = "(min-width: 720px)"
// A phone on its side is wide but short: its header and composer need the phone layout, or the
// chat has no room left for the thread.
const SHORT_TOUCH = "(max-height: 500px) and (hover: none)"

function subscribe(callback: () => void): () => void {
  const lists = [window.matchMedia(DESKTOP), window.matchMedia(TABLET), window.matchMedia(SHORT_TOUCH)]
  for (const list of lists) list.addEventListener("change", callback)
  return () => {
    for (const list of lists) list.removeEventListener("change", callback)
  }
}

function snapshot(): Layout {
  if (window.matchMedia(SHORT_TOUCH).matches) return "phone"
  if (window.matchMedia(DESKTOP).matches) return "desktop"
  return window.matchMedia(TABLET).matches ? "tablet" : "phone"
}

export function useLayout(): Layout {
  return useSyncExternalStore(subscribe, snapshot)
}

const WIDE = "(min-width: 1280px)"

function subscribeWide(callback: () => void): () => void {
  const list = window.matchMedia(WIDE)
  list.addEventListener("change", callback)
  return () => list.removeEventListener("change", callback)
}

/** 1280px and wider: the workspace has room for the right inspector beside the place. */
export function useWide(): boolean {
  return useSyncExternalStore(subscribeWide, () => window.matchMedia(WIDE).matches)
}
