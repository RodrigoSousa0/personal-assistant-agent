import { vi } from "vitest"

// jsdom has no layout and no matchMedia. The app reads its breakpoints and the system's colour
// scheme and motion preference through matchMedia, so tests drive those three inputs here.
interface Environment {
  width: number
  reduceMotion: boolean
  lightScheme: boolean
}

const env: Environment = { width: 1280, reduceMotion: false, lightScheme: false }
const listeners = new Set<() => void>()

function matches(query: string): boolean {
  const min = /\(min-width:\s*(\d+)px\)/.exec(query)
  if (min) return env.width >= Number(min[1])
  if (query.includes("prefers-reduced-motion")) return env.reduceMotion
  if (query.includes("prefers-color-scheme: light")) return env.lightScheme
  return false
}

export function installMatchMedia(): void {
  window.matchMedia = ((query: string) => {
    const mine = new Map<EventListenerOrEventListenerObject, () => void>()
    return {
      get matches() {
        return matches(query)
      },
      media: query,
      onchange: null,
      addEventListener: (_type: string, fn: EventListenerOrEventListenerObject) => {
        const wrapped = () => (typeof fn === "function" ? fn(new Event("change")) : fn.handleEvent(new Event("change")))
        mine.set(fn, wrapped)
        listeners.add(wrapped)
      },
      removeEventListener: (_type: string, fn: EventListenerOrEventListenerObject) => {
        const wrapped = mine.get(fn)
        if (wrapped) listeners.delete(wrapped)
        mine.delete(fn)
      },
      addListener: () => undefined,
      removeListener: () => undefined,
      dispatchEvent: () => false,
    } as unknown as MediaQueryList
  }) as typeof window.matchMedia
}

export function setViewport(width: number): void {
  env.width = width
  for (const fn of [...listeners]) fn()
}

export function setReducedMotion(reduce: boolean): void {
  env.reduceMotion = reduce
}

export function setLightScheme(light: boolean): void {
  env.lightScheme = light
}

export function resetEnvironment(): void {
  env.width = 1280
  env.reduceMotion = false
  env.lightScheme = false
  listeners.clear()
  vi.restoreAllMocks()
}
