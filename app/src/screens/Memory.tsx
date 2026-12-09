import { Brain, ChevronRight, Ellipsis, GanttChart, List, MessageCircle, Network, Search } from "lucide-react"
import { AnimatePresence, motion } from "motion/react"
import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode, type RefObject } from "react"
import type { Memory, MemoryDigest, MemoryFact, MemoryNote, MemorySource } from "@/api/types"
import { command } from "@/api/harness"
import { useResource } from "@/api/useResource"
import { layoutMemory, MemoryMap, type MapNode } from "@/components/MemoryMap"
import { MemoryTimeline } from "@/components/MemoryTimeline"
import { HeldCard } from "@/components/tools/parts"
import { FoldPanel } from "@/components/Fold"
import { Waiting } from "@/components/Waiting"
import { Badge as Pill, DataView, EmptyState, SegmentedControl, Text } from "@/components/ui"
import { useI18n, type T } from "@/i18n"
import { formatInstant, readableNotes, valueText } from "@/lib/format"
import { digestKindLabel, factTitle, predicateLabel, relationLabel, skillName, sourceLabel } from "@/lib/labels"
import { InspectorSlot, useHasInspector } from "@/lib/inspector"
import { useLayout } from "@/lib/layout"
import { hrefFor, navigate } from "@/lib/route"
import { useNow } from "@/lib/useNow"
import { useActions } from "@/state/actions"
import { useChat } from "@/state/chat"
import { btn, card, Empty, FoldSection, List as KitList, muted, Page, Row, SearchField, Segmented, strong, toneText } from "@/phone/ui"

// The mail providers a digest line can come from (`fake_mail` and `mail_fixture` in demo mode).
const MAIL_PROVIDERS: ReadonlySet<string> = new Set(["gmail", "fake_mail", "mail_fixture"])

const small = "hy-btn hy-btn--sm min-h-12 min-w-12 lg:min-h-8 md:min-w-0"
const square = "hy-btn hy-btn--ghost hy-btn--icon hy-btn--sm size-12 lg:size-8"
const menuItem = `flex min-h-11 w-full items-center rounded-kit-md px-3 text-left text-[14px] ${strong} hover:bg-kit-muted focus-visible:bg-kit-muted outline-none`

/** A note cut to `max` characters, by code point so an emoji is never cut in half. */
function shortNote(text: string, max: number): string {
  const chars = Array.from(text)
  return chars.length > max ? `${chars.slice(0, max - 1).join("").trimEnd()}…` : text
}

/**
 * Forget, asked once in place: the question names what happens and that it cannot be undone, the
 * destructive button says what it forgets, Cancel has the focus (the safe default) and Escape is
 * Cancel. The note itself is the row's title right above, so the question never loses its subject.
 */
function ForgetAsk(props: { note: string | null; onForget: (event: MouseEvent<HTMLButtonElement>) => void; onCancel: () => void; disabled: boolean }) {
  const { t } = useI18n()
  const phone = useLayout() === "phone"
  const cancel = useRef<HTMLButtonElement>(null)
  useEffect(() => cancel.current?.focus(), [])
  // The question names the note, cut short so a long one does not bury the buttons.
  const short = shortNote(props.note ?? "", 60)
  const ask = short === "" ? t("forgetAskPlain") : t("forgetAsk", { note: short })
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.stopPropagation()
      props.onCancel()
    }
  }
  if (phone)
    return (
      <div className={`${card} flex w-full flex-col gap-3 p-4`} role="group" aria-label={ask} onKeyDown={onKey}>
        <p className={`text-[16px] font-semibold ${strong}`}>{ask}</p>
        <p className={`text-[14px] ${muted}`}>{t("forgetBody")}</p>
        <div className="flex gap-2">
          <button type="button" className={`${btn.danger} flex-1`} disabled={props.disabled} onClick={props.onForget}>
            {t("forgetNote")}
          </button>
          <button ref={cancel} type="button" className={`${btn.secondary} flex-1`} onClick={props.onCancel}>
            {t("cancel")}
          </button>
        </div>
      </div>
    )
  return (
    <div
      className="hy-stack w-full gap-2 border border-[color-mix(in_srgb,var(--danger)_30%,transparent)] bg-[color-mix(in_srgb,var(--danger)_6%,var(--surface))] p-3"
      role="group"
      aria-label={ask}
      onKeyDown={onKey}
    >
      <p className="hy-label">{ask}</p>
      <p className="hy-meta">{t("forgetBody")}</p>
      <div className="hy-row gap-2">
        <button type="button" className={`${small} hy-btn--danger`} disabled={props.disabled} onClick={props.onForget}>
          {t("forgetNote")}
        </button>
        <button ref={cancel} type="button" className={small} onClick={props.onCancel}>
          {t("cancel")}
        </button>
      </div>
    </div>
  )
}

/** Keep or Let John manage as an icon toggle with its tooltip, and Forget behind its question. The same
 * handlers serve a list row and the map's inspector. */
function NoteActions(props: { note: MemoryNote; labelled?: boolean }) {
  const [heldId, setHeldId] = useState<string | null>(null)
  return (
    <>
      <NoteButtons {...props} onHeld={setHeldId} />
      {heldId === null ? null : (
        <div className="basis-full">
          <HeldCard id={heldId} />
        </div>
      )}
    </>
  )
}

