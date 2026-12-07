/**
 * The phone's own component kit, drawn from KokonutUI (MIT, kokonutui.com): zinc neutrals, ring
 * borders instead of outlines, 13 to 15px type, rounded-2xl groups. It shares no class with the
 * desktop console: a phone screen is built from these and Tailwind only, so its density and look
 * are decided here and nowhere else.
 */
import { ChevronRight, Search as SearchIcon, type LucideIcon } from "lucide-react"
import { motion } from "motion/react"
import { useId, useState, type CSSProperties, type ReactNode } from "react"

export type Tone = "neutral" | "warning" | "danger" | "positive" | "info"

export const card =
  "rounded-2xl bg-white ring-1 ring-black/[0.06] shadow-[0_1px_2px_rgb(0_0_0/0.04)] dark:bg-zinc-900 dark:shadow-none dark:ring-white/[0.08]"
export const strong = "text-zinc-900 dark:text-zinc-100"
export const muted = "text-zinc-500 dark:text-zinc-400"
export const divide = "divide-y divide-black/[0.06] dark:divide-white/[0.06]"
const press = "transition-colors duration-100 active:bg-zinc-50 dark:active:bg-white/[0.03]"
const focus = "outline-none focus-visible:ring-2 focus-visible:ring-zinc-400 focus-visible:ring-inset"

export const btn = {
  primary:
    "inline-flex h-11 items-center justify-center gap-1.5 rounded-full bg-zinc-900 px-4 text-[14px] font-medium text-white shadow-[inset_0_1px_0_rgb(255_255_255/0.14),0_1px_2px_rgb(0_0_0/0.16)] transition-transform duration-100 active:scale-[0.98] disabled:opacity-40 dark:bg-zinc-100 dark:text-zinc-900",
  secondary:
    "inline-flex h-11 items-center justify-center gap-1.5 rounded-full bg-zinc-100 px-4 text-[14px] font-medium text-zinc-900 transition-transform duration-100 active:scale-[0.98] disabled:opacity-40 dark:bg-zinc-800 dark:text-zinc-100",
  /** Something that cannot be taken back: the secondary pill with the danger colour on its words. */
  danger:
    "inline-flex h-11 items-center justify-center gap-1.5 rounded-full bg-red-50 px-4 text-[14px] font-medium text-red-600 transition-transform duration-100 active:scale-[0.98] disabled:opacity-40 dark:bg-red-500/10 dark:text-red-400",
  /** A choice among several: outlined, filled while pressed. */
  chip: "inline-flex h-11 items-center rounded-full px-4 text-[14px] font-medium text-zinc-700 ring-1 ring-black/[0.08] transition-colors disabled:opacity-40 aria-pressed:bg-zinc-900 aria-pressed:text-white aria-pressed:ring-transparent dark:text-zinc-300 dark:ring-white/[0.1] dark:aria-pressed:bg-zinc-100 dark:aria-pressed:text-zinc-900",
}

/** A text field: the search field's shape without its icon. */
export const input =
  "h-11 w-full min-w-0 rounded-xl bg-zinc-100 px-3.5 text-[15px] text-zinc-900 placeholder:text-zinc-400 outline-none ring-1 ring-transparent transition-shadow focus:ring-zinc-300 dark:bg-zinc-900 dark:text-zinc-100 dark:ring-white/[0.06] dark:focus:ring-zinc-600"
export const label = "text-[13px] font-medium text-zinc-500 dark:text-zinc-400"

const tiles: Record<Tone, string> = {
  neutral: "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300",
  warning: "bg-amber-50 text-amber-600 dark:bg-amber-500/10 dark:text-amber-400",
  danger: "bg-red-50 text-red-600 dark:bg-red-500/10 dark:text-red-400",
  positive: "bg-emerald-50 text-emerald-600 dark:bg-emerald-500/10 dark:text-emerald-400",
  info: "bg-sky-50 text-sky-700 dark:bg-sky-500/10 dark:text-sky-300",
}

export const toneText: Record<Tone, string> = {
  neutral: muted,
  warning: "text-amber-600 dark:text-amber-400",
  danger: "text-red-600 dark:text-red-400",
  positive: "text-emerald-600 dark:text-emerald-400",
  info: "text-sky-700 dark:text-sky-300",
}

