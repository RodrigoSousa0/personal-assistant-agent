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
 * Above every screen, on the field (Hyaline: the greeting may sit there in display type): the
 * eyebrow and the three tools on one line, so a phone keeps them in the top corner instead of a row
 * of their own; then the title; then the date and John's state as a mark and a word. `hideTitle` is
 * for a pushed screen that brings its own heading and a way back.
 */
export function Header(props: { place: Place; hideTitle: boolean }) {
  const { t, language, zone } = useI18n()
  const { me, today, needs, theme, setTheme, openPalette } = useApp()
  const features = useFeatures()
  const layout = useLayout()
  const now = useNow(60_000)
  const date = today.data?.date ?? now.toISOString()
  const phone = layout === "phone"
  // 48px on a phone, 44px on a tablet's touch screen, 40px with a pointer (Hyaline's floors).
  const square = phone ? "size-12" : layout === "tablet" ? "size-11" : "size-10"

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
      className={`hy-btn ${phone ? "size-12" : layout === "tablet" ? "min-h-11" : "min-h-10"}`}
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

  return (
    <header className="hy-stack gap-1 px-1" data-testid="header">
      <div className="flex items-center justify-between gap-3">
        <p className="hy-label min-w-0 text-ink-muted" data-testid="eyebrow">
          {eyebrow}
        </p>
        <div className="hy-row shrink-0 flex-nowrap gap-1 md:gap-2" role="toolbar" aria-label={t("tools")}>
          {phone ? <Tip label={t("search")}>{search}</Tip> : search}
          <Tip label={t("refresh")}>
            <button
              type="button"
              className={`hy-btn hy-btn--icon ${square}`}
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
              className={`hy-btn hy-btn--icon ${square}`}
              aria-label={t("switchTheme")}
              onClick={() => setTheme(theme === "dusk" ? "day" : "dusk")}
            >
              {theme === "dusk" ? <Moon aria-hidden="true" /> : <Sun aria-hidden="true" />}
            </button>
          </Tip>
        </div>
      </div>
      {props.hideTitle ? null : <h1 className="hy-display-sm -mt-1 md:-mt-3">{title}</h1>}
      <p className="hy-secondary flex flex-wrap items-center gap-x-3 gap-y-1">
        <span>{formatDay(date, zone, language)}</span>
        {me.data ? (
          <span className="john-status" data-tone={me.data.run_state === "running" ? "positive" : "warning"} data-testid="run-state">
            {me.data.run_state === "running" ? t("runStateRunning") : t("runStateOther")}
            {" · "}
            {me.data.provider === "anthropic" ? t("onClaude") : t("onComputer")}
          </span>
        ) : null}
      </p>
    </header>
  )
}
