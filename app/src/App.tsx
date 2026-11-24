import { MotionConfig } from "motion/react"
import { useCallback, useEffect, useMemo, useState } from "react"
import { api, setUnauthorizedHandler } from "@/api/client"
import type { SessionStart } from "@/api/session"
import type { Me } from "@/api/types"
import { useResource } from "@/api/useResource"
import { ErrorBoundary } from "@/components/ErrorBoundary"
import { Shell } from "@/components/Shell"
import { SignedOut } from "@/components/SignedOut"
import { I18nProvider } from "@/i18n"
import { AppContext, type AppContextValue } from "@/lib/app-context"
import { useRoute } from "@/lib/route"
import { useAppearance } from "@/lib/theme"
import { ChatScreen } from "@/screens/Chat"
import { MemoryScreen } from "@/screens/Memory"
import { MoreScreen } from "@/screens/More"
import { TasksScreen } from "@/screens/Tasks"
import { TodayScreen } from "@/screens/Today"

const none: Promise<SessionStart> = Promise.resolve("none")

function Screen() {
  const route = useRoute()
  switch (route.place) {
    case "chat":
      return <ChatScreen />
    case "tasks":
      return <TasksScreen selected={route.sub} />
    case "memory":
      return <MemoryScreen />
    case "more":
      return <MoreScreen sub={(route.sub as "sources" | "agents" | "settings" | "about" | null) ?? null} />
    default:
      return <TodayScreen />
  }
}

/**
 * The John AI app: sign-in, then Today, Chat, Tasks, Memory and More on the version-1 API.
 * `bootstrap` is the one-time `#login=` exchange, started before React renders.
 */
export function App({ bootstrap = none }: { bootstrap?: Promise<SessionStart> }) {
  const [ready, setReady] = useState(false)
  const [signedOut, setSignedOut] = useState(false)
  const appearance = useAppearance()
  const me = useResource<Me>(ready && !signedOut ? "/me" : null)

  useEffect(() => {
    let live = true
    void bootstrap.then(
      (result) => {
        if (!live) return
        if (result === "rejected") setSignedOut(true)
        setReady(true)
      },
      () => {
        // The exchange itself failed: show the sign-in screen rather than a blank page.
        if (!live) return
        setSignedOut(true)
        setReady(true)
      },
    )
    return () => {
      live = false
    }
  }, [bootstrap])

  useEffect(() => {
    setUnauthorizedHandler(() => setSignedOut(true))
    return () => setUnauthorizedHandler(null)
  }, [])

  const signOut = useCallback(async () => {
    await api<null>("/session", { method: "DELETE" })
    setSignedOut(true)
  }, [])

  const value = useMemo<AppContextValue>(
    () => ({ me, ...appearance, signOut }),
    [me, appearance, signOut],
  )

  return (
    <MotionConfig reducedMotion="user">
      <I18nProvider language={me.data?.language} zone={me.data?.zone}>
        <ErrorBoundary>
          {signedOut ? (
            <SignedOut />
          ) : ready ? (
            <AppContext.Provider value={value}>
              <Shell>
                <Screen />
              </Shell>
            </AppContext.Provider>
          ) : null}
        </ErrorBoundary>
      </I18nProvider>
    </MotionConfig>
  )
}
