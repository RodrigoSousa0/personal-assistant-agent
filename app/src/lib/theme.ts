import { useCallback, useEffect, useState } from "react"

export type Theme = "dusk" | "day"

const THEME_KEY = "john.theme"
const SOLID_KEY = "john.solid"
// The last screen is a per-viewer preference like the theme: a place word, never John's data.
const PLACE_KEY = "john.place"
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

  useEffect(() => {
    document.documentElement.dataset.theme = theme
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

  return { theme, setTheme, solid, setSolid }
}

export function readPlace(): string | null {
  const saved = read(PLACE_KEY)
  return saved !== null && PLACES.includes(saved) ? saved : null
}

export function writePlace(place: string): void {
  if (PLACES.includes(place)) write(PLACE_KEY, place)
}

/** "Sign out and clear this browser": removes the three preference keys. The session token is
 * removed by the sign-out call itself (`api/client.ts`). */
export function clearPreferences(): void {
  for (const key of [THEME_KEY, SOLID_KEY, PLACE_KEY]) {
    try {
      window.localStorage.removeItem(key)
    } catch {
      // nothing to clear
    }
  }
}
