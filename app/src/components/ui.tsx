import { CircleAlert, RefreshCw, TriangleAlert, type LucideIcon } from "lucide-react"
import type { ReactNode } from "react"
import type { ApiError } from "@/api/client"
import type { Resource } from "@/api/useResource"
import { useI18n } from "@/i18n"

/** Untrusted text goes through here: a React text node, or "Hidden" when the server sent null. */
export function Text({ value }: { value: string | null | undefined }) {
  const { t } = useI18n()
  return value === null || value === undefined ? (
    <span className="text-ink-muted italic">{t("hidden")}</span>
  ) : (
    <>{value}</>
  )
}

export function Skeleton({ rows = 3 }: { rows?: number }) {
  const { t } = useI18n()
  return (
    <div aria-busy="true" aria-label={t("loading")} role="status" className="hy-stack">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="hy-glass hy-glass--card hy-card hy-pad--sm hy-stack">
          <div className="hy-skel h-3.5 w-2/5" />
          <div className="hy-skel h-5 w-3/4" />
          <div className="hy-skel h-3 w-1/2" />
        </div>
      ))}
    </div>
  )
}

export function EmptyState(props: {
  icon: LucideIcon
  title: string
  body?: string
  children?: ReactNode
}) {
  const Icon = props.icon
  return (
    <div className="hy-glass hy-glass--card hy-empty w-full max-w-none">
      <span className="hy-empty__icon">
        <Icon aria-hidden="true" />
      </span>
      <h2 className="hy-title">{props.title}</h2>
      {props.body ? <p className="hy-secondary">{props.body}</p> : null}
      {props.children ? <div className="hy-row">{props.children}</div> : null}
    </div>
  )
}

export function ErrorState({ error, retry }: { error: ApiError | null; retry: () => void }) {
  const { t } = useI18n()
  const missing = error?.status === 404
  return (
    <div className="hy-glass hy-glass--card hy-empty w-full max-w-none" role="alert">
      <span className="hy-empty__icon">
        <TriangleAlert aria-hidden="true" />
      </span>
      <h2 className="hy-title">{missing ? t("notFoundTitle") : t("errorTitle")}</h2>
      <p className="hy-secondary">{missing ? t("notFoundBody") : t("errorBody")}</p>
      {missing ? null : (
        <div className="hy-row">
          <button type="button" className="hy-btn min-h-12 md:min-h-0" onClick={retry}>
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

/** The disabled-actions note APP-3 replaces; buttons point at it with aria-describedby. */
export function ActionsNote({ id }: { id: string }) {
  const { t } = useI18n()
  return (
    <p id={id} className="hy-meta">
      {t("actionsLater")}
    </p>
  )
}

export function PageTitle({ children }: { children: ReactNode }) {
  return <h1 className="hy-display-sm px-1">{children}</h1>
}
