import { Moon, Search, Sun } from "lucide-react"
import { useEffect, useState } from "react"
import { TodayReadAloud } from "@/components/ReadAloud"
import StatusMark from "@/components/StatusMark"
import { Tip } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { greetingKey, localHour } from "@/lib/dayTime"
import { formatDay } from "@/lib/format"
import { whereRan } from "@/lib/proof"
import { useLayout } from "@/lib/layout"
import { useRoute, type Place } from "@/lib/route"
import { useNow } from "@/lib/useNow"

const titles: Record<Place, Key> = {
  today: "today",
  chat: "chatTitle",
  tasks: "tasksTitle",
  memory: "memoryTitle",
  more: "moreTitle",
}

const subtitles: Record<Exclude<Place, "today">, Key> = {
  chat: "subChat",
  tasks: "subTasks",
  memory: "subMemory",
  more: "subMore",
}

/** "⌘K" on a Mac, "Ctrl K" elsewhere (`navigator.platform` is all that is needed to tell). */
export function searchHint(): string {
  return typeof navigator !== "undefined" && navigator.platform.startsWith("Mac") ? "⌘K" : "Ctrl K"
}

/**
 * The compact header of a place (APP-7): an eyebrow and the tools on one line, then a 26px
 * title, then the date and John's state. `hideTitle` is for a pushed screen that brings its
 * own heading and a way back.
 */
const owned = new Set<Place>(["today", "tasks", "memory", "more"])

export function Header(props: { place: Place; hideTitle: boolean }) {
  const { t, language, zone } = useI18n()
  const { me, today, needs, theme, setTheme, openPalette } = useApp()
  const layout = useLayout()
  const now = useNow(60_000)
  const date = today.data?.date ?? now.toISOString()
  const phone = layout === "phone"
  const route = useRoute()
  const chat = props.place === "chat"
  // A phone's app bar takes the page title once the large one has scrolled under it (iOS large
  // title). Read from the page, so a pushed screen's own heading works the same way.
  const [scrolled, setScrolled] = useState<string | null>(null)
  useEffect(() => {
    if (!phone) return setScrolled(null)
    const check = () => {
      const h1 = document.querySelector("#main h1")
      setScrolled(h1 !== null && h1.getBoundingClientRect().bottom < 56 ? h1.textContent : null)
    }
    check()
    window.addEventListener("scroll", check, { passive: true })
    return () => window.removeEventListener("scroll", check)
  }, [phone, route.place, route.sub, route.part])
  // 48px on a phone, 44px on a tablet's touch screen, 36px with a pointer (the console's density).
  const square = phone ? "size-12" : layout === "tablet" ? "size-11" : "size-9"

  const eyebrow =
    props.place === "today" ? t(greetingKey(localHour(now, zone))) : t(subtitles[props.place])
  const title =
    props.place !== "today"
      ? t(titles[props.place])
      : needs === null
        ? t("today")
        : needs === 0
          ? t("caughtUp")
          : needs === 1
            ? t("todaySummaryOne")
            : t("todaySummaryMany", { n: needs })

  const search = (
    <button
      type="button"
      className={`hy-btn ${phone ? "hy-btn--ghost hy-btn--icon size-12" : layout === "tablet" ? "jc-search-btn min-h-11" : "jc-search-btn"}`}
      aria-label={t("search")}
      onClick={openPalette}
    >
      <Search aria-hidden="true" />
      {phone ? null : (
        <>
          <span>{t("search")}</span>
          <kbd className="hy-kbd">{searchHint()}</kbd>
        </>
      )}
    </button>
  )

  const tools = (
    <div className="hy-row shrink-0 flex-nowrap gap-1" role="toolbar" aria-label={t("tools")}>
      {props.place === "today" ? <TodayReadAloud square={square} /> : null}
      {phone ? <Tip label={t("search")}>{search}</Tip> : search}
      {/* MobileShell allows two actions in a phone's bar; the theme lives in More > Settings. */}
      {phone ? null : (
      <Tip label={t("switchTheme")} align="end">
        <button
          type="button"
          className={`hy-btn hy-btn--ghost hy-btn--icon ${square}`}
          aria-label={t("switchTheme")}
          onClick={() => setTheme(theme === "dusk" ? "day" : "dusk")}
        >
          {theme === "dusk" ? <Moon aria-hidden="true" /> : <Sun aria-hidden="true" />}
        </button>
      </Tip>
      )}
    </div>
  )

  const healthy = me.data?.run_state === "running" && me.data.model !== "unavailable"
  const state = me.data ? (
    <span
      className={phone ? "jc-island" : "john-status"}
      data-tone={healthy ? "positive" : "warning"}
      data-testid="run-state"
    >
      {/* BigBrainUI's StatusMark (React Bits): a drawn check while John is healthy, the dashed ring
          while he waits. Hidden from a screen reader, which reads the words beside it. */}
      <span aria-hidden="true" className="inline-flex">
        <StatusMark status={healthy ? "done" : "pending"} size={14} strokeWidth={2.25} color="var(--warning)" doneColor="var(--positive)" />
      </span>
      {phone ? (
        // The island has a phone's width to share with two buttons: the sidebar's short words.
        // One span, so the island's flex gap sits after the mark and not around each " · ".
        <span className="min-w-0 truncate">
          <span translate="no">{t("appName")}</span>
          {" · "}
          {me.data.run_state === "running" ? t("barRunning") : t("barStopped")}
          {" · "}
          {me.data.run_state === "running" && me.data.model === "unavailable" ? t("runModelDown") : me.data.provider === "anthropic" ? t("barClaude") : t("barLocal")}
        </span>
      ) : (
        <span>
          {me.data.run_state === "running" ? t("runStateRunning") : t("runStateOther")}
          {" · "}
          {me.data.run_state === "running" && me.data.model === "unavailable" ? t("runModelDown") : whereRan(t, me.data.provider, me.data.origin === "lan")}
        </span>
      )}
    </span>
  ) : null

  // On a phone John's state is the island in Today's bar, so the line under the title is the date.
  const meta = (
    <p className="jc-header__meta">
      <span>{formatDay(date, zone, language)}</span>
      {phone ? null : state}
    </p>
  )

  // On a phone only Today keeps the greeting and the status line; elsewhere they push the content
  // below the fold. The chat's title lives in the bar, so the thread keeps its height.
  const bar = phone && chat ? <h1 className="jc-eyebrow" data-bar="true">{title}</h1> : null
  // A phone's Today bar leads with the island (KokonutUI's status island, in Hyaline): whether John is
  // running is the first thing to know when the app opens.
  const lead = props.hideTitle ? null : scrolled !== null ? scrolled : !phone ? eyebrow : props.place === "today" ? state : null

  return (
    <header className="jc-header" data-testid="header">
      <div className="jc-header__top" data-scrolled={phone && scrolled !== null ? "true" : undefined}>
        {/* A pushed screen (a task on a phone, a More page) brings its own heading and a way back:
            the place's eyebrow and status line would only push it down. */}
        {bar ?? (
          <p className="jc-eyebrow min-w-0" data-testid="eyebrow" data-bar={scrolled !== null ? "true" : undefined}>
            {lead}
          </p>
        )}
        {tools}
      </div>
      {/* A phone page brings its own large title (src/phone Page); the bar only takes it on scroll. */}
      {props.hideTitle || bar || (phone && owned.has(props.place)) ? null : (
        <>
          <h1 className={props.place === "today" ? "jc-display" : "hy-display-sm"}>{title}</h1>
          {phone && props.place !== "today" ? null : meta}
        </>
      )}
    </header>
  )
}