function NoteButtons({ note, labelled = false, onHeld }: { note: MemoryNote; labelled?: boolean; onHeld: (id: string) => void }) {
  const { t } = useI18n()
  const actions = useActions()
  const [asking, setAsking] = useState(false)
  const forgetRef = useRef<HTMLButtonElement>(null)
  // A forgotten note's row leaves with the re-read, and the focus would fall to the page body: it
  // lands on the row's list if that stays, else on the search field, which every view has.
  const forgotten = useRef<{ list: HTMLElement | null } | null>(null)
  useEffect(
    () => () => {
      if (forgotten.current === null || (document.activeElement !== null && document.activeElement !== document.body)) return
      const list = forgotten.current.list
      const target = list?.isConnected ? list : document.getElementById("memory-search")
      target?.focus()
    },
    [],
  )
  const disabled = !actions.enabled || actions.busy
  // A dead control is not drawn: while the route waits, the screen says so once.
  if (actions.lan || actions.waiting) return null
  const cancel = () => {
    setAsking(false)
    // Focus goes back to the control that asked, as it does when an overlay closes.
    requestAnimationFrame(() => forgetRef.current?.focus())
  }
  if (asking) {
    return (
      <ForgetAsk
        note={note.text}
        disabled={disabled}
        onCancel={cancel}
        onForget={(event) => {
          const list = event.currentTarget.closest<HTMLElement>("[data-forget-focus]")
          cancel()
          void actions.run(command.memoryForget(note.id)).then((a) => {
            if (a?.kind === "held") onHeld(a.confirmation_id)
            else if (a?.kind === "command" && a.executed) forgotten.current = { list }
          })
        }}
      />
    )
  }
  // Keep and Let John manage flip the one stored bit (`/memory pin` and `/memory unpin`).
  const kept = note.source === "owner"
  const pinLabel = kept ? t("letJohnManage") : t("keep")
  const togglePin = () => void actions.run(kept ? command.memoryUnpin(note.id) : command.memoryPin(note.id))
  if (labelled) {
    // In the inspector there is room for words: the same two controls, as words only.
    return (
      <div className="hy-row gap-2">
        <button type="button" className={small} disabled={disabled} onClick={togglePin}>
          {pinLabel}
        </button>
        <button ref={forgetRef} type="button" className={`${small} hy-btn--danger`} disabled={disabled} onClick={() => setAsking(true)}>
          {t("forget")}
        </button>
      </div>
    )
  }
  return <NoteMenu note={note} buttonRef={forgetRef} disabled={disabled} pinLabel={pinLabel} onPin={togglePin} onForget={() => setAsking(true)} />
}

/**
 * The row's one "⋯" menu: Keep or Let John manage, and Forget…, in words. It follows the menu-button pattern:
 * Enter, Space or ArrowDown opens it on the first item, the arrows move, Escape closes it and gives
 * the focus back, and Tab or a click outside closes it.
 */
function NoteMenu(props: {
  note: MemoryNote
  buttonRef: RefObject<HTMLButtonElement | null>
  disabled: boolean
  pinLabel: string
  onPin: () => void
  onForget: () => void
}) {
  const { t } = useI18n()
  const phone = useLayout() === "phone"
  const [open, setOpen] = useState(false)
  const menu = useRef<HTMLDivElement>(null)
  const menuId = useId()
  const items = () => [...(menu.current?.querySelectorAll<HTMLButtonElement>("[role=menuitem]") ?? [])]
  useEffect(() => {
    if (!open) return
    items()[0]?.focus()
    const outside = (event: PointerEvent) => {
      const target = event.target as Node
      if (!menu.current?.contains(target) && !props.buttonRef.current?.contains(target)) setOpen(false)
    }
    document.addEventListener("pointerdown", outside)
    return () => document.removeEventListener("pointerdown", outside)
  }, [open, props.buttonRef])
  const close = (refocus: boolean) => {
    setOpen(false)
    if (refocus) props.buttonRef.current?.focus()
  }
  const onMenuKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const list = items()
    const at = list.indexOf(document.activeElement as HTMLButtonElement)
    if (event.key === "Escape") {
      event.preventDefault()
      event.stopPropagation()
      close(true)
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault()
      const step = event.key === "ArrowDown" ? 1 : -1
      list[(at + step + list.length) % list.length]?.focus()
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault()
      list[event.key === "Home" ? 0 : list.length - 1]?.focus()
    } else if (event.key === "Tab") {
      setOpen(false)
    }
  }
  const choose = (run: () => void) => {
    close(true)
    run()
  }
  return (
    <div className="relative shrink-0">
      <button
        ref={props.buttonRef}
        type="button"
        className={phone ? `grid size-11 place-items-center rounded-full ${muted} hover:bg-kit-muted disabled:opacity-40` : square}
        disabled={props.disabled}
        aria-label={t("noteMenu", { note: shortNote(props.note.text ?? t("hidden"), 40) })}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen(!open)}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown") {
            event.preventDefault()
            setOpen(true)
          }
        }}
      >
        <Ellipsis aria-hidden="true" />
      </button>
      {open ? (
        <div
          ref={menu}
          id={menuId}
          role="menu"
          aria-label={t("noteMenu", { note: shortNote(props.note.text ?? t("hidden"), 40) })}
          className={phone ? `${card} absolute right-0 top-full z-20 mt-1 flex min-w-48 flex-col p-1 shadow-[0_8px_24px_rgb(0_0_0/0.12)]` : "hy-glass hy-menu absolute right-0 top-full z-20 mt-1 rounded-[10px]"}
          onKeyDown={onMenuKey}
        >
          <button type="button" role="menuitem" tabIndex={-1} className={phone ? menuItem : "hy-menu__item min-h-12 rounded-[6px] lg:min-h-9"} onClick={() => choose(props.onPin)}>
            {props.pinLabel}
          </button>
          <button
            type="button"
            role="menuitem"
            tabIndex={-1}
            className={phone ? `${menuItem} ${toneText.danger}` : "hy-menu__item hy-menu__item--danger min-h-12 rounded-[6px] lg:min-h-9"}
            onClick={() => choose(props.onForget)}
          >
            {t("forgetMenu")}
          </button>
        </div>
      ) : null}
    </div>
  )
}

