import { Brain, Ellipsis, House, ListChecks, MessageCircle, type LucideIcon } from "lucide-react"
import { motion, useReducedMotion } from "motion/react"
import type { ReactNode } from "react"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { useLayout } from "@/lib/layout"
import { materialise } from "@/lib/motion"
import { hrefFor, useRoute, type Place } from "@/lib/route"
import { Header } from "./Header"

const places: { place: Place; label: Key; icon: LucideIcon }[] = [
  { place: "today", label: "today", icon: House },
  { place: "chat", label: "chat", icon: MessageCircle },
  { place: "tasks", label: "tasks", icon: ListChecks },
  { place: "memory", label: "memory", icon: Brain },
  { place: "more", label: "more", icon: Ellipsis },
]

/**
 * Today, Chat, Tasks, Memory and More as a floating tab bar under 720px, a nav bar from 720px and a
 * sidebar from 1024px. One blurred bar at rest on a phone; everything inside cards is fill only.
 */
export function Shell({ children }: { children: ReactNode }) {
  const layout = useLayout()
  const route = useRoute()
  const reduced = useReducedMotion()
  const { t } = useI18n()
  const { needs } = useApp()
  const attention = needs ?? 0
  // A pushed screen (a More page, a task on a phone) has its own heading and a way back.
  const hideTitle = route.sub !== null && (route.place === "more" || (route.place === "tasks" && layout !== "desktop"))
  // Chat fills the screen so its composer is always in view; the other places scroll as pages.
  const chat = route.place === "chat"

  const content = (
    <motion.main
      key={route.place}
      id="main"
      tabIndex={-1}
      className={`hy-stack min-w-0 gap-4 outline-none${chat ? " john-chat-main" : ""}`}
      {...materialise}
    >
      <Header place={route.place} hideTitle={hideTitle} />
      {children}
    </motion.main>
  )

  return (
    <div
      data-testid="shell"
      data-layout={layout}
      data-motion="user"
      data-reduced-motion={String(Boolean(reduced))}
      className="hy-backdrop john-field min-h-dvh w-full max-w-full overflow-x-hidden text-ink"
    >
      <a
        href="#main"
        className="hy-btn sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50"
      >
        {t("skipToContent")}
      </a>
      {layout === "desktop" ? (
        <div className="mx-auto grid w-full max-w-[1400px] grid-cols-[248px_minmax(0,1fr)] gap-6 p-6">
          <aside className="hy-glass hy-sidebar sticky top-6 h-[calc(100dvh-3rem)]">
            <div className="hy-sidebar__brand">
              <span className="hy-sidebar__mark" aria-hidden="true">
                J
              </span>
              <p className="hy-label" translate="no">
                {t("appName")}
              </p>
            </div>
            <nav className="hy-sidebar__group" aria-label={t("main")}>
              {places.map(({ place, label, icon: Icon }) => (
                <a
                  key={place}
                  href={hrefFor(place)}
                  className="hy-sidebar__item"
                  aria-current={route.place === place ? "page" : undefined}
                >
                  <Icon aria-hidden="true" />
                  {t(label)}
                  {place === "today" && attention > 0 ? (
                    <span className="hy-sidebar__count">{attention}</span>
                  ) : null}
                </a>
              ))}
            </nav>
          </aside>
          <div className="min-w-0 pt-2">{content}</div>
        </div>
      ) : (
        <div className={`mx-auto w-full max-w-[1280px] px-4 pt-4 md:px-6 ${chat ? (layout === "phone" ? "pb-24" : "pb-6") : "pb-32"}`}>
          {layout === "tablet" ? (
            <nav className="hy-glass hy-nav mb-6 w-fit max-w-full" aria-label={t("main")}>
              {places.map(({ place, label, icon: Icon }) => (
                <a
                  key={place}
                  href={hrefFor(place)}
                  className="hy-nav__item"
                  aria-current={route.place === place ? "page" : undefined}
                >
                  <Icon aria-hidden="true" />
                  {t(label)}
                </a>
              ))}
            </nav>
          ) : null}
          {content}
        </div>
      )}
      {layout === "phone" ? (
        <nav
          className="hy-glass hy-tabbar fixed right-3 bottom-[max(12px,env(safe-area-inset-bottom))] left-3 z-30"
          aria-label={t("main")}
        >
          {places.map(({ place, label, icon: Icon }) => (
            <a
              key={place}
              href={hrefFor(place)}
              className="hy-tabbar__item min-h-12"
              aria-current={route.place === place ? "page" : undefined}
            >
              <Icon aria-hidden="true" />
              {t(label)}
            </a>
          ))}
        </nav>
      ) : null}
    </div>
  )
}
