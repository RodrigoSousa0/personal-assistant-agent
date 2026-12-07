import { MotionConfig } from "motion/react"
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react"
import { clearToken, endSession, readToken, setUnauthorizedHandler } from "@/api/client"
import { readDevice } from "@/api/device"
import { startSession, type SessionStart } from "@/api/session"
import type { Confirmations, Inbox, Me, Sources, Tasks, Today } from "@/api/types"
import { refreshAll, useResource } from "@/api/useResource"

// /me, /today and /sources cost 80-280 ms of server CPU each; a 20 s idle read is enough.
const SLOW_POLL_MS = 20_000
import { ErrorBoundary } from "@/components/ErrorBoundary"
import { Palette } from "@/components/Palette"
import { Shell } from "@/components/Shell"
import { SignedOut } from "@/components/SignedOut"
import { I18nProvider } from "@/i18n"
import { AppContext, type AppContextValue } from "@/lib/app-context"
import { useRoute, type MoreSub } from "@/lib/route"
import { failingSources, needsYou, nextExpiry } from "@/lib/today"
import { clearPreferences, useAppearance, writePlace } from "@/lib/theme"
import { useNow } from "@/lib/useNow"
import { ChatProvider } from "@/state/chat"
import { FeaturesProvider, useFeatures } from "@/state/features"
import { ToastProvider } from "@/state/toasts"
import { ChatScreen } from "@/screens/Chat"
import { MemoryScreen } from "@/screens/Memory"
import { MoreScreen } from "@/screens/More"
import { TasksScreen } from "@/screens/Tasks"
import { TodayScreen } from "@/screens/Today"

const none: Promise<SessionStart> = Promise.resolve("none")

function Screen() {
  const route = useRoute()
  // One boundary per screen, reset when the place changes: a fault in one keeps the shell and
  // the way to the others.
  return (
    <ErrorBoundary inline key={route.place}>
      {route.place === "chat" ? (
        <ChatScreen />
      ) : route.place === "tasks" ? (
        <TasksScreen selected={route.sub} />
      ) : route.place === "memory" ? (
        <MemoryScreen />
      ) : route.place === "more" ? (
        <MoreScreen sub={route.sub as MoreSub | null} />
      ) : (
        <TodayScreen />
      )}
    </ErrorBoundary>
  )
}

interface WorkspaceProps {
  me: AppContextValue["me"]
  appearance: ReturnType<typeof useAppearance>
  signOut: AppContextValue["signOut"]
}

/** The signed-in app: the shared reads, the chat, the palette and the shell. */
function Workspace({ me, appearance, signOut }: WorkspaceProps) {
  const { features } = useFeatures()
  const route = useRoute()
  const today = useResource<Today>("/today", SLOW_POLL_MS)
  const tasks = useResource<Tasks>("/tasks")
  const inbox = useResource<Inbox>("/inbox")
  const sources = useResource<Sources>("/sources", SLOW_POLL_MS)
  const confirmations = useResource<Confirmations>(features.confirmations === "on" ? "/confirmations" : null)
  const [palette, setPalette] = useState<{ opener: Element | null } | null>(null)

  const openPalette = useCallback(() => setPalette((now) => now ?? { opener: document.activeElement }), [])
  const closePalette = useCallback(() => setPalette(null), [])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault()
        openPalette()
      }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [openPalette])

  // The tab title carries the count, so it is visible without opening the app.
  // One count, from the list the Today screen shows. Until the lists have loaded, the server's.
  // Re-read while an approval is open, so one that expires leaves the count without a refresh.
  const now = useNow(15_000, nextExpiry(inbox.data)).getTime()
  const listed =
    inbox.data !== null && tasks.data !== null
      ? needsYou(inbox.data, tasks.data, confirmations.data, failingSources(sources.data, today.data), now).length
      : null
  const needs = listed ?? me.data?.needs_attention ?? null
  const waiting = needs ?? 0
  useEffect(() => {
    document.title = waiting > 0 ? `(${waiting}) John AI` : "John AI"
  }, [waiting])

  useEffect(() => writePlace(route.place), [route.place])

  const value = useMemo<AppContextValue>(
    () => ({
      me,
      today,
      tasks,
      inbox,
      sources,
      needs,
      confirmations,
      ...appearance,
      signOut,
      openPalette,
      // A paired phone signs its writes (AD-39), so only an unpaired `lan` session is read-only.
      lan: me.data?.origin === "lan" && readDevice() === null,
    }),
    [me, today, tasks, inbox, sources, needs, confirmations, appearance, signOut, openPalette],
  )

  return (
    <AppContext.Provider value={value}>
      <ChatProvider>
        <Shell>
          <Screen />
        </Shell>
        {palette ? <Palette onClose={closePalette} opener={palette.opener} /> : null}
      </ChatProvider>
    </AppContext.Provider>
  )
}