function Provenance({ note }: { note: MemoryNote }) {
  const { t } = useI18n()
  const phone = useLayout() === "phone"
  if (phone) return <span className={`font-medium ${note.source === "owner" ? strong : toneText.info}`}>{note.source === "owner" ? t("kept") : t("johnNoted")}</span>
  return <Pill tone={note.source === "owner" ? "accent" : "info"}>{note.source === "owner" ? t("kept") : t("johnNoted")}</Pill>
}

/** Each source as its label and date, or the plain sentence for an item with none: "you told John
 * directly" only for a note the owner keeps, since only that is known to come from the owner. */
function Origins({ sources, owner }: { sources: MemorySource[]; owner: boolean }) {
  const { t, zone } = useI18n()
  if (sources.length === 0) return <p className="hy-meta">{owner ? t("noSource") : t("noSourceKept")}</p>
  return (
    <ul className="hy-stack gap-1" data-testid="origins">
      {sources.map((s, i) => {
        const label = s.label === null ? t("hidden") : sourceLabel(t, s.label)
        return (
          <li key={i} className="text-sm text-ink">
            {s.at ? t("sourceDate", { label, when: formatInstant(s.at, zone) }) : label}
          </li>
        )
      })}
    </ul>
  )
}

/** A fact's valid window in words: "from X to Y", "from X", "until Y", its label, or not known. */
function validText(fact: MemoryFact, t: T, zone: string): string {
  const from = fact.valid_from ? formatInstant(fact.valid_from, zone) : null
  const to = fact.valid_to ? formatInstant(fact.valid_to, zone) : null
  if (from && to) return t("factValidRange", { from, to })
  if (from) return t("factValidFrom", { from })
  if (to) return t("factValidUntil", { to })
  return fact.valid_label ?? t("factValidUnknown")
}

/** What is stored about one item, beside its sources: dates, window, earlier values. */
function ItemFacts({ item }: { item: Item }) {
  const { t, zone } = useI18n()
  const when = (value: string) => formatInstant(value, zone)
  if (item.kind === "note") {
    const note = item.note
    return (
      <dl className="hy-kv">
        <dt>{t("tlLearned")}</dt>
        <dd className="hy-num">{when(note.created_at)}</dd>
        {note.updated_at !== note.created_at ? (
          <>
            <dt>{t("noteChanged")}</dt>
            <dd className="hy-num">{when(note.updated_at)}</dd>
          </>
        ) : null}
        <dt>{t("tlUsed")}</dt>
        <dd className="hy-num">{note.last_used_at ? when(note.last_used_at) : t("neverUsed")}</dd>
      </dl>
    )
  }
  if (item.kind === "digest") {
    const line = item.line
    return (
      <dl className="hy-kv">
        <dt>{t("tlLearned")}</dt>
        <dd className="hy-num">{when(line.recorded_at)}</dd>
        <dt>{t("saidBy")}</dt>
        <dd>{line.from_owner ? t("digestFromYou") : MAIL_PROVIDERS.has(line.provider ?? "") ? t("digestFromMail") : t("digestFromChat")}</dd>
      </dl>
    )
  }
  const fact = item.fact
  return (
    <>
      <dl className="hy-kv">
        <dt>{t("factValid")}</dt>
        <dd className="hy-num">{validText(fact, t, zone)}</dd>
        <dt>{t("factSeen")}</dt>
        <dd className="hy-num">{when(fact.observed_at)}</dd>
      </dl>
      {fact.superseded_count > 0 ? (
        <p className="hy-meta">{fact.superseded_count === 1 ? t("factEarlierOne") : t("factEarlier", { n: fact.superseded_count })}</p>
      ) : null}
    </>
  )
}

type Item = { kind: "note"; note: MemoryNote } | { kind: "digest"; line: MemoryDigest } | { kind: "fact"; fact: MemoryFact }

const sourcesOf = (item: Item) => (item.kind === "note" ? item.note.sources : item.kind === "digest" ? item.line.sources : item.fact.sources)
const ownerSaid = (item: Item) => item.kind === "note" && item.note.source === "owner"

/** The row's title and its one meta line, the same for the list and the map's inspector. */
function itemTitle(item: Item, t: T, day: (value: string) => string): string | null {
  if (item.kind === "note") return item.note.text
  if (item.kind === "digest") return item.line.text
  return factTitle(t, item.fact, day)
}

/** The day formatter for date-only values, stable per zone (the map memoises on it). */
function useDay(): (value: string) => string {
  const { zone } = useI18n()
  return useCallback((value: string) => valueText(value, zone), [zone])
}

