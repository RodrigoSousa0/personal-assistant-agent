import { useCallback, useEffect, useState } from "react"

export type Theme = "dusk" | "day"

const THEME_KEY = "john.theme"
const SOLID_KEY = "john.solid"
// The last screen is a per-viewer preference like the theme: a place word, never John's data.
const PLACE_KEY = "john.place"
// Whether the desktop sidebar is collapsed to its icon rail: a layout preference, "1" or "0".
const RAIL_KEY = "john.rail"
const PLACES = ["today", "chat", "tasks", "memory", "more"]

function read(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function write(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // Private windows and blocked storage: the choice lasts for this visit only.
  }
}

function initialTheme(): Theme {
  const saved = read(THEME_KEY)
  if (saved === "dusk" || saved === "day") return saved
  // First visit: follow the system, dusk when it does not say.
  return window.matchMedia("(prefers-color-scheme: light)").matches ? "day" : "dusk"
}

/** Theme and "Solid surfaces", written to `<html>` so Hyaline's tokens follow. */
export function useAppearance() {
  const [theme, setThemeState] = useState<Theme>(initialTheme)
  const [solid, setSolidState] = useState(() => read(SOLID_KEY) === "1")
  const [rail, setRailState] = useState(() => read(RAIL_KEY) === "1")

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    // The browser's own chrome (the phone's status bar, the tab strip) takes the field's colour, read
    // from the token so it never drifts from the stylesheet.
    const field = getComputedStyle(document.documentElement).getPropertyValue("--field-base").trim()
    if (field !== "") document.querySelector('meta[name="theme-color"]')?.setAttribute("content", field)
  }, [theme])

  useEffect(() => {
    if (solid) document.documentElement.dataset.glassTier = "solid"
    else delete document.documentElement.dataset.glassTier
  }, [solid])

  const setTheme = useCallback((next: Theme) => {
    write(THEME_KEY, next)
    setThemeState(next)
  }, [])
  const setSolid = useCallback((next: boolean) => {
    write(SOLID_KEY, next ? "1" : "0")
    setSolidState(next)
  }, [])

  const setRail = useCallback((next: boolean) => {
    write(RAIL_KEY, next ? "1" : "0")
    setRailState(next)
  }, [])

  return { theme, setTheme, solid, setSolid, rail, setRail }
}

export function readPlace(): string | null {
  const saved = read(PLACE_KEY)
  return saved !== null && PLACES.includes(saved) ? saved : null
}

export function writePlace(place: string): void {
  if (PLACES.includes(place)) write(PLACE_KEY, place)
}

/** "Sign out and clear this browser": removes the four preference keys. The session token is
 * removed by the sign-out call itself (`api/client.ts`). */
export function clearPreferences(): void {
  for (const key of [THEME_KEY, SOLID_KEY, PLACE_KEY, RAIL_KEY]) {
    try {
      window.localStorage.removeItem(key)
    } catch {
      // nothing to clear
    }
  }
}
