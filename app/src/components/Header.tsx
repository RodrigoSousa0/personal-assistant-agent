import { Moon, RefreshCw, Search, Sun } from "lucide-react"
import { refreshAll } from "@/api/useResource"
import { Tip } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { greetingKey, localHour } from "@/lib/dayTime"
import { formatDay } from "@/lib/format"
import { useLayout } from "@/lib/layout"
import type { Place } from "@/lib/route"
import { useNow } from "@/lib/useNow"
import { useFeatures } from "@/state/features"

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
 * The compact header of a place (APP-7): a mono eyebrow and the three tools on one line, then a 26px
 * title, then the date and John's state in mono. `hideTitle` is for a pushed screen that brings its
 * own heading and a way back.
 */
export function Header(props: { place: Place; hideTitle: boolean }) {
  const { t, language, zone } = useI18n()
  const { me, today, needs, theme, setTheme, openPalette } = useApp()
  const features = useFeatures()
  const layout = useLayout()
  const now = useNow(60_000)
  const date = today.data?.date ?? now.toISOString()
  const phone = layout === "phone"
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
      {phone ? <Tip label={t("search")}>{search}</Tip> : search}
      <Tip label={t("refresh")}>
        <button
          type="button"
          className={`hy-btn hy-btn--ghost hy-btn--icon ${square}`}
          aria-label={t("refresh")}
          onClick={() => {
            refreshAll()
            features.refresh()
          }}
        >
          <RefreshCw aria-hidden="true" />
        </button>
      </Tip>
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
    </div>
  )

  const meta = (
    <p className="jc-header__meta">
      <span>{formatDay(date, zone, language)}</span>
      {me.data ? (
        <span className="john-status" data-tone={me.data.run_state === "running" ? "positive" : "warning"} data-testid="run-state">
          {me.data.run_state === "running" ? t("runStateRunning") : t("runStateOther")}
          {" · "}
          {me.data.provider === "anthropic" ? t("onClaude") : t("onComputer")}
        </span>
      ) : null}
    </p>
  )

  return (
    <header className="jc-header" data-testid="header">
      <div className="jc-header__top">
        <p className="jc-eyebrow min-w-0" data-testid="eyebrow">
          {eyebrow}
        </p>
        {tools}
      </div>
      {props.hideTitle ? null : <h1 className="hy-display-sm">{title}</h1>}
      {meta}
    </header>
  )
}