/** The meta line; `children` ends it (the list puts "Where this came from" there). */
function ItemMeta({ item, children }: { item: Item; children?: ReactNode }) {
  const { t, zone } = useI18n()
  const phone = useLayout() === "phone"
  const facts = phone ? `flex flex-wrap gap-x-2 gap-y-0.5 text-[14px] ${muted}` : "jc-facts"
  const Badge = phone ? Word : Pill
  if (item.kind === "note") {
    const note = item.note
    return (
      <p className={facts}>
        <Provenance note={note} />
        <span className="hy-num">{note.last_used_at ? t("lastUsed", { when: formatInstant(note.last_used_at, zone) }) : t("neverUsed")}</span>
        {children}
      </p>
    )
  }
  if (item.kind === "digest") {
    const line = item.line
    return (
      <p className={facts}>
        {line.kind === "person" || line.kind === "plan" ? null : <Badge tone="info">{digestKindLabel(t, line.kind)}</Badge>}
        {specific(line) ? <Badge>{relationLabel(t, line.relation)}</Badge> : null}
        {line.when ? (
          <span>
            {t("digestWhen")} <Text value={line.when} />
          </span>
        ) : null}
        {line.with_whom ? (
          <span>
            {t("digestWith")} <Text value={line.with_whom} />
          </span>
        ) : null}
        {children}
      </p>
    )
  }
  const fact = item.fact
  return (
    <p className={facts}>
      <span>
        <Text value={fact.subject} />
      </span>
      {fact.status === "uncertain" ? <Badge tone="warning">{t("factUncertain")}</Badge> : null}
      {fact.status === "conflict" ? <Badge tone="danger">{t("factConflict")}</Badge> : null}
      {children}
    </p>
  )
}

/** A relation worth showing: `other` says nothing. */
const specific = (line: MemoryDigest): line is MemoryDigest & { relation: NonNullable<MemoryDigest["relation"]> } => line.relation !== null && line.relation !== "other"

/** Who a person is, from what the messages said, and the plans they are part of; a bare name says
 * so in words. `onOpen` makes each plan a button (the list scrolls to it; the map opens it). */
function PersonKnows({ line, plans, onOpen }: { line: MemoryDigest; plans: MemoryDigest[]; onOpen: (plan: MemoryDigest) => void }) {
  const { t } = useI18n()
  const phone = useLayout() === "phone"
  const nothing = !line.about && !specific(line) && plans.length === 0
  return (
    <>
      {nothing ? <p className={phone ? `text-[14px] ${muted}` : "hy-meta"}>{t("personUnknown")}</p> : null}
      {plans.length > 0 ? (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1" data-testid="person-plans">
          <span className={phone ? `text-[14px] ${muted}` : "hy-meta"}>{plans.length === 1 ? t("inPlansOne") : t("inPlans", { n: plans.length })}</span>
          {plans.map((plan) => (
            <button
              key={plan.id}
              type="button"
              className="hy-btn hy-btn--ghost hy-btn--sm min-h-12 px-1.5 text-xs font-normal lg:min-h-6"
              onClick={() => onOpen(plan)}
            >
              {plan.text ?? t("hidden")}
            </button>
          ))}
        </div>
      ) : null}
    </>
  )
}

/** Who a person is, as the messages said it: shown right under their name. */
function PersonAbout({ line }: { line: MemoryDigest }) {
  const phone = useLayout() === "phone"
  if (!line.about) return null
  return (
    <p className={phone ? `text-[14px] ${muted}` : "hy-secondary"} data-testid="person-about">
      <Text value={line.about} />
    </p>
  )
}

/** The people a plan is shared with, as small chips. */
function PlanPeople({ people }: { people: MemoryDigest[] }) {
  const { t } = useI18n()
  if (people.length === 0) return null
  return (
    <ul className="flex flex-wrap gap-1" aria-label={t("linkedPeople")} data-testid="plan-people">
      {people.map((p) => (
        <li key={p.id}>
          <Pill>{p.text ?? t("hidden")}</Pill>
        </li>
      ))}
    </ul>
  )
}

/** A badge's words on a phone: its colour on the text, no pill. */
function Word({ tone, children }: { tone?: "info" | "warning" | "danger"; children: ReactNode }) {
  return <span className={`font-medium ${toneText[tone ?? "neutral"]}`}>{children}</span>
}

/** One item of the list: its title and meta, the note menu, and "Where this came from" to open. */
/** `sub` sits right under the title (a person's `about`: who they are before where it came from);
 * `extra` follows the meta line. */
