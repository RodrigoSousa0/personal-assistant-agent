import { CircleAlert, RefreshCw, TriangleAlert, type LucideIcon } from "lucide-react"
import { useState, type ReactNode } from "react"
import type { ApiError } from "@/api/client"
import type { Resource } from "@/api/useResource"
import { useI18n } from "@/i18n"

/** A panel's heading: an optional mark, the words and the count. The count is part of the heading's
 * text, so a screen reader hears "Needs you 5" and the eye reads it as data (Geist Mono). */
export function SectionTitle(props: { id: string; icon?: LucideIcon; count?: number; children: ReactNode }) {
  const Icon = props.icon
  return (
    <h2 className="hy-title john-section-title" id={props.id}>
      {Icon ? <Icon aria-hidden="true" /> : null}
      <span className="min-w-0">{props.children}</span>
      {props.count === undefined ? null : <span className="john-count">{props.count}</span>}
    </h2>
  )
}

/**
 * The tooltip of an icon-only button (Hyaline Tooltip): the button's own label, shown on hover with
 * a pointer and on keyboard focus, hidden again with Escape. It repeats the accessible name, so it is
 * hidden from screen readers. `align="end"` keeps it on screen for a control at the right edge.
 */
export function Tip(props: { label: string; align?: "center" | "end"; side?: "bottom" | "top"; children: ReactNode }) {
  const [hidden, setHidden] = useState(false)
  return (
    <span
      className="john-tip"
      data-align={props.align === "end" ? "end" : undefined}
      data-side={props.side === "top" ? "top" : undefined}
      data-hidden={hidden ? "" : undefined}
      onKeyDown={(event) => {
        if (event.key === "Escape") setHidden(true)
      }}
      onPointerLeave={() => setHidden(false)}
      onBlur={() => setHidden(false)}
    >
      {props.children}
      <span className="hy-tip" aria-hidden="true">
        {props.label}
      </span>
    </span>
  )
}

/** Untrusted text goes through here: a React text node, or "Hidden" when the server sent null. */
export function Text({ value }: { value: string | null | undefined }) {
  const { t } = useI18n()
  return value === null || value === undefined ? (
    <span className="text-ink-muted italic">{t("hidden")}</span>
  ) : (
    <bdi>{value}</bdi>
  )
}

/** Loading: panels in the final layout (a heading line, then rows), never a spinner. */
export function Skeleton({ rows = 3 }: { rows?: number }) {
  const { t } = useI18n()
  return (
    <div aria-busy="true" aria-label={t("loading")} role="status" className="hy-stack gap-4">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="hy-glass hy-glass--card hy-card hy-stack gap-3 p-4 md:p-5">
          <div className="hy-skel h-4 w-1/3" />
          <div className="hy-skel h-5 w-3/4" />
          <div className="hy-skel h-3 w-1/2" />
        </div>
      ))}
    </div>
  )
}

/** First use or no results: what belongs here, one sentence, and the action that fills it. */
export function EmptyState(props: {
  icon: LucideIcon
  title: string
  body?: string
  children?: ReactNode
}) {
  const Icon = props.icon
  return (
    <div className="hy-glass hy-glass--card hy-empty w-full max-w-none p-6 md:p-8">
      <span className="hy-empty__icon">
        <Icon aria-hidden="true" />
      </span>
      <div className="hy-stack max-w-[60ch] gap-1">
        <h2 className="hy-title">{props.title}</h2>
        {props.body ? <p className="hy-secondary">{props.body}</p> : null}
      </div>
      {props.children ? <div className="hy-row gap-2">{props.children}</div> : null}
    </div>
  )
}

export function ErrorState({ error, retry }: { error: ApiError | null; retry: () => void }) {
  const { t } = useI18n()
  const missing = error?.status === 404
  return (
    <div className="hy-glass hy-glass--card hy-empty w-full max-w-none p-6 md:p-8" role="alert">
      <span className="hy-empty__icon">
        <TriangleAlert aria-hidden="true" />
      </span>
      <div className="hy-stack max-w-[60ch] gap-1">
        <h2 className="hy-title">{missing ? t("notFoundTitle") : t("errorTitle")}</h2>
        <p className="hy-secondary">{missing ? t("notFoundBody") : t("errorBody")}</p>
      </div>
      {missing ? null : (
        <div className="hy-row">
          <button type="button" className="hy-btn min-h-12 md:min-h-10" onClick={retry}>
            <RefreshCw aria-hidden="true" />
            {t("retry")}
          </button>
        </div>
      )}
    </div>
  )
}

/** The line shown when a refresh failed but earlier data is still on screen (the "partial" state). */
export function PartialNote() {
  const { t } = useI18n()
  return (
    <p className="hy-banner hy-banner--warning hy-glass" role="status">
      <CircleAlert aria-hidden="true" />
      <span className="hy-banner__body">{t("errorPartial")}</span>
    </p>
  )
}

/**
 * The five states of 03-layout.md for one resource: skeleton, empty, error with retry and partial.
 * (No results is the screen's own, because only the screen knows the query.)
 */
export function DataView<T>(props: {
  resource: Resource<T>
  skeletonRows?: number
  isEmpty?: (data: T) => boolean
  empty?: ReactNode
  children: (data: T) => ReactNode
}) {
  const { resource } = props
  if (resource.status === "loading") return <Skeleton rows={props.skeletonRows} />
  if (resource.status === "error" || resource.data === null) {
    return <ErrorState error={resource.error} retry={resource.retry} />
  }
  if (props.isEmpty?.(resource.data) && props.empty) return <>{props.empty}</>
  return (
    <>
      {resource.partial ? <PartialNote /> : null}
      {props.children(resource.data)}
    </>
  )
}

export function Badge(props: {
  tone?: "positive" | "warning" | "danger" | "info" | "accent"
  children: ReactNode
}) {
  return (
    <span className={`hy-badge${props.tone ? ` hy-badge--${props.tone}` : ""}`}>{props.children}</span>
  )
}

export function PageTitle({ children }: { children: ReactNode }) {
  return <h1 className="hy-display-sm px-1">{children}</h1>
}
