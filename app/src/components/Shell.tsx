import { Brain, Ellipsis, House, ListChecks, MessageCircle, PanelLeftClose, PanelLeftOpen, Plus, type LucideIcon } from "lucide-react"
import { motion, MotionConfigContext, useReducedMotionConfig } from "motion/react"
import { useContext, useLayoutEffect, useRef, useState, type ReactNode } from "react"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { InspectorContext } from "@/lib/inspector"
import { useLayout, useWide } from "@/lib/layout"
import { materialise, spring } from "@/lib/motion"
import { hrefFor, navigate, useRoute, type Place } from "@/lib/route"
import { useChat } from "@/state/chat"
import { AwayBanner } from "./AwayBanner"
import { Header } from "./Header"
import { Tip } from "./ui"

// The sliding active-place indicator is adapted from ObsidianUI's dashboard-shell block (MIT).
/** The active place's highlight. One per nav (`id`), so a change of place slides it across instead
 * of blinking; under reduced motion or "Simpler look" it moves at once. */
function Pill({ id, className }: { id: string; className: string }) {
  return <motion.span layoutId={id} className={className} transition={spring.settle} aria-hidden="true" />
}

const places: { place: Place; label: Key; icon: LucideIcon }[] = [
  { place: "today", label: "today", icon: House },
  { place: "chat", label: "chat", icon: MessageCircle },
  { place: "tasks", label: "tasks", icon: ListChecks },
  { place: "memory", label: "memory", icon: Brain },
  { place: "more", label: "more", icon: Ellipsis },
]

function Sidebar({ rail }: { rail: boolean }) {
  const { t } = useI18n()
  const route = useRoute()
  const { me, needs, setRail } = useApp()
  const chat = useChat()
  const attention = needs ?? 0
  const running = me.data?.run_state === "running"
  const where = me.data?.provider === "anthropic" ? t("barClaude") : t("barLocal")
  const newAsk = () => {
    chat.requestFocus()
    navigate(hrefFor("chat"))
  }
  const toggle = (
    <Tip label={rail ? t("expandSidebar") : t("collapseSidebar")} side="right">
      <button
        type="button"
        className="hy-sidebar__item w-full bg-transparent"
        aria-label={rail ? t("expandSidebar") : t("collapseSidebar")}
        aria-expanded={!rail}
        onClick={() => setRail(!rail)}
      >
        {rail ? <PanelLeftOpen aria-hidden="true" /> : <PanelLeftClose aria-hidden="true" />}
        {rail ? null : <span>{t("collapseSidebar")}</span>}
      </button>
    </Tip>
  )

  return (
    <aside className="hy-sidebar jc-side" aria-label={t("appName")}>
      <div className={rail ? "grid place-items-center pt-1" : "jc-identity"}>
        <span className="john-mark" aria-hidden="true">
          J
        </span>
        {rail ? null : (
          <div className="min-w-0">
            <p className="text-sm font-semibold leading-tight" translate="no">
              {t("appName")}
            </p>
            <p className="jc-identity__line" data-testid="identity-line">
              <span className="jc-dot" data-tone={running ? undefined : "warning"} aria-hidden="true" />
              {running ? t("barRunning") : t("barStopped")} · {where}
            </p>
          </div>
        )}
      </div>

      {rail ? (
        <Tip label={t("newAskHint")} side="right">
          <button type="button" className="hy-btn hy-btn--icon size-10" aria-label={t("newAskHint")} onClick={newAsk}>
            <Plus aria-hidden="true" />
          </button>
        </Tip>
      ) : (
        <button type="button" className="hy-btn w-full justify-start" onClick={newAsk}>
          <Plus aria-hidden="true" />
          {t("newAskHint")}
        </button>
      )}

      <nav className="hy-sidebar__group" aria-label={t("main")}>
        {places.map(({ place, label, icon: Icon }) => {
          const link = (
            <a
              key={place}
              href={hrefFor(place)}
              className="hy-sidebar__item"
              aria-current={route.place === place ? "page" : undefined}
            >
              {route.place === place ? <Pill id="jc-pill-side" className="jc-nav-pill" /> : null}
              <Icon aria-hidden="true" />
              {rail ? <span className="sr-only">{t(label)}</span> : t(label)}
              {place === "today" && attention > 0 ? <span className="hy-sidebar__count">{attention}</span> : null}
            </a>
          )
          return rail ? (
            <Tip key={place} label={t(label)} side="right">
              {link}
            </Tip>
          ) : (
            link
          )
        })}
      </nav>

      <div className="jc-side-foot w-full">{toggle}</div>
    </aside>
  )
}

// On a phone the chat is the centre action, between two places on each side.
const phoneOrder: Place[] = ["today", "tasks", "chat", "memory", "more"]
const phonePlaces = [...places].sort((a, b) => phoneOrder.indexOf(a.place) - phoneOrder.indexOf(b.place))

// The places with a selection to show beside the list. The agents' activity lives under Advanced.
// Today has none: its day follows its decisions in one column (DESKUX).
const detailed = new Set<Place>(["memory"])

/** The right pane (1280px and wider): the place's selected item, nothing else. */
function Inspector({ onTarget }: { onTarget: (node: HTMLElement | null) => void }) {
  const { t } = useI18n()
  return (
    <div className="jc-inspector" data-testid="inspector">
      <div className="jc-inspector__body" role="region" aria-label={t("inspectorDetails")} ref={onTarget} />
    </div>
  )
}

/**
 * The agent console. From 1024px: a sidebar (248px, or a 56px rail), the place in the centre, the
 * inspector from 1280px. Between 720 and 1023px a nav bar over a scrolling page;
 * under 720px the floating tab bar. One shell; the screens never know which one they are in, except
 * through the inspector slot.
 */
