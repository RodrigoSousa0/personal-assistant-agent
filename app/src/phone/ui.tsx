/**
 * The phone's component kit, on BigBrainUI Mobile (ExpoKit's kit theme): the `kit-*` tokens in
 * app.css, 16px body and 14px secondary text, a 4pt grid with 16px margins and 24px between
 * sections, 12px corners with pills for chips, hairline edges instead of shadows, and colour only
 * for state. It shares no class with the desktop console: a phone screen is built from these and
 * Tailwind only, so its density and look are decided here and nowhere else.
 */
import { ChevronRight, Search as SearchIcon, type LucideIcon } from "lucide-react"
import { useFold } from "@/components/Fold"
import StatusMark from "@/components/StatusMark"
import { motion } from "motion/react"
import { useId, useState, type CSSProperties, type ReactNode } from "react"

export type Tone = "neutral" | "warning" | "danger" | "positive" | "info"

export const card = "rounded-kit-md border border-kit-border bg-kit-card"
export const strong = "text-kit-fg"
export const muted = "text-kit-muted-fg"
export const divide = "divide-y divide-kit-border"
const press = "transition-colors duration-100 active:bg-kit-muted"
const focus = "outline-none focus-visible:ring-2 focus-visible:ring-kit-ring focus-visible:ring-inset"
const control =
  "inline-flex h-11 items-center justify-center gap-2 rounded-kit-md px-4 text-[16px] font-medium transition-[transform,background-color] duration-100 active:scale-[0.98] disabled:opacity-40 outline-none focus-visible:ring-2 focus-visible:ring-kit-ring focus-visible:ring-offset-2 focus-visible:ring-offset-kit-bg"

export const btn = {
  primary: `${control} bg-kit-primary text-kit-primary-fg`,
  secondary: `${control} bg-kit-secondary text-kit-fg`,
  /** Something that cannot be taken back: the secondary button with the danger colour on its words. */
  danger: `${control} bg-kit-secondary text-kit-danger`,
  /** A choice among several: an outlined pill, filled while pressed. */
  chip: "inline-flex h-11 items-center rounded-full border border-kit-border px-4 text-[14px] font-medium text-kit-fg transition-colors disabled:opacity-40 aria-pressed:border-transparent aria-pressed:bg-kit-primary aria-pressed:text-kit-primary-fg outline-none focus-visible:ring-2 focus-visible:ring-kit-ring",
}

/** A text field: the search field's shape without its icon. */
// 16px text keeps a phone browser from zooming into the field on focus.
export const input =
  "h-11 w-full min-w-0 rounded-kit-md border border-kit-input bg-kit-card px-3.5 text-[16px] text-kit-fg placeholder:text-kit-muted-fg outline-none transition-colors focus:border-kit-ring"
export const label = "text-[14px] font-medium text-kit-muted-fg"

/** Colour carries state only: success, warning, danger. "Prepared" (info) reads in the text colour. */
export const toneText: Record<Tone, string> = {
  neutral: muted,
  warning: "text-kit-warning",
  danger: "text-kit-danger",
  positive: "text-kit-success",
  info: strong,
}

/** A screen: its large title and one line under it, then its sections 24px apart. */
export function Page(props: { title: ReactNode; subtitle?: ReactNode; action?: ReactNode; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-6 pb-2">
      <header className="flex items-end justify-between gap-3 pt-1">
        <div className="min-w-0">
          <h1 className={`text-[30px] leading-9 font-semibold tracking-[-0.8px] text-balance ${strong}`}>{props.title}</h1>
          {props.subtitle ? <p className={`mt-1 text-[14px] leading-5 ${muted}`}>{props.subtitle}</p> : null}
        </div>
        {props.action}
      </header>
      {props.children}
    </div>
  )
}

