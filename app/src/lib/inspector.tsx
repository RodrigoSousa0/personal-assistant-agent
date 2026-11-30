import { createContext, useContext, type ReactNode } from "react"
import { createPortal } from "react-dom"

// The right inspector of the workspace (1280px and wider). The shell owns the column; a screen puts
// its selected item there through `InspectorSlot`, so the screen keeps its own state and handlers.

interface InspectorValue {
  /** True when the shell shows an inspector column for this place (known on the first render). */
  enabled: boolean
  /** The element the Details tab renders into; null until the column has mounted. */
  target: HTMLElement | null
}

export const InspectorContext = createContext<InspectorValue>({ enabled: false, target: null })

/** True when the shell shows an inspector column that this screen can fill. */
export function useHasInspector(): boolean {
  return useContext(InspectorContext).enabled
}

/** Renders its children into the inspector's Details tab, or nothing when there is no inspector. */
export function InspectorSlot({ children }: { children: ReactNode }) {
  const { enabled, target } = useContext(InspectorContext)
  return enabled && target ? createPortal(children, target) : null
}
