import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { featuresFromMe, probeFeatures, WAITING, type Features } from "@/api/harness"
import type { Me } from "@/api/types"

/** The feature probes run at sign-in, on Refresh, and at most every 5 minutes while visible. */
export const PROBE_MS = 5 * 60 * 1000

interface FeaturesValue {
  features: Features
  /** Probe again now (the Refresh button). A no-op when `/me.features` decides. */
  refresh: () => void
}

const Context = createContext<FeaturesValue>({ features: WAITING, refresh: () => undefined })

/**
 * Which AD-38 route groups work. `/me.features` (gap G1) wins when the server sends it. Otherwise
 * the app probes with reads: a 404 means "waiting", never an error screen, and any other failure
 * keeps the last known value. Every control that needs a route stays honest until it answers.
 */
export function FeaturesProvider(props: { me: Me | null; children: ReactNode }) {
  // Keyed on the list's content, so a re-read of /me with the same list is not a change.
  const listed = props.me?.features?.join(",")
  const given = useMemo(
    () => featuresFromMe(listed === undefined ? undefined : listed === "" ? [] : listed.split(",")),
    [listed],
  )
  const ready = props.me !== null
  const decided = given !== null
  const [probed, setProbed] = useState<Features>(WAITING)
  const mounted = useRef(true)

  const run = useCallback(async () => {
    const found = await probeFeatures()
    if (mounted.current) setProbed((now) => ({ ...now, ...found }))
  }, [])

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  useEffect(() => {
    if (!ready || decided) return
    void run()
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void run()
    }, PROBE_MS)
    return () => window.clearInterval(timer)
  }, [ready, decided, run])

  const refresh = useCallback(() => {
    if (ready && !decided) void run()
  }, [ready, decided, run])

  const features = given ?? probed
  const value = useMemo(() => ({ features, refresh }), [features, refresh])
  return <Context.Provider value={value}>{props.children}</Context.Provider>
}

export function useFeatures(): FeaturesValue {
  return useContext(Context)
}