/** A titled group: a quiet label, then whatever it holds. `label` names a region for a screen reader. */
export function Section(props: { title: string; count?: number; action?: ReactNode; children: ReactNode; testId?: string }) {
  const id = useId()
  return (
    <section aria-labelledby={id} className="flex flex-col gap-2" data-testid={props.testId}>
      <div className="flex min-h-6 items-center justify-between gap-3 px-1">
        <h2 id={id} className={`flex items-center gap-1.5 text-[14px] font-medium ${muted}`}>
          {props.title}
          {props.count ? <span className={`inline-grid h-5 min-w-5 place-items-center rounded-full bg-kit-muted px-1.5 text-[12px] font-semibold tabular-nums ${strong}`}>{props.count}</span> : null}
        </h2>
        {props.action}
      </div>
      {props.children}
    </section>
  )
}

/**
 * A titled group whose label folds it (remembered across visits through `useFold`): the label is a
 * button with `aria-expanded`, inside the heading. `forceOpen` keeps it open with a plain label.
 */
export function FoldSection(props: { name: string; title: string; count?: number; forceOpen?: boolean; children: ReactNode }) {
  const id = useId()
  const body = useId()
  const [stored, toggle] = useFold(props.name)
  const open = props.forceOpen === true || stored
  const label = (
    <>
      {props.title}
      {props.count ? <span className={`inline-grid h-5 min-w-5 place-items-center rounded-full bg-kit-muted px-1.5 text-[12px] font-semibold tabular-nums ${strong}`}>{props.count}</span> : null}
    </>
  )
  return (
    <section aria-labelledby={id} className="flex flex-col gap-2" data-open={open ? "true" : "false"}>
      <h2 className={`flex min-h-6 items-center px-1 text-[14px] font-medium ${muted}`}>
        {props.forceOpen ? (
          <span id={id} className="flex items-center gap-1.5">
            {label}
          </span>
        ) : (
          <button
            id={id}
            type="button"
            aria-expanded={open}
            aria-controls={open ? body : undefined}
            onClick={toggle}
            className={`-mx-1 -my-2 flex min-h-11 items-center gap-1.5 rounded-kit-md px-1 ${focus}`}
          >
            <ChevronRight aria-hidden="true" className={`size-4 transition-transform motion-reduce:transition-none ${open ? "rotate-90" : ""}`} />
            {label}
          </button>
        )}
      </h2>
      {open ? (
        <div id={body} className="flex flex-col gap-2">
          {props.children}
        </div>
      ) : null}
    </section>
  )
}

/** A link-like word at the end of a section's label line. */
export function SectionAction(props: { children: ReactNode; onClick?: () => void; href?: string; expanded?: boolean }) {
  const cls = `-my-2 flex min-h-11 items-center text-[14px] font-medium ${strong}`
  return props.href ? (
    <a href={props.href} className={cls}>
      {props.children}
    </a>
  ) : (
    <button type="button" className={cls} aria-expanded={props.expanded} onClick={props.onClick}>
      {props.children}
    </button>
  )
}

export function List(props: { children: ReactNode; label?: string; testId?: string }) {
  return (
    <ul className={`${card} ${divide} overflow-hidden`} aria-label={props.label} data-testid={props.testId}>
      {props.children}
    </ul>
  )
}

/** A row's icon: plain, in a fixed 24px column, coloured only when it carries a state. */
export function Tile({ icon: Icon, tone = "neutral" }: { icon: LucideIcon; tone?: Tone }) {
  return (
    <span className={`flex w-6 shrink-0 justify-center ${toneText[tone]}`} aria-hidden="true">
      <Icon className="size-5" strokeWidth={1.75} />
    </span>
  )
}

/**
 * One row of a list: an optional tile, a title with one line under it, something trailing, and a
 * chevron when the row opens something. A row is a link, a button or plain, never a nested control.
 */
