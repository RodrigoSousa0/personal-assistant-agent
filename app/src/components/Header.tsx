import { Moon, RefreshCw, Search, Sun } from "lucide-react"
import { refreshAll } from "@/api/useResource"
import { Badge } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { greetingKey, localHour } from "@/lib/dayTime"
import { formatDay } from "@/lib/format"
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
 * Above every screen: an eyebrow (the greeting by the owner's hour on Today, the place's subtitle
 * elsewhere), the title, the date, John's state, and the three tools. `hideTitle` is for a pushed
 * screen that brings its own heading and a way back.
 */
export function Header(props: { place: Place; hideTitle: boolean }) {
  const { t, language, zone } = useI18n()
  const { me, today, theme, setTheme, openPalette } = useApp()
  const features = useFeatures()
  const now = useNow(60_000)
  const needs = me.data?.needs_attention ?? null
  const date = today.data?.date ?? now.toISOString()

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

  return (
    <header className="flex flex-wrap items-start justify-between gap-3 px-1" data-testid="header">
      <div className="hy-stack min-w-0 gap-1">
        <p className="hy-label text-ink-muted" data-testid="eyebrow">
          {eyebrow}
        </p>
        {props.hideTitle ? null : <h1 className="hy-display-sm">{title}</h1>}
        <p className="hy-secondary flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>{formatDay(date, zone, language)}</span>
          {me.data ? (
            <Badge tone={me.data.run_state === "running" ? "positive" : "warning"}>
              {me.data.run_state === "running" ? t("runStateRunning") : t("runStateOther")}
              {" · "}
              {me.data.provider === "anthropic" ? t("onClaude") : t("onComputer")}
            </Badge>
          ) : null}
        </p>
      </div>
      <div className="hy-row gap-2" role="toolbar" aria-label={t("tools")}>
        <button type="button" className="hy-btn min-h-12 md:min-h-10" aria-label={t("search")} onClick={openPalette}>
          <Search aria-hidden="true" />
          <span className="max-md:hidden">{t("search")}</span>
          <kbd className="hy-kbd max-md:hidden">{searchHint()}</kbd>
        </button>
        <button
          type="button"
          className="hy-btn hy-btn--icon size-12 md:size-10"
          aria-label={t("refresh")}
          onClick={() => {
            refreshAll()
            features.refresh()
          }}
        >
          <RefreshCw aria-hidden="true" />
        </button>
        <button
          type="button"
          className="hy-btn hy-btn--icon size-12 md:size-10"
          aria-label={t("switchTheme")}
          onClick={() => setTheme(theme === "dusk" ? "day" : "dusk")}
        >
          {theme === "dusk" ? <Moon aria-hidden="true" /> : <Sun aria-hidden="true" />}
        </button>
      </div>
    </header>
  )
}
