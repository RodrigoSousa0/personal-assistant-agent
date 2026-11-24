import { createContext, useContext } from "react"
import type { Me } from "@/api/types"
import type { Resource } from "@/api/useResource"
import type { Theme } from "./theme"

export interface AppContextValue {
  me: Resource<Me>
  theme: Theme
  setTheme: (theme: Theme) => void
  solid: boolean
  setSolid: (solid: boolean) => void
  signOut: () => Promise<void>
}

export const AppContext = createContext<AppContextValue | null>(null)

export function useApp(): AppContextValue {
  const value = useContext(AppContext)
  if (!value) throw new Error("useApp needs the App provider")
  return value
}