export function Row(props: {
  icon?: LucideIcon
  tone?: Tone
  lead?: ReactNode
  title: ReactNode
  subtitle?: ReactNode
  trailing?: ReactNode
  href?: string
  onClick?: () => void
  label?: string
  testId?: string
  after?: ReactNode
  /** "div" inside a container that is already the list item (the stack). */
  as?: "li" | "div"
}) {
  const Wrap = props.as ?? "li"
  const body = (
    <>
      {props.lead ?? (props.icon ? <Tile icon={props.icon} tone={props.tone} /> : null)}
      <span className="min-w-0 flex-1">
        <span className={`line-clamp-2 block text-[16px] leading-[22px] ${strong}`}>{props.title}</span>
        {props.subtitle ? <span className={`mt-0.5 block text-[14px] leading-5 ${muted}`}>{props.subtitle}</span> : null}
      </span>
      {props.trailing}
      {props.href || props.onClick ? <ChevronRight aria-hidden="true" className={`size-4 shrink-0 ${muted}`} /> : null}
    </>
  )
  const cls = `flex min-h-14 w-full items-center gap-3 px-4 py-3 text-left ${focus}`
  return (
    <Wrap data-testid={props.testId}>
      {props.href ? (
        <a href={props.href} className={`${cls} ${press}`} aria-label={props.label}>
          {body}
        </a>
      ) : props.onClick ? (
        <button type="button" className={`${cls} ${press}`} aria-label={props.label} onClick={props.onClick}>
          {body}
        </button>
      ) : (
        <div className={cls}>{body}</div>
      )}
      {props.after}
    </Wrap>
  )
}

export function Tag({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span className={`inline-flex h-6 shrink-0 items-center rounded-full bg-kit-muted px-2.5 text-[12px] font-medium whitespace-nowrap ${toneText[tone]}`}>
      {children}
    </span>
  )
}

/** KokonutUI Smooth Tab: one pill that springs to the picked option. */
export function Segmented<V extends string>(props: { label: string; value: V; options: { value: V; label: string; icon?: LucideIcon }[]; onChange: (value: V) => void }) {
  const pill = useId()
  return (
    <div role="group" aria-label={props.label} className="flex rounded-kit-md bg-kit-secondary p-1">
      {props.options.map((o) => {
        const on = o.value === props.value
        const Icon = o.icon
        return (
          <button
            key={o.value}
            type="button"
            aria-pressed={on}
            onClick={() => props.onChange(o.value)}
            className={`relative flex h-11 flex-1 items-center justify-center gap-1.5 rounded-[8px] text-[14px] font-medium transition-colors duration-150 ${on ? strong : muted} outline-none focus-visible:ring-2 focus-visible:ring-kit-ring`}
          >
            {on ? (
              <motion.span
                layoutId={pill}
                aria-hidden="true"
                className="absolute inset-0 rounded-[8px] border border-kit-border bg-kit-card"
                transition={{ type: "spring", stiffness: 420, damping: 38 }}
              />
            ) : null}
            {Icon ? <Icon aria-hidden="true" className="relative size-4" /> : null}
            <span className="relative">{o.label}</span>
          </button>
        )
      })}
    </div>
  )
}

/** A rounded search field; the label is for a screen reader, the placeholder says what to type. */
export function SearchField(props: { id: string; label: string; placeholder: string; value: string; onChange: (value: string) => void }) {
  return (
    <div className="relative">
      <label htmlFor={props.id} className="sr-only">
        {props.label}
      </label>
      <SearchIcon aria-hidden="true" className={`pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 ${muted}`} />
      <input
        id={props.id}
        type="search"
        autoComplete="off"
        placeholder={props.placeholder}
        value={props.value}
        onChange={(event) => props.onChange(event.target.value)}
        className={`h-11 w-full rounded-kit-md border border-transparent bg-kit-muted pr-4 pl-10 text-[16px] ${strong} placeholder:text-kit-muted-fg outline-none transition-colors focus:border-kit-ring`}
      />
    </div>
  )
}