function ItemRow({ item, sub, extra, domId }: { item: Item; sub?: ReactNode; extra?: ReactNode; domId?: string }) {
  const { t } = useI18n()
  const day = useDay()
  const [open, setOpen] = useState(false)
  const panel = useId()
  const phone = useLayout() === "phone"
  const origin = (
    <div id={panel} className={phone ? "flex flex-col gap-2 border-l-2 border-kit-border pl-3" : "hy-stack gap-2 border-l-2 border-line pl-3"} data-testid="item-origin">
      <Origins sources={sourcesOf(item)} owner={ownerSaid(item)} />
      <ItemFacts item={item} />
    </div>
  )
  if (phone)
    // KokonutUI AI memory: a dense row, title and one meta line; where it came from opens in place
    // from the row's own button instead of taking a third line on every row.
    return (
      <li id={domId} tabIndex={domId ? -1 : undefined} className="flex items-start gap-1 py-2.5 pr-1.5 pl-4" data-testid={item.kind}>
        <div className="min-w-0 flex-1 py-0.5">
          {/* The title and meta are the expander: one tap target instead of a chevron beside the ⋯
              menu. The button lies over them only, so the opened sources stay selectable below. */}
          <div className="relative">
            <p className={`text-[16px] font-medium leading-snug ${strong}`}>
              <Text value={itemTitle(item, t, day)} />
            </p>
            {sub}
            <div className="mt-0.5">
              <ItemMeta item={item} />
            </div>
            <button
              type="button"
              className="absolute -inset-x-2 -inset-y-1.5 rounded-kit-sm outline-none transition-colors active:bg-kit-fg/5 focus-visible:ring-2 focus-visible:ring-kit-ring"
              aria-expanded={open}
              aria-controls={open ? panel : undefined}
              aria-label={`${t("whereFrom")}: ${shortNote(itemTitle(item, t, day) ?? t("hidden"), 40)}`}
              onClick={() => setOpen(!open)}
            />
          </div>
          {extra ? <div className="mt-1 flex flex-col gap-1">{extra}</div> : null}
          <AnimatePresence initial={false}>
            {open ? (
              <motion.div
                key="origin"
                className="overflow-hidden"
                initial={{ height: 0, opacity: 0 }}
                animate={{ height: "auto", opacity: 1 }}
                exit={{ height: 0, opacity: 0 }}
                transition={{ duration: 0.18, ease: [0.23, 1, 0.32, 1] }}
              >
                <div className="pt-2">{origin}</div>
              </motion.div>
            ) : null}
          </AnimatePresence>
        </div>
        {item.kind === "note" ? <NoteActions note={item.note} /> : null}
      </li>
    )
  return (
    <li id={domId} tabIndex={domId ? -1 : undefined} className="hy-list__row flex-wrap items-start gap-x-3 gap-y-2" data-testid={item.kind}>
      <div className="hy-stack min-w-[11rem] flex-1 basis-0 gap-1.5">
        <p className="john-row__title">
          <Text value={itemTitle(item, t, day)} />
        </p>
        {sub}
        <ItemMeta item={item}>
          <button
            type="button"
            className="hy-btn hy-btn--ghost hy-btn--sm min-h-12 px-1 text-xs font-normal text-ink-muted lg:min-h-6"
            aria-expanded={open}
            aria-controls={open ? panel : undefined}
            onClick={() => setOpen(!open)}
          >
            <ChevronRight aria-hidden="true" className={`size-4 ${open ? "rotate-90" : ""}`} />
            {t("whereFrom")}
          </button>
        </ItemMeta>
        {extra}
        {open ? origin : null}
      </div>
      {item.kind === "note" ? <NoteActions note={item.note} /> : null}
    </li>
  )
}

/**
 * One section of the List. Each folds from its heading and stays folded across visits (DESKUX); a
 * search holds every section open, since a match inside a folded one would read as no match.
 */
function Panel(props: { id: string; title: string; count?: number; hint?: string; searching: boolean; children: ReactNode }) {
  const name = `memory.${props.id.replace(/^mem-/, "")}`
  if (useLayout() === "phone")
    return (
      <FoldSection name={name} title={props.title} count={props.count} forceOpen={props.searching}>
        {props.hint ? <p className={`-mt-1 px-1 text-[14px] ${muted}`}>{props.hint}</p> : null}
        <div className={`${card} [&>ul>li+li]:border-t [&>ul>li+li]:border-kit-border`} tabIndex={-1} data-forget-focus="">
          {props.children}
        </div>
      </FoldSection>
    )
  return (
    <FoldPanel name={name} id={props.id} title={props.title} count={props.count} hint={props.hint} forceOpen={props.searching} forgetFocus>
      {props.children}
    </FoldPanel>
  )
}

/** Everything the list and the search look at, per section. */
function sections(data: Memory, match: (text: string | null) => boolean, t: T) {
  return {
    about: data.notes.filter((n) => n.kind === "profile" && match(n.text)),
    remember: data.notes.filter((n) => n.kind !== "profile" && match(n.text)),
    people: data.digest.filter((d) => d.kind === "person" && (match(d.text) || match(d.about))),
    plans: data.digest.filter((d) => d.kind === "plan" && (match(d.text) || match(d.with_whom))),
    noted: data.digest.filter((d) => d.kind !== "person" && d.kind !== "plan" && match(d.text)),
    facts: data.facts.filter((f) => match(f.value) || match(f.subject) || match(predicateLabel(t, f.predicate))),
    skills: data.skills.filter((s) => match(s.name) || match(skillName(s.name))),
  }
}

