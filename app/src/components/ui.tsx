import { Switch as KitSwitch } from "@/phone/ui"
import { CircleAlert, Laptop, Monitor, RefreshCw, Send, TriangleAlert, X, type LucideIcon } from "lucide-react"
import { motion } from "motion/react"
import { useEffect, useId, useRef, useState, type ReactNode } from "react"
import type { ApiError } from "@/api/client"
import type { Interface } from "@/api/types"
import type { Resource } from "@/api/useResource"
import { phaseKeys } from "@/lib/phases"
import { unreachableKey, useAwayFrom } from "@/lib/reach"
import { useI18n } from "@/i18n"
import { formatTime } from "@/lib/format"
import { useLayout } from "@/lib/layout"
import { useCountdown } from "@/lib/useNow"

/** A panel's heading: an optional mark, the words and the count. The count is part of the heading's
 * text, so a screen reader hears "Needs you 5" and the eye reads it as data (tabular figures). */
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
 * The tooltip of an icon-only button (Hyaline Tooltip, improved): the button's own label and, when
 * there is one, its shortcut, shown on hover with a pointer and on keyboard focus, hidden again with
 * Escape. It repeats the accessible name, so it is hidden from screen readers.
 */
export function Tip(props: {
  label: string
  shortcut?: string
  align?: "center" | "end" | "start"
  side?: "bottom" | "top" | "right"
  children: ReactNode
}) {
  const [hidden, setHidden] = useState(false)
  return (
    <span
      className="john-tip"
      data-align={props.align === "end" || props.align === "start" ? props.align : undefined}
      data-side={props.side === "top" || props.side === "right" ? props.side : undefined}
      data-hidden={hidden ? "" : undefined}
      onKeyDown={(event) => {
        // Prevented only when it hides, so a page's own Escape (TaskDetail goes back) waits for the next press.
        if (event.key === "Escape" && !hidden) {
          event.preventDefault()
          setHidden(true)
        }
      }}
      onPointerLeave={() => setHidden(false)}
      onBlur={() => setHidden(false)}
    >
      {props.children}
      <span className="hy-tip" aria-hidden="true">
        {props.label}
        {props.shortcut ? <span className="hy-kbd">{props.shortcut}</span> : null}
      </span>
    </span>
  )
}

/**
 * A square icon-only button with its tooltip (VectorLab icon-buttons): the label is the accessible
 * name and the tooltip, the shortcut is shown in the tooltip only. `size` follows the touch floor of
 * the layout it sits in.
 */
export function IconButton(props: {
  label: string
  icon: LucideIcon
  onClick: () => void
  shortcut?: string
  size?: string
  align?: "center" | "end" | "start"
  side?: "bottom" | "top" | "right"
  pressed?: boolean
  className?: string
}) {
  const Icon = props.icon
  return (
    <Tip label={props.label} shortcut={props.shortcut} align={props.align} side={props.side}>
      <button
        type="button"
        className={`hy-btn hy-btn--ghost hy-btn--icon ${props.size ?? "size-9"} ${props.className ?? ""}`}
        aria-label={props.label}
        aria-pressed={props.pressed}
        onClick={props.onClick}
      >
        <Icon aria-hidden="true" />
      </button>
    </Tip>
  )
}

/** A segmented control (one of a few views or filters): buttons in a group, the current one pressed. */
export function SegmentedControl<V extends string>(props: {
  label: string
  labelId?: string
  value: V
  options: { value: V; label: string; icon?: LucideIcon }[]
  onChange: (value: V) => void
  className?: string
}) {
  const pill = useId()
  return (
    <div
      className={`jc-seg ${props.className ?? ""}`}
      role="group"
      aria-label={props.labelId ? undefined : props.label}
      aria-labelledby={props.labelId}
    >
      {props.options.map((option) => {
        const Icon = option.icon
        const on = props.value === option.value
        return (
          <button key={option.value} type="button" aria-pressed={on} onClick={() => props.onChange(option.value)}>
            {/* KokonutUI Smooth Tab: one pill that slides to the picked option, so the eye follows the change. */}
            {on ? <motion.span layoutId={pill} className="jc-seg__pill" aria-hidden="true" transition={{ type: "spring", stiffness: 420, damping: 38 }} /> : null}
            {Icon ? <Icon aria-hidden="true" /> : null}
            <span className="relative">{option.label}</span>
          </button>
        )
      })}
    </div>
  )
}

/** Hyaline's switch with a 44px hit area. Read-only switches say why under their label. */
export function Switch(props: { id?: string; checked: boolean; labelledBy: string; describedBy?: string; disabled?: boolean; onChange?: (next: boolean) => void }) {
  if (useLayout() === "phone") return <KitSwitch {...props} onChange={(next) => props.onChange?.(next)} />
  return (
    <button
      id={props.id}
      type="button"
      role="switch"
      className="hy-switch"
      aria-checked={props.checked}
      aria-labelledby={props.labelledBy}
      aria-describedby={props.describedBy}
      disabled={props.disabled}
      onClick={() => props.onChange?.(!props.checked)}
    />
  )
}