/** KokonutUI metric card, small: a number a glance reads and the word for what it counts. */
export function Stat(props: { href: string; icon: LucideIcon; tone?: Tone; value: number; label: string; testId?: string }) {
  const Icon = props.icon
  return (
    <a href={props.href} data-testid={props.testId} className={`${card} ${press} flex flex-col gap-3 p-4 ${focus}`}>
      <span className="flex items-center justify-between">
        <Icon aria-hidden="true" className={`size-5 ${toneText[props.tone ?? "neutral"]}`} strokeWidth={1.75} />
        <ChevronRight aria-hidden="true" className={`size-4 ${muted}`} />
      </span>
      <span>
        <span className={`block text-[30px] leading-9 font-semibold tracking-[-0.8px] tabular-nums ${strong}`}>{props.value}</span>
        <span className={`block text-[14px] leading-5 ${muted}`}>{props.label}</span>
      </span>
    </a>
  )
}

/** Five short segments for how far John has followed a task through; the label names the step. */
export function Progress(props: { on: boolean[]; label: string; caption?: string }) {
  const share = props.on.filter(Boolean).length / Math.max(props.on.length, 1)
  return (
    <div className="flex items-center gap-2">
      <span role="img" aria-label={props.label} className={`inline-flex ${strong}`}>
        <span aria-hidden="true" className="inline-flex">
          <StatusMark status={share >= 1 ? "done" : "running"} progress={share} size={18} doneColor="var(--kit-success)" />
        </span>
      </span>
      {props.caption ? <span className={`truncate text-[14px] ${muted}`}>{props.caption}</span> : null}
    </div>
  )
}

/** An empty screen says what would fill it and offers the one way to start. */
export function Empty(props: { icon: LucideIcon; title: string; body: string; children?: ReactNode }) {
  return (
    <div className={`${card} flex flex-col items-center gap-3 px-6 py-10 text-center`}>
      <props.icon aria-hidden="true" className={`size-8 ${muted}`} strokeWidth={1.5} />
      <div>
        <p className={`text-[18px] leading-6 font-semibold ${strong}`}>{props.title}</p>
        <p className={`mt-1 text-[14px] leading-5 ${muted}`}>{props.body}</p>
      </div>
      {props.children}
    </div>
  )
}

const PEEK = 10

/**
 * KokonutUI notification stack: the first card in front, two peeking behind it; a tap on the edge
 * or the section's "Show all" spreads them into a list. Cards behind are inert while stacked.
 */
export function Stack(props: { items: { key: string; node: ReactNode }[]; open: boolean; onOpen: () => void }) {
  const stacked = !props.open && props.items.length > 1
  const behind = Math.min(props.items.length - 1, 2)
  return (
    <ul
      className={`grid gap-2 ${stacked ? "cursor-pointer" : ""}`}
      style={stacked ? ({ paddingBottom: behind * PEEK } as CSSProperties) : undefined}
      onClick={(event) => {
        if (stacked && event.target === event.currentTarget) props.onOpen()
      }}
    >
      {props.items.map((item, depth) => {
        const hidden = stacked && depth > 0
        return (
          <motion.li
            key={item.key}
            layout
            initial={false}
            animate={{ y: stacked ? depth * PEEK : 0, scale: stacked ? 1 - depth * 0.05 : 1, opacity: stacked && depth > 2 ? 0 : 1 }}
            transition={{ type: "spring", stiffness: 420, damping: 38 }}
            className={`${card} origin-top overflow-hidden ${stacked ? "[grid-area:1/1]" : ""}`}
            style={{ zIndex: props.items.length - depth }}
            aria-hidden={hidden || undefined}
            inert={hidden || undefined}
          >
            {item.node}
          </motion.li>
        )
      })}
    </ul>
  )
}