/** The List view: the text equivalent of the map, and where every note can be kept or forgotten. */
function ListView(props: { data: Memory; match: (text: string | null) => boolean; now: number; searching: boolean }) {
  const { t, zone } = useI18n()
  const { data } = props
  const { about, remember, people, plans, noted, facts, skills } = sections(data, props.match, t)
  const capped = data.digest_total > data.digest.length
  const byId = new Map(data.digest.map((d) => [d.id, d]))
  const linkedOf = (line: MemoryDigest, kind: MemoryDigest["kind"]) => line.linked.flatMap((id) => byId.get(id) ?? []).filter((d) => d.kind === kind)
  // Plans recorded in the last 30 days are the current ones; older plans wait behind a button, and a
  // search opens them (a match in a closed list would look like no match).
  const cutoff = props.now - 30 * 86_400_000
  const recent = plans.filter((p) => new Date(p.recorded_at).getTime() >= cutoff)
  const earlier = plans.filter((p) => new Date(p.recorded_at).getTime() < cutoff)
  const [earlierOpen, setEarlierOpen] = useState(false)
  const showEarlier = earlierOpen || props.searching
  const earlierId = useId()
  // Opening a person's plan scrolls to it and moves the focus there (it may need to be unfolded first).
  const [goTo, setGoTo] = useState<string | null>(null)
  useEffect(() => {
    if (goTo === null) return
    const row = document.getElementById(`plan-${goTo}`)
    row?.scrollIntoView?.({ block: "center" })
    row?.focus()
    setGoTo(null)
  }, [goTo, showEarlier])
  const openPlan = (plan: MemoryDigest) => {
    if (earlier.some((p) => p.id === plan.id)) setEarlierOpen(true)
    setGoTo(plan.id)
  }
  const planRow = (p: MemoryDigest) => <ItemRow key={p.id} domId={`plan-${p.id}`} item={{ kind: "digest", line: p }} extra={<PlanPeople people={linkedOf(p, "person")} />} />
  return (
    <>
      {about.length > 0 ? (
        <Panel id="mem-about" title={t("aboutYou")} count={about.length} searching={props.searching}>
          <ul className="hy-list">
            {about.map((n) => (
              <ItemRow key={n.id} item={{ kind: "note", note: n }} />
            ))}
          </ul>
        </Panel>
      ) : null}
      {remember.length > 0 ? (
        <Panel id="mem-notes" title={t("thingsToRemember")} count={remember.length} searching={props.searching}>
          <ul className="hy-list">
            {remember.map((n) => (
              <ItemRow key={n.id} item={{ kind: "note", note: n }} />
            ))}
          </ul>
        </Panel>
      ) : null}
      {people.length > 0 ? (
        <Panel id="mem-people" title={t("peoplePanel")} count={people.length} searching={props.searching} hint={capped ? t("digestShown", { shown: data.digest.length, total: data.digest_total }) : t("peoplePanelHint")}>
          <ul className="hy-list">
            {people.map((p) => (
              <ItemRow key={p.id} item={{ kind: "digest", line: p }} sub={<PersonAbout line={p} />} extra={<PersonKnows line={p} plans={linkedOf(p, "plan")} onOpen={openPlan} />} />
            ))}
          </ul>
        </Panel>
      ) : null}
      {plans.length > 0 ? (
        <Panel id="mem-plans" title={t("plansPanel")} count={plans.length} hint={t("plansPanelHint")} searching={props.searching}>
          {recent.length > 0 ? (
            <>
              <p className="john-subhead px-4 pt-2">{t("plansRecent")}</p>
              <ul className="hy-list">{recent.map(planRow)}</ul>
            </>
          ) : null}
          {earlier.length > 0 ? (
            <>
              {props.searching ? <p className="john-subhead px-4 pt-2">{t("plansEarlier")}</p> : null}
              {props.searching ? null : (
                <button
                  type="button"
                  className="hy-btn hy-btn--ghost min-h-12 w-full justify-start px-4 text-left font-normal lg:min-h-9"
                  aria-expanded={showEarlier}
                  aria-controls={showEarlier ? earlierId : undefined}
                  onClick={() => setEarlierOpen(!earlierOpen)}
                >
                  <ChevronRight aria-hidden="true" className={`size-4 ${showEarlier ? "rotate-90" : ""}`} />
                  {showEarlier ? t("hideEarlier") : (earlier.length === 1 ? t("showEarlierPlanOne") : t("showEarlierPlans", { n: earlier.length }))}
                </button>
              )}
              {showEarlier ? (
                <ul id={earlierId} className="hy-list">
                  {earlier.map(planRow)}
                </ul>
              ) : null}
            </>
          ) : null}
        </Panel>
      ) : null}
      {noted.length > 0 ? (
        <Panel id="mem-noted" title={t("otherNoted")} count={noted.length} searching={props.searching}>
          <ul className="hy-list">
            {noted.map((d) => (
              <ItemRow key={d.id} item={{ kind: "digest", line: d }} />
            ))}
          </ul>
        </Panel>
      ) : null}
      {facts.length > 0 ? (
        <Panel id="mem-facts" title={t("factsJohnKeeps")} count={facts.length} searching={props.searching}>
          <ul className="hy-list">
            {facts.map((f) => (
              <ItemRow key={f.id} item={{ kind: "fact", fact: f }} />
            ))}
          </ul>
        </Panel>
      ) : null}
      {skills.length > 0 ? (
        <Panel id="mem-skills" title={t("skillsLearned")} count={skills.length} hint={t("skillReadOnly")} searching={props.searching}>
          <ul className="hy-list">
            {skills.map((s) => (
              <li key={s.name} className="hy-list__row items-center">
                <div className="hy-list__body">
                  <p className="text-sm text-ink" id={`skill-${s.name}`}>
                    {skillName(s.name)}
                  </p>
                  <p className="hy-meta hy-num">
                    {s.learned_at ? t("learned", { when: formatInstant(s.learned_at, zone) }) : null}
                  </p>
                </div>
                <span className="hy-meta min-w-8 whitespace-nowrap text-right">{s.state === "on" ? t("skillOn") : s.state === "off" ? t("skillOff") : s.state}</span>
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}
    </>
  )
}

/** What the map's selected node is: the person or plan, who or what it links to (each one press
 * away), and where it came from. */
function NodeDetail({ node, data, linked, onPick }: { node: MapNode | null; data: Memory; linked: MapNode[]; onPick: (id: string) => void }) {
  const { t } = useI18n()
  const day = useDay()
  // A pick from this rail replaces the button that was pressed: the focus moves to what it opened,
  // not to the page body.
  const pane = useRef<HTMLElement>(null)
  const moveFocus = useRef(false)
  const pick = (id: string) => {
    moveFocus.current = true
    onPick(id)
  }
  useEffect(() => {
    if (moveFocus.current && pane.current) pane.current.focus()
    moveFocus.current = false
  }, [node?.id])
  // Nothing picked yet: the panel is never empty, it shows the counts.
  if (node === null) return <MemorySummary data={data} map />
  const item: Item = { kind: "digest", line: node.digest }
  return (
    <section ref={pane} tabIndex={-1} className="jc-pane hy-stack gap-4 john-sheet-in" aria-label={node.label} data-testid="memory-node">
      <div className="hy-stack gap-2">
        <p className="john-subhead">{node.kind === "person" ? t("peoplePanel") : t("plansPanel")}</p>
        <p className="john-detail-title">
          <Text value={itemTitle(item, t, day)} />
        </p>
      </div>
      <ItemMeta item={item} />
      {node.digest.about ? (
        <p className="hy-secondary">
          <Text value={node.digest.about} />
        </p>
      ) : node.kind === "person" && !specific(node.digest) && linked.length === 0 ? (
        <p className="hy-meta">{t("personUnknown")}</p>
      ) : null}
      {linked.length > 0 ? (
        <div className="hy-stack gap-1">
          <p className="john-subhead">{t("mapLinkedTo")}</p>
          <ul className="hy-stack gap-1" data-testid="node-links">
            {linked.map((n) => (
              <li key={n.id}>
                <button type="button" className="hy-btn hy-btn--ghost min-h-12 w-full justify-start px-2 text-left font-normal lg:min-h-9" onClick={() => pick(n.id)}>
                  <span className="truncate">
                    <Text value={n.label} />
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className="hy-stack gap-2">
        <p className="john-subhead">{t("whereFrom")}</p>
        <Origins sources={sourcesOf(item)} owner={false} />
      </div>
      <ItemFacts item={item} />
    </section>
  )
}

/**
 * What John keeps, in counts that add up: notes split by the one stored bit (kept by you or managed
 * by John), then chat lines, facts and skills. Beside the map it also says how to use the keys.
 */
function MemorySummary({ data, map = false }: { data: Memory; map?: boolean }) {
  const { t } = useI18n()
  const kept = data.notes.filter((n) => n.source === "owner").length
  return (
    <section className="jc-pane hy-stack gap-3" aria-label={t("sumTitle")} data-testid="memory-summary">
      <p className="john-subhead">{t("sumTitle")}</p>
      <dl className="hy-kv">
        <dt>{t("sumNotes")}</dt>
        <dd className="hy-num">{data.notes.length}</dd>
        <dt className="pl-3">{t("kept")}</dt>
        <dd className="hy-num">{kept}</dd>
        <dt className="pl-3">{t("sumManaged")}</dt>
        <dd className="hy-num">{data.notes.length - kept}</dd>
        <dt>{t("sumDigest")}</dt>
        <dd className="hy-num">{data.digest_total}</dd>
        <dt>{t("sumFacts")}</dt>
        <dd className="hy-num">{data.facts.length}</dd>
        <dt>{t("sumSkills")}</dt>
        <dd className="hy-num">{data.skills.length}</dd>
      </dl>
      {map ? <p className="hy-meta">{t("mapKeys")}</p> : null}
    </section>
  )
}

type View = "map" | "list" | "timeline"

function MemoryBody({ data: all }: { data: Memory }) {
  const { t } = useI18n()
  // Calendar facts are Today's: here they would flood "Facts John keeps".
  const data = useMemo(() => ({ ...all, facts: all.facts.filter((f) => !f.predicate.startsWith("calendar.")) }), [all])
  const layout = useLayout()
  const inspector = useHasInspector()
  const now = useNow(60_000).getTime()
  // The list answers "what does John know?" fastest; the map is there for browsing the links.
  const [view, setView] = useState<View>("list")
  const [picked, setPicked] = useState<string | null>(null)
  const { nodes, edges } = useMemo(() => layoutMemory(data, t), [data, t])
  const pickedNode = nodes.find((n) => n.id === picked) ?? null
  // The other end of every line this node has, whichever end it is.
  const linked = edges.flatMap((e) => (e.from === picked ? [e.to] : e.to === picked ? [e.from] : [])).flatMap((id) => nodes.filter((n) => n.id === id))
  const [query, setQuery] = useState("")
  const needle = query.trim().toLowerCase()
  const match = (text: string | null) => needle === "" || (text ?? "").toLowerCase().includes(needle)
  const nothing = Object.values(sections(data, match, t)).every((list) => list.length === 0)
  const note = "memory-actions-note"
  const actions = useActions()
  const chat = useChat()
  const detail = <NodeDetail node={pickedNode} data={data} linked={linked} onPick={setPicked} />
  // A phone is too narrow for the ring: there is no Map there, and a map picked on a wider window
  // shows the list once the window narrows.
  const mapFits = layout !== "phone"
  const shown: View = view === "map" && !mapFits ? "list" : view
  const phone = layout === "phone"
  const tell = () => {
    chat.requestFocus()
    navigate(hrefFor("chat"))
  }
  const waiting = actions.lan ? (
    <Waiting feature="lan" />
  ) : actions.waiting && data.notes[0] ? (
    <Waiting feature="memory" command={command.memoryForget(data.notes[0].id)} id={note} />
  ) : null

  if (phone)
    return (
      <Page title={t("memoryTitle")} subtitle={t("subMemory")}>
        <div className="flex flex-col gap-3">
          <SearchField id="memory-search" label={t("memorySearch")} placeholder={t("memorySearchHint")} value={query} onChange={setQuery} />
          <Segmented
            label={t("memView")}
            value={shown}
            onChange={setView}
            options={[
              { value: "list" as const, label: t("memViewList"), icon: List },
              { value: "timeline" as const, label: t("memViewTimeline"), icon: GanttChart },
            ]}
          />
        </div>
        <KitList>
          <Row icon={MessageCircle} title={t("tellJohn")} onClick={tell} />
        </KitList>
        {nothing && needle !== "" ? (
          <Empty icon={Search} title={t("noResultsTitle", { q: query.trim() })} body={t("noResultsBody")}>
            <button type="button" className={btn.secondary} onClick={() => setQuery("")}>
              {t("clearSearch")}
            </button>
          </Empty>
        ) : null}
        {shown === "timeline" ? (
          <div className={`${card} overflow-hidden p-2`}>
            <MemoryTimeline data={data} now={now} needle={needle} narrow />
          </div>
        ) : (
          <ListView data={data} match={match} now={now} searching={needle !== ""} />
        )}
        {waiting}
      </Page>
    )
  return (
    <>
      <div className="hy-stack gap-2.5">
        <div className="flex flex-wrap items-end gap-2">
          <div className="hy-stack min-w-0 flex-1 basis-60 gap-1">
            <label className="john-subhead" htmlFor="memory-search">
              {t("memorySearch")}
            </label>
            <div className="hy-search">
              <Search aria-hidden="true" />
              <input
                id="memory-search"
                className="hy-input h-11 w-full md:h-9"
                type="search"
                placeholder={t("memorySearchHint")}
                autoComplete="off"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </div>
          </div>
          <SegmentedControl
            label={t("memView")}
            onChange={setView}
            value={shown}
            options={[
              { value: "list" as const, label: t("memViewList"), icon: List },
              ...(mapFits ? [{ value: "map" as const, label: t("memViewMap"), icon: Network }] : []),
              { value: "timeline" as const, label: t("memViewTimeline"), icon: GanttChart },
            ]}
          />
          {/* On the search row, not a row of its own: one line of controls above the sections. */}
          <button type="button" className="hy-btn min-h-12 md:min-h-9" onClick={tell}>
            <MessageCircle aria-hidden="true" />
            {t("tellJohn")}
          </button>
        </div>
        {waiting}
      </div>

      {nothing && needle !== "" ? (
        <EmptyState icon={Search} title={t("noResultsTitle", { q: query.trim() })} body={t("noResultsBody")}>
          <button type="button" className="hy-btn min-h-12 lg:min-h-9" onClick={() => setQuery("")}>
            {t("clearSearch")}
          </button>
        </EmptyState>
      ) : null}

      {shown === "list" ? <ListView data={data} match={match} now={now} searching={needle !== ""} /> : null}
      {shown === "map" ? (
        <div className="hy-stack gap-2">
          <MemoryMap data={data} needle={needle} selected={picked} onSelect={(node) => setPicked(node.id)} />
          <div className="jc-map-legend">
            <span>
              <span className="inline-block h-px w-5 bg-[var(--line-strong)]" aria-hidden="true" />
              {t("mapLink")}
            </span>
          </div>
          {inspector ? <InspectorSlot>{detail}</InspectorSlot> : <div className="hy-glass hy-glass--card">{detail}</div>}
        </div>
      ) : null}
      {shown === "timeline" ? <MemoryTimeline data={data} now={now} needle={needle} /> : null}
      {shown !== "map" && inspector ? (
        <InspectorSlot>
          <MemorySummary data={data} />
        </InspectorSlot>
      ) : null}
    </>
  )
}

export function MemoryScreen() {
  const { t } = useI18n()
  const chat = useChat()
  const resource = useResource<Memory>("/memory")
  return (
    <DataView
      resource={resource}
      isEmpty={(d) => d.notes.length + d.digest.length + d.skills.length + d.facts.length === 0}
      empty={
        <EmptyState icon={Brain} title={t("memoryEmptyTitle")} body={t("memoryEmptyBody")}>
          <button
            type="button"
            className="hy-btn min-h-12 lg:min-h-9"
            onClick={() => {
              chat.requestFocus()
              navigate(hrefFor("chat"))
            }}
          >
            <MessageCircle aria-hidden="true" />
            {t("tellJohn")}
          </button>
        </EmptyState>
      }
    >
      {(data) => <MemoryBody data={readableNotes(data, t)} />}
    </DataView>
  )
}