/**
 * The follow-through thread, John's signature: five stations, Noticed, Remembered, Prepared, Acted,
 * Verified, joined by one line that is solid where the data proves a phase and dotted where it does
 * not yet. The furthest proven station is the accent (the one "now"). The thin thread sits on every
 * task row; `full` is the larger one that heads a task, with the current phase named under it. The
 * same marks head each phase of the task's story, so the motif reads the same from Today to a task.
 */
// The full thread's caption: where the task stands, as one sentence, not a phase name and "3 of 5".
const phaseSays = ["phaseSaysNoticed", "phaseSaysRemembered", "phaseSaysPrepared", "phaseSaysActed", "phaseSaysVerified"] as const
const rowStage = ["rowStageNoticed", "rowStageRemembered", "rowStagePrepared", "rowStageActed", "rowStageVerified"] as const

/** `proposed`: a suggestion the owner has not accepted yet, so its row says "Noticed", not "Tracking". */
// A task that is closed, cancelled or only suggested says so instead of its furthest stage, so a
// finished task never reads "John is keeping track of this".
const stateSays: Partial<Record<string, "phaseSaysClosed" | "phaseSaysCancelled" | "phaseSaysProposed">> = {
  closed: "phaseSaysClosed",
  cancelled: "phaseSaysCancelled",
  proposed: "phaseSaysProposed",
}

export function FollowThrough({ on, full = false, proposed = false, state }: { on: boolean[]; full?: boolean; proposed?: boolean; state?: string }) {
  const { t } = useI18n()
  const last = on.lastIndexOf(true)
  const names = phaseKeys.filter((_, i) => on[i]).map((k) => t(k))
  // The full thread is the task's progress; a row's thin one names itself apart, so a screen with
  // both still has one "Progress" image.
  const label = t(full ? "phaseLabel" : "rowPhaseLabel", { names: names.length ? names.join(", ") : t("phaseNone") })
  const line = (
    <div className={`jc-ft${full ? " jc-ft--full" : ""}`} role="img" aria-label={label}>
      {on.map((value, i) => (
        <i key={i} className={i === last ? "is-now" : value ? "is-on" : undefined} />
      ))}
    </div>
  )
  // A row says its furthest stage in one word beside the dots, so five dots never need a legend.
  if (!full)
    return (
      <span className="jc-ft-row" data-testid="row-stage">
        {line}
        <span className="jc-ft__stage" aria-hidden="true">
          {t(proposed && last === 1 ? "rowStageNoticed" : (rowStage[last] ?? "phaseNone"))}
        </span>
      </span>
    )

  return (
    <div className="flex items-center gap-3" data-testid="follow-through">
      {line}
      <p className="jc-ft__caption" aria-hidden="true">
        {t((state ? stateSays[state] : undefined) ?? phaseSays[last] ?? "phaseNone")}
      </p>
    </div>
  )
}

const ifaceIcons: Record<Interface, LucideIcon> = { telegram: Send, terminal: Laptop, app: Monitor }
const ifaceKeys = { telegram: "ifaceTelegram", terminal: "ifaceTerminal", app: "ifaceApp" } as const

/** Where something was asked: one badge for John's three interfaces, everywhere it appears. */
export function InterfaceBadge({ iface, label }: { iface: Interface; label?: string }) {
  const { t } = useI18n()
  const Icon = ifaceIcons[iface] ?? Monitor
  return (
    <span className="jc-iface" data-iface={iface}>
      <Icon aria-hidden="true" />
      {label ?? t(ifaceKeys[iface] ?? "ifaceApp")}
    </span>
  )
}

/** A budget meter: used of the cap, as a bar and as numbers (the numbers carry it, not the colour). */
export function Meter(props: { name: string; used: number; cap: number; unit?: string }) {
  const { t } = useI18n()
  const phone = useLayout() === "phone"
  const cap = Math.max(props.cap, 0)
  const fraction = cap === 0 ? 0 : Math.min(1, Math.max(0, props.used / cap))
  const level = fraction >= 1 ? "full" : fraction >= 0.75 ? "high" : "ok"
  const used = `${props.used}${props.unit ?? ""}`
  const capText = `${props.cap}${props.unit ?? ""}`
  const label = t("meterLabel", { name: props.name, used, cap: capText })
  if (phone)
    // The kit's meter: the name and the numbers on one line over a hairline track; a full budget
    // turns the fill to the warning colour, the numbers still say it.
    return (
      <div className="flex flex-col gap-1.5" role="meter" aria-valuemin={0} aria-valuemax={cap} aria-valuenow={Math.min(props.used, cap)} aria-label={label}>
        <span className="flex justify-between text-[14px] text-kit-muted-fg" aria-hidden="true">
          <span>{props.name}</span>
          <span className="tabular-nums">
            {used}/{capText}
          </span>
        </span>
        <span className="h-1 overflow-hidden rounded-full bg-kit-muted" aria-hidden="true">
          <span className={`block h-full rounded-full ${level === "full" ? "bg-kit-warning" : "bg-kit-fg"}`} style={{ width: `${Math.round(fraction * 100)}%` }} />
        </span>
      </div>
    )
  return (
    <div className="jc-meter" data-level={level} role="meter" aria-valuemin={0} aria-valuemax={cap} aria-valuenow={Math.min(props.used, cap)} aria-label={label}>
      <span>{props.name}</span>
      <span className="jc-meter__track" aria-hidden="true">
        <span className="jc-meter__fill block" style={{ width: `${Math.round(fraction * 100)}%` }} />
      </span>
      <span aria-hidden="true">
        {used}/{capText}
      </span>
    </div>
  )
}