/** A disclosure inside a card: a quiet line that opens what it names. */
export function Fold(props: { label: string; children: ReactNode }) {
  const [open, setOpen] = useState(false)
  const id = useId()
  return (
    <div>
      <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)} className={`flex min-h-11 items-center gap-1 text-[14px] font-medium ${strong}`}>
        <ChevronRight aria-hidden="true" className={`size-4 transition-transform duration-150 ${open ? "rotate-90" : ""}`} />
        {props.label}
      </button>
      {open ? (
        <div id={id} className="pt-1">
          {props.children}
        </div>
      ) : null}
    </div>
  )
}

/** A grouped table of label and value pairs, iOS-settings style: label left, value right. */
export function KV(props: { rows: { label: ReactNode; value: ReactNode }[]; label?: string }) {
  return (
    <dl className={`${card} ${divide} overflow-hidden`} aria-label={props.label}>
      {props.rows.map((row, i) => (
        <div key={i} className="flex min-h-12 items-baseline justify-between gap-4 px-4 py-3">
          <dt className={`shrink-0 text-[16px] ${muted}`}>{row.label}</dt>
          <dd className={`min-w-0 text-right text-[16px] tabular-nums break-words ${strong}`}>{row.value}</dd>
        </div>
      ))}
    </dl>
  )
}

/** An inline alert: the state's icon and a sentence, in a card; never a coloured band. */
export function Note(props: { icon: LucideIcon; tone?: Tone; children: ReactNode; role?: "status" | "alert" }) {
  return (
    <div className={`${card} flex items-start gap-3 p-4`} role={props.role}>
      <Tile icon={props.icon} tone={props.tone ?? "neutral"} />
      <div className={`min-w-0 flex-1 text-[16px] leading-[22px] ${strong}`}>{props.children}</div>
    </div>
  )
}

/** An on/off switch: a real button with role switch, sized for a thumb. */
export function Switch(props: { id?: string; checked: boolean; onChange: (on: boolean) => void; labelledBy?: string; describedBy?: string; disabled?: boolean }) {
  return (
    <button
      id={props.id}
      type="button"
      role="switch"
      aria-checked={props.checked}
      aria-labelledby={props.labelledBy}
      aria-describedby={props.describedBy}
      disabled={props.disabled}
      onClick={() => props.onChange(!props.checked)}
      // The ::before widens the 28px track to a 44px hit area; the off track uses the muted text
      // colour, the kit's lightest token that still reaches 3:1 against a card in both themes.
      className={`relative h-7 w-12 shrink-0 rounded-full transition-colors duration-150 before:absolute before:-inset-2 before:content-[''] disabled:opacity-40 ${props.checked ? "bg-kit-primary" : "bg-kit-muted-fg"} outline-none focus-visible:ring-2 focus-visible:ring-kit-ring focus-visible:ring-offset-2 focus-visible:ring-offset-kit-bg`}
    >
      <motion.span
        aria-hidden="true"
        className="absolute top-0.5 left-0.5 size-6 rounded-full bg-kit-primary-fg"
        animate={{ x: props.checked ? 20 : 0 }}
        transition={{ type: "spring", stiffness: 520, damping: 38 }}
      />
    </button>
  )
}

/** One settings line inside a card: what it is, an optional hint, and its control on the right. */
export function Setting(props: { id: string; title: string; hint?: string; children: ReactNode }) {
  return (
    <div className="flex min-h-14 items-center justify-between gap-4 px-4 py-3">
      <div className="min-w-0">
        <p id={props.id} className={`text-[16px] leading-[22px] ${strong}`}>
          {props.title}
        </p>
        {props.hint ? <p className={`mt-0.5 text-[14px] leading-5 ${muted}`}>{props.hint}</p> : null}
      </div>
      {props.children}
    </div>
  )
}

/** A card that holds free content with the kit's padding. */
export function Panel(props: { children: ReactNode; label?: string; testId?: string }) {
  return (
    <section className={`${card} flex flex-col gap-3 p-4`} aria-label={props.label} data-testid={props.testId}>
      {props.children}
    </section>
  )
}