function Providers({ children, me }: { children: ReactNode; me: Me | null }) {
  return (
    <FeaturesProvider me={me}>
      <ToastProvider>{children}</ToastProvider>
    </FeaturesProvider>
  )
}

/**
 * The John AI app: sign-in, then Today, Chat, Tasks, Memory and More on the version-1 API.
 * `bootstrap` is the one-time `#login=` exchange, started before React renders.
 */
export function App({ bootstrap = none }: { bootstrap?: Promise<SessionStart> }) {
  const [ready, setReady] = useState(false)
  const [signedOut, setSignedOut] = useState(false)
  const appearance = useAppearance()
  const me = useResource<Me>(ready && !signedOut ? "/me" : null, SLOW_POLL_MS)

  // A refused login link is not a sign-out when the browser still holds a token: the token may be
  // valid (the link was old, or used elsewhere). Its own 401 sends the owner to the sign-in screen.
  const settle = useCallback((result: SessionStart) => {
    if (result === "rejected" && readToken() === null) setSignedOut(true)
    if (result === "signed-in") {
      setSignedOut(false)
      refreshAll()
    }
  }, [])

  useEffect(() => {
    let live = true
    void bootstrap.then(
      (result) => {
        if (!live) return
        settle(result)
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
  }, [bootstrap, settle])

  // A login link opened in a tab that is already loaded arrives as a hashchange: exchange it once
  // (`startSession` removes the fragment before it posts) and remove it.
  useEffect(() => {
    const onHash = () => {
      if (window.location.hash.startsWith("#login")) void startSession().then(settle)
    }
    window.addEventListener("hashchange", onHash)
    return () => window.removeEventListener("hashchange", onHash)
  }, [settle])

  useEffect(() => {
    setUnauthorizedHandler(() => setSignedOut(true))
    return () => setUnauthorizedHandler(null)
  }, [])

  // A phone that paired from the signed-out screen holds a device token now: open Today.
  const paired = useCallback(() => {
    window.history.replaceState(null, "", "/#/today")
    setSignedOut(false)
    refreshAll()
  }, [])

  const signOut = useCallback(async (clear = false) => {
    try {
      await endSession()
    } catch {
      // John is not reachable: the token is dropped here all the same, so the browser is signed out.
      clearToken()
    }
    if (clear) clearPreferences()
    setSignedOut(true)
  }, [])

  return (
    // "Simpler look" also stills motion: transforms and layout jumps settle at once, as under the OS setting.
    <MotionConfig reducedMotion={appearance.solid ? "always" : "user"}>
      <I18nProvider language={me.data?.language} zone={me.data?.zone}>
        <ErrorBoundary>
          {signedOut ? (
            <SignedOut onPaired={paired} />
          ) : ready ? (
            <Providers me={me.data}>
              <Workspace me={me} appearance={appearance} signOut={signOut} />
            </Providers>
          ) : null}
        </ErrorBoundary>
      </I18nProvider>
    </MotionConfig>
  )
}