/**
 * A slide-over sheet (Hyaline Sheet): a modal panel from the right. Focus moves into it, Tab stays
 * inside, Escape and the close button call `onClose`, and focus returns to what opened it.
 */
export function Sheet(props: { label: string; onClose: () => void; children: ReactNode; testId?: string }) {
  const { t } = useI18n()
  const panel = useRef<HTMLElement>(null)
  const { onClose } = props
  useEffect(() => {
    const opener = document.activeElement
    panel.current?.focus()
    // The page behind a modal sheet does not scroll (a phone would scroll it under the finger).
    const overflow = document.body.style.overflow
    document.body.style.overflow = "hidden"
    return () => {
      document.body.style.overflow = overflow
      // The row that opened it may have left with the decision: focus then goes to the page.
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus()
      else document.getElementById("main")?.focus()
    }
  }, [])
  return (
    <>
      <div className="jc-sheet-scrim" onMouseDown={onClose} aria-hidden="true" />
      <aside
        ref={panel}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={props.label}
        className="jc-sheet outline-none"
        data-testid={props.testId}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.stopPropagation()
            onClose()
            return
          }
          if (event.key !== "Tab") return
          const focusable = Array.from(
            panel.current?.querySelectorAll<HTMLElement>("a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary, [tabindex='0']") ?? [],
          )
          const first = focusable[0]
          const last = focusable[focusable.length - 1]
          if (!first || !last) return
          if (event.shiftKey && (document.activeElement === first || document.activeElement === panel.current)) {
            event.preventDefault()
            last.focus()
          } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault()
            first.focus()
          }
        }}
      >
        <div className="jc-sheet__head">
          <p className="hy-label">{props.label}</p>
          <IconButton label={t("closeSheet")} icon={X} onClick={onClose} shortcut="Esc" align="end" size="size-11 lg:size-9" />
        </div>
        <div className="jc-sheet__body">{props.children}</div>
      </aside>
    </>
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
    <div aria-busy="true" aria-label={t("loading")} role="status" className="hy-stack gap-3">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="hy-glass hy-glass--card hy-stack gap-3 p-4">
          <div className="hy-skel h-3 w-1/4" />
          <div className="hy-skel h-4 w-3/4" />
          <div className="hy-skel h-3 w-1/2" />
        </div>
      ))}
    </div>
  )
}

/** First use or no results: what belongs here, one sentence, and the action that fills it. The
 * empty state is the one place the grid shows through. */
export function EmptyState(props: {
  icon: LucideIcon
  title: string
  body?: string
  children?: ReactNode
}) {
  const Icon = props.icon
  return (
    <div className="hy-glass hy-glass--card hy-empty jc-empty-field w-full max-w-none p-6 md:p-8">
      <span className="hy-empty__icon bg-[var(--surface)]">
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
        <p className="hy-secondary">{missing ? t("notFoundBody") : t(unreachableKey(error))}</p>
      </div>
      {missing ? null : (
        <div className="hy-row">
          <button type="button" className="hy-btn min-h-12 lg:min-h-9" onClick={retry}>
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
  // A paired phone that cannot reach its computer says so once, in the banner (SF-d idea 13).
  if (useAwayFrom() !== null) return null
  return (
    <p className="hy-banner hy-banner--warning" role="status">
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
  // A phone's pushed page takes the kit's large title (src/phone/ui Page), not the console's.
  if (useLayout() === "phone") return <h1 className="pt-1 text-[26px] leading-tight font-semibold tracking-tight text-balance text-kit-fg">{children}</h1>
  return <h1 className="hy-display-sm px-0.5">{children}</h1>
}

/** When a decision closes, as a clock time ("Answer by 13:01"), not a ring: red only in the last
 * five minutes, "Expired" after. shortcut: the time has no date, since a decision window is hours
 * long; add the day if windows ever cross midnight. */
export function AnswerBy({ at }: { at: string }) {
  const { t, zone } = useI18n()
  const left = useCountdown(at)
  const late = !left.expired && left.remainingMs < 5 * 60_000
  return (
    <span className={`hy-secondary hy-num shrink-0${late ? " text-danger" : ""}`} data-testid="answer-by">
      {left.expired ? t("expired") : t("answerBy", { time: formatTime(at, zone) })}
    </span>
  )
}

/** "Details": literal data (fingerprints, commands, where something was asked) kept off the daily
 * view, closed by default. Besides the code, the one place monospace may appear. */
export function Details({ children, testId }: { children: ReactNode; testId?: string }) {
  const { t } = useI18n()
  return (
    <details className="jc-details hy-meta" data-testid={testId}>
      <summary>{t("details")}</summary>
      {children}
    </details>
  )
}