export function Shell({ children }: { children: ReactNode }) {
  const layout = useLayout()
  const wide = useWide()
  const route = useRoute()
  const reduced = useReducedMotionConfig()
  const { reducedMotion } = useContext(MotionConfigContext)
  const { t } = useI18n()
  const { rail, needs } = useApp()
  const chatState = useChat()
  const attention = needs ?? 0
  const [target, setTarget] = useState<HTMLElement | null>(null)
  // A pushed screen (a More page, a task) has its own heading and a way back.
  const hideTitle = route.sub !== null && (route.place === "more" || route.place === "tasks")
  const chat = route.place === "chat"
  const desktop = layout === "desktop"
  const inspector = desktop && wide && detailed.has(route.place)

  // The desktop centre column is its own scroll box, so it would keep one place's offset on the
  // next. A new place starts at the top; a list comes back where the owner left it.
  const center = useRef<HTMLDivElement>(null)
  const offsets = useRef(new Map<string, number>())
  const where = `${route.place}/${route.sub ?? ""}`
  const shown = useRef(where)
  useLayoutEffect(() => {
    shown.current = where
    if (center.current) center.current.scrollTop = route.sub === null ? (offsets.current.get(where) ?? 0) : 0
  }, [where, route.sub, desktop])

  const content = (
    <motion.main
      key={route.place}
      id="main"
      tabIndex={-1}
      className={`hy-stack min-w-0 gap-4 outline-none ${desktop ? "jc-main" : ""}${chat ? " john-chat-main" : ""}`}
      data-fill={desktop && chat ? "true" : undefined}
      {...materialise}
    >
      <Header place={route.place} hideTitle={hideTitle} />
      <AwayBanner />
      {children}
    </motion.main>
  )

  // overflow-x clip, not hidden: hidden makes the shell a scroll box and the phone's app bar
  // would stop sticking to the window.
  return (
    <div
      data-testid="shell"
      data-layout={layout}
      data-motion={reducedMotion}
      data-reduced-motion={String(Boolean(reduced))}
      className="jc-shell min-h-dvh w-full max-w-full overflow-x-clip text-ink"
    >
      <a
        href="#main"
        className="hy-btn sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50"
        onClick={(event) => {
          // The app routes on the hash: following "#main" would leave the place for Today.
          event.preventDefault()
          document.getElementById("main")?.focus()
        }}
      >
        {t("skipToContent")}
      </a>
      <InspectorContext.Provider value={{ enabled: inspector, target: inspector ? target : null }}>
        {desktop ? (
          <div className="jc-desk" data-wide={inspector ? "true" : undefined} data-rail={rail ? "true" : undefined}>
            <Sidebar rail={rail} />
            <div className="jc-center" ref={center} onScroll={(event) => offsets.current.set(shown.current, event.currentTarget.scrollTop)}>
              {content}
            </div>
            {inspector ? <Inspector onTarget={setTarget} /> : null}
          </div>
        ) : (
          <div className={`jc-page pr-[max(1rem,env(safe-area-inset-right))] pl-[max(1rem,env(safe-area-inset-left))] md:pr-[max(1.5rem,env(safe-area-inset-right))] md:pl-[max(1.5rem,env(safe-area-inset-left))] md:pt-[max(1rem,env(safe-area-inset-top))] ${layout === "phone" ? "" : "pt-[max(0.75rem,env(safe-area-inset-top))] "}${layout === "phone" ? (chat ? "jc-clear-tabbar jc-clear-tabbar--chat" : "jc-clear-tabbar") : chat ? "pb-6" : "pb-32"}`}>
            {layout === "tablet" ? (
              <nav className="hy-glass hy-nav mb-5 w-fit max-w-full" aria-label={t("main")}>
                {places.map(({ place, label, icon: Icon }) => (
                  <a key={place} href={hrefFor(place)} className="hy-nav__item" aria-current={route.place === place ? "page" : undefined}>
                    {route.place === place ? <Pill id="jc-pill-nav" className="jc-nav-pill" /> : null}
                    <Icon aria-hidden="true" />
                    {t(label)}
                  </a>
                ))}
              </nav>
            ) : null}
            {content}
          </div>
        )}
      </InspectorContext.Provider>
      {layout === "phone" ? (
        // Hyaline MobileShell: four places and the app's one verb, telling John something, as the
        // centre action, so the chat is never more than one tap away.
        <nav className="hy-tabbar jc-tabbar fixed right-[max(12px,env(safe-area-inset-right))] bottom-[max(12px,env(safe-area-inset-bottom))] left-[max(12px,env(safe-area-inset-left))] z-30" aria-label={t("main")}>
          {phonePlaces.map(({ place, label, icon: Icon }) => {
            const current = route.place === place ? "page" : undefined
            if (place === "chat") {
              return (
                // Like the old Ask John button: the chat opens with its box focused, ready to type.
                <a key={place} href={hrefFor(place)} className="jc-tab-action min-h-12" aria-current={current} onClick={() => chatState.requestFocus()}>
                  <Icon aria-hidden="true" />
                  <span className="sr-only">{t(label)}</span>
                </a>
              )
            }
            return (
              <a key={place} href={hrefFor(place)} className="hy-tabbar__item min-h-12" aria-current={current}>
                <span className="jc-tab-icon">
                  {current ? <Pill id="jc-pill-tab" className="jc-tab-pill" /> : null}
                  <Icon aria-hidden="true" />
                </span>
                {t(label)}
                {place === "today" && attention > 0 ? <span className="jc-tab-count" data-testid="tab-count"><span className="sr-only">, </span>{attention}</span> : null}
              </a>
            )
          })}
        </nav>
      ) : null}
    </div>
  )
}