/** A screen: its large title and one line under it, then its sections 24px apart. */
export function Page(props: { title: ReactNode; subtitle?: ReactNode; action?: ReactNode; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-6 pb-2">
      <header className="flex items-end justify-between gap-3 pt-1">
        <div className="min-w-0">
          <h1 className={`text-[26px] font-semibold leading-tight tracking-tight text-balance ${strong}`}>{props.title}</h1>
          {props.subtitle ? <p className={`mt-1 text-[14px] ${muted}`}>{props.subtitle}</p> : null}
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
        <h2 id={id} className={`text-[13px] font-medium ${muted}`}>
          {props.title}
          {props.count ? <span className="ml-1.5 tabular-nums text-zinc-400 dark:text-zinc-500">{props.count}</span> : null}
        </h2>
        {props.action}
      </div>
      {props.children}
    </section>
  )
}

/** A link-like word at the end of a section's label line. */
export function SectionAction(props: { children: ReactNode; onClick?: () => void; href?: string; expanded?: boolean }) {
  const cls = `-my-2 flex min-h-11 items-center text-[13px] font-medium ${strong}`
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

export function Tile({ icon: Icon, tone = "neutral" }: { icon: LucideIcon; tone?: Tone }) {
  return (
    <span className={`flex size-8 shrink-0 items-center justify-center rounded-lg ${tiles[tone]}`} aria-hidden="true">
      <Icon className="size-4" strokeWidth={1.75} />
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
        <span className={`line-clamp-2 block text-[15px] font-medium leading-snug ${strong}`}>{props.title}</span>
        {props.subtitle ? <span className={`mt-0.5 block text-[13px] leading-snug ${muted}`}>{props.subtitle}</span> : null}
      </span>
      {props.trailing}
      {props.href || props.onClick ? <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-zinc-400 dark:text-zinc-500" /> : null}
    </>
  )
  const cls = `flex min-h-12 w-full items-center gap-3 px-3.5 py-2.5 text-left ${focus}`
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
    <span className={`inline-flex h-5 shrink-0 items-center rounded-full px-2 text-[12px] font-medium whitespace-nowrap ${tiles[tone]}`}>
      {children}
    </span>
  )
}

/** KokonutUI Smooth Tab: one pill that springs to the picked option. */
export function Segmented<V extends string>(props: { label: string; value: V; options: { value: V; label: string; icon?: LucideIcon }[]; onChange: (value: V) => void }) {
  const pill = useId()
  return (
    <div role="group" aria-label={props.label} className="flex rounded-full bg-zinc-100 p-1 dark:bg-zinc-900 dark:ring-1 dark:ring-white/[0.06]">
      {props.options.map((o) => {
        const on = o.value === props.value
        const Icon = o.icon
        return (
          <button
            key={o.value}
            type="button"
            aria-pressed={on}
            onClick={() => props.onChange(o.value)}
            className={`relative flex h-9 flex-1 items-center justify-center gap-1.5 rounded-full text-[14px] font-medium transition-colors duration-150 ${on ? strong : `${muted} hover:text-zinc-900 dark:hover:text-zinc-100`} outline-none focus-visible:ring-2 focus-visible:ring-zinc-400`}
          >
            {on ? (
              <motion.span
                layoutId={pill}
                aria-hidden="true"
                className="absolute inset-0 rounded-full bg-white shadow-[0_1px_2px_rgb(0_0_0/0.08)] ring-1 ring-black/[0.04] dark:bg-zinc-700 dark:ring-white/[0.06]"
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
      <SearchIcon aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-zinc-400" />
      <input
        id={props.id}
        type="search"
        autoComplete="off"
        placeholder={props.placeholder}
        value={props.value}
        onChange={(event) => props.onChange(event.target.value)}
        className={`h-11 w-full rounded-full bg-zinc-100 pr-4 pl-10 text-[15px] ${strong} placeholder:text-zinc-400 outline-none ring-1 ring-transparent transition-shadow focus:ring-zinc-300 dark:bg-zinc-900 dark:ring-white/[0.06] dark:focus:ring-zinc-600`}
      />
    </div>
  )
}

/** KokonutUI metric card, small: a number a glance reads and the word for what it counts. */
export function Stat(props: { href: string; icon: LucideIcon; tone?: Tone; value: number; label: string; testId?: string }) {
  const Icon = props.icon
  return (
    <a href={props.href} data-testid={props.testId} className={`${card} ${press} flex flex-col gap-3 p-3.5 ${focus}`}>
      <span className="flex items-center justify-between">
        <Icon aria-hidden="true" className={`size-4 ${toneText[props.tone ?? "neutral"]}`} strokeWidth={1.75} />
        <ChevronRight aria-hidden="true" className="size-4 text-zinc-400 dark:text-zinc-500" />
      </span>
      <span>
        <span className={`block text-[22px] font-semibold leading-none tabular-nums tracking-tight ${strong}`}>{props.value}</span>
        <span className={`mt-1.5 block text-[13px] ${muted}`}>{props.label}</span>
      </span>
    </a>
  )
}

/** Five short segments for how far John has followed a task through; the label names the step. */
export function Progress(props: { on: boolean[]; label: string; caption?: string }) {
  const last = props.on.lastIndexOf(true)
  return (
    <div className="flex items-center gap-3">
      <div role="img" aria-label={props.label} className="flex w-24 shrink-0 gap-1">
        {props.on.map((value, i) => (
          <span
            key={i}
            className={`h-1 flex-1 rounded-full ${i <= last && value ? "bg-zinc-900 dark:bg-zinc-100" : i <= last ? "bg-zinc-400 dark:bg-zinc-500" : "bg-zinc-200 dark:bg-zinc-800"}`}
          />
        ))}
      </div>
      {props.caption ? <span className={`truncate text-[13px] ${muted}`}>{props.caption}</span> : null}
    </div>
  )
}

/** An empty screen says what would fill it and offers the one way to start. */
export function Empty(props: { icon: LucideIcon; title: string; body: string; children?: ReactNode }) {
  return (
    <div className={`${card} flex flex-col items-center gap-3 px-6 py-10 text-center`}>
      <Tile icon={props.icon} />
      <div>
        <p className={`text-[15px] font-medium ${strong}`}>{props.title}</p>
        <p className={`mt-1 text-[14px] ${muted}`}>{props.body}</p>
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
      <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)} className={`flex min-h-11 items-center gap-1 text-[13px] font-medium ${strong}`}>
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
        <div key={i} className="flex min-h-11 items-baseline justify-between gap-4 px-3.5 py-2.5">
          <dt className={`shrink-0 text-[14px] ${muted}`}>{row.label}</dt>
          <dd className={`min-w-0 text-right text-[14px] font-medium tabular-nums break-words ${strong}`}>{row.value}</dd>
        </div>
      ))}
    </dl>
  )
}

/** KokonutUI inline alert: a tinted tile and a sentence, in a card; never a coloured band. */
export function Note(props: { icon: LucideIcon; tone?: Tone; children: ReactNode; role?: "status" | "alert" }) {
  return (
    <div className={`${card} flex items-start gap-3 p-3.5`} role={props.role}>
      <Tile icon={props.icon} tone={props.tone ?? "neutral"} />
      <div className={`min-w-0 flex-1 pt-1 text-[14px] leading-snug ${strong}`}>{props.children}</div>
    </div>
  )
}

/** An on/off switch: a real button with role switch, sized for a thumb. */
export function Switch(props: { id?: string; checked: boolean; onChange: (on: boolean) => void; labelledBy?: string }) {
  return (
    <button
      id={props.id}
      type="button"
      role="switch"
      aria-checked={props.checked}
      aria-labelledby={props.labelledBy}
      onClick={() => props.onChange(!props.checked)}
      className={`relative h-7 w-12 shrink-0 rounded-full transition-colors duration-150 ${props.checked ? "bg-zinc-900 dark:bg-zinc-100" : "bg-zinc-200 dark:bg-zinc-700"} outline-none focus-visible:ring-2 focus-visible:ring-zinc-400`}
    >
      <motion.span
        aria-hidden="true"
        className="absolute top-0.5 left-0.5 size-6 rounded-full bg-white shadow-[0_1px_2px_rgb(0_0_0/0.2)] dark:bg-zinc-900"
        animate={{ x: props.checked ? 20 : 0 }}
        transition={{ type: "spring", stiffness: 520, damping: 38 }}
      />
    </button>
  )
}

/** One settings line inside a card: what it is, an optional hint, and its control on the right. */
export function Setting(props: { id: string; title: string; hint?: string; children: ReactNode }) {
  return (
    <div className="flex min-h-14 items-center justify-between gap-4 px-3.5 py-3">
      <div className="min-w-0">
        <p id={props.id} className={`text-[15px] font-medium ${strong}`}>
          {props.title}
        </p>
        {props.hint ? <p className={`mt-0.5 text-[13px] ${muted}`}>{props.hint}</p> : null}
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
