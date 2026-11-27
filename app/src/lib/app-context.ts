import { createContext, useContext } from "react"
import type { Confirmations, Inbox, Me, Tasks, Today } from "@/api/types"
import type { Resource } from "@/api/useResource"
import type { Theme } from "./theme"

export interface AppContextValue {
  me: Resource<Me>
  today: Resource<Today>
  tasks: Resource<Tasks>
  inbox: Resource<Inbox>
  /** Held changes; never read (stays loading) while the confirmations route is waiting. */
  confirmations: Resource<Confirmations>
  theme: Theme
  setTheme: (theme: Theme) => void
  solid: boolean
  setSolid: (solid: boolean) => void
  /** Ends the session, then removes the app's own keys from this browser. */
  signOut: (clear?: boolean) => Promise<void>
  openPalette: () => void
  /** A `lan` session reads and asks, and never acts (AD-38 S1); the app hides what it cannot do. */
  lan: boolean
}

export const AppContext = createContext<AppContextValue | null>(null)

export function useApp(): AppContextValue {
  const value = useContext(AppContext)
  if (!value) throw new Error("useApp needs the App provider")
  return value
}
