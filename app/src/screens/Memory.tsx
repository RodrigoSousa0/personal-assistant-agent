import { Brain, Ellipsis, GanttChart, List, MessageCircle, Network, Pin, Search } from "lucide-react"
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from "react"
import type { Memory, MemoryNote } from "@/api/types"
import { command } from "@/api/harness"
import { useResource } from "@/api/useResource"
import { layoutMemory, MemoryMap, newestNotes, type MapNode } from "@/components/MemoryMap"
import { MemoryTimeline } from "@/components/MemoryTimeline"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, EmptyState, SectionTitle, SegmentedControl, Switch, Text } from "@/components/ui"
import { useI18n } from "@/i18n"
import { formatInstant } from "@/lib/format"
import { skillName } from "@/lib/labels"
import { InspectorSlot, useHasInspector } from "@/lib/inspector"
import { useLayout } from "@/lib/layout"
import { hrefFor, navigate } from "@/lib/route"
import { useNow } from "@/lib/useNow"
import { useActions } from "@/state/actions"
import { useChat } from "@/state/chat"

const small = "hy-btn hy-btn--sm min-h-12 min-w-12 md:min-h-8 md:min-w-0"
const square = "hy-btn hy-btn--ghost hy-btn--icon hy-btn--sm size-12 md:size-8"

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
function ForgetAsk(props: { note: string | null; onForget: () => void; onCancel: () => void; disabled: boolean }) {
  const { t } = useI18n()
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
  return (
    <div
      className="hy-stack w-full gap-2 rounded-lg border border-[color-mix(in_srgb,var(--danger)_30%,transparent)] bg-[color-mix(in_srgb,var(--danger)_6%,var(--surface))] p-3"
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

/** Pin or Unpin as an icon toggle with its tooltip, and Forget behind its question. The same
 * handlers serve a list row and the map's inspector. */
function NoteActions({ note, labelled = false }: { note: MemoryNote; labelled?: boolean }) {
  const { t } = useI18n()
  const actions = useActions()
  const [asking, setAsking] = useState(false)
  const forgetRef = useRef<HTMLButtonElement>(null)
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
        onForget={() => {
          setAsking(false)
          void actions.run(command.memoryForget(note.id))
        }}
      />
    )
  }
  const pinLabel = note.pinned ? t("unpin") : t("pin")
  const togglePin = () => void actions.run(note.pinned ? command.memoryUnpin(note.id) : command.memoryPin(note.id))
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
 * The row's one "⋯" menu: Pin or Unpin and Forget…, in words. It follows the menu-button pattern:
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
        className={square}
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
          className="hy-glass hy-menu absolute right-0 top-full z-20 mt-1 rounded-[10px]"
          onKeyDown={onMenuKey}
        >
          <button type="button" role="menuitem" tabIndex={-1} className="hy-menu__item min-h-12 rounded-[6px] md:min-h-9" onClick={() => choose(props.onPin)}>
            {props.pinLabel}
          </button>
          <button
            type="button"
            role="menuitem"
            tabIndex={-1}
            className="hy-menu__item hy-menu__item--danger min-h-12 rounded-[6px] md:min-h-9"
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
  return <Badge tone={note.source === "owner" ? "accent" : "info"}>{note.source === "owner" ? t("youSaid") : t("johnNoted")}</Badge>
}

function NoteRow({ note }: { note: MemoryNote }) {
  const { t, language, zone } = useI18n()
  return (
    <li className="hy-list__row flex-wrap items-start gap-x-3 gap-y-2" data-testid="note">
      <div className="hy-stack min-w-[11rem] flex-1 basis-0 gap-1.5">
        <p className="john-row__title">
          <Text value={note.text} />
        </p>
        <p className="jc-facts">
          <Provenance note={note} />
          <span className="hy-num">
            {note.last_used_at ? t("lastUsed", { when: formatInstant(note.last_used_at, zone, language) }) : t("neverUsed")}
          </span>
          {note.pinned ? (
            <span className="inline-flex items-center gap-1 text-warning">
              <Pin aria-hidden="true" className="size-3.5" />
              {t("pinned")}
            </span>
          ) : null}
        </p>
      </div>
      <NoteActions note={note} />
    </li>
  )
}

function Panel(props: { id: string; title: string; count?: number; hint?: string; children: ReactNode }) {
  return (
    <section className="hy-glass hy-glass--card john-panel" aria-labelledby={props.id}>
      <div className="jc-panel-head flex-wrap">
        <SectionTitle id={props.id} count={props.count}>
          {props.title}
        </SectionTitle>
        {props.hint ? <p className="hy-meta">{props.hint}</p> : null}
      </div>
      {props.children}
    </section>
  )
}

/** The List view: the text equivalent of the map, and where every note can be pinned or forgotten. */
function ListView(props: { data: Memory; match: (text: string | null) => boolean }) {
  const { t, language, zone } = useI18n()
  const { data, match } = props
  const about = data.notes.filter((n) => n.kind === "profile" && match(n.text))
  const remember = data.notes.filter((n) => n.kind !== "profile" && match(n.text))
  const skills = data.skills.filter((s) => match(s.name) || match(skillName(s.name)))
  const facts = data.facts.filter((f) => match(f.label))
  return (
    <>
      {about.length > 0 ? (
        <Panel id="mem-about" title={t("aboutYou")}>
          <ul className="hy-list">
            {about.map((n) => (
              <NoteRow key={n.id} note={n} />
            ))}
          </ul>
        </Panel>
      ) : null}
      {remember.length > 0 ? (
        <Panel id="mem-notes" title={t("thingsToRemember")}>
          <ul className="hy-list">
            {remember.map((n) => (
              <NoteRow key={n.id} note={n} />
            ))}
          </ul>
        </Panel>
      ) : null}
      {skills.length > 0 ? (
        <Panel id="mem-skills" title={t("skillsLearned")} hint={t("skillReadOnly")}>
          <ul className="hy-list">
            {skills.map((s) => (
              <li key={s.name} className="hy-list__row items-center">
                <div className="hy-list__body">
                  <p className="text-sm text-ink" id={`skill-${s.name}`}>
                    {skillName(s.name)}
                  </p>
                  <p className="hy-meta hy-num">
                    {s.learned_at ? t("learned", { when: formatInstant(s.learned_at, zone, language) }) : null}
                  </p>
                </div>
                <span className="hy-meta w-8 text-right">{s.state === "on" ? t("skillOn") : s.state === "off" ? t("skillOff") : s.state}</span>
                <Switch checked={s.state === "on"} labelledBy={`skill-${s.name}`} disabled />
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}
      {facts.length > 0 ? (
        <Panel id="mem-facts" title={t("alsoRemembered")}>
          <dl className="hy-kv border-t border-line px-4">
            {facts.map((f) => (
              <div key={f.label} className="contents">
                <dt>{f.label}</dt>
                <dd className="hy-num">{f.count === 1 ? t("factCountOne") : t("factCount", { n: f.count })}</dd>
              </div>
            ))}
          </dl>
        </Panel>
      ) : null}
    </>
  )
}

/** What the map's selected point is: its provenance, its dates and, for a note, Pin and Forget. */
function NodeDetail({ node, data, onPick }: { node: MapNode | null; data: Memory; onPick: (id: string) => void }) {
  const { t, language, zone } = useI18n()
  // Nothing picked yet: the panel is never empty, it shows the counts and the newest notes.
  if (node === null) return <MemorySummary data={data} onPick={onPick} />
  const note = node.note ? data.notes.find((n) => n.id === node.note?.id) ?? node.note : null
  return (
    <section className="jc-pane hy-stack gap-4 john-sheet-in" aria-label={node.label} data-testid="memory-node">
      <div className="hy-stack gap-2">
        <p className="john-subhead">
          {node.kind === "note"
            ? note?.kind === "profile"
              ? t("aboutYou")
              : t("thingsToRemember")
            : node.kind === "skill"
              ? t("mapSkills")
              : node.kind === "fact"
                ? t("mapFacts")
                : node.label}
        </p>
        <p className="john-detail-title">
          <Text value={note ? note.text : node.label} />
        </p>
      </div>
      {note ? (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Provenance note={note} />
            {note.pinned ? <Badge tone="warning">{t("pinned")}</Badge> : null}
          </div>
          <dl className="hy-kv">
            <dt>{t("tlLearned")}</dt>
            <dd className="hy-num">{formatInstant(note.created_at, zone, language)}</dd>
            <dt>{t("tlUsed")}</dt>
            <dd className="hy-num">{note.last_used_at ? formatInstant(note.last_used_at, zone, language) : t("neverUsed")}</dd>
          </dl>
          <NoteActions note={note} labelled />
        </>
      ) : node.kind === "skill" ? (
        <dl className="hy-kv">
          <dt>{t("status")}</dt>
          <dd>{node.on ? t("skillOn") : t("skillOff")}</dd>
          <dt>{t("tlLearned")}</dt>
          <dd className="hy-num">{node.learnedAt ? formatInstant(node.learnedAt, zone, language) : "—"}</dd>
        </dl>
      ) : node.kind === "fact" ? (
        <p className="hy-secondary">{t("mapFactCount", { n: node.count ?? 0 })}</p>
      ) : node.count !== undefined ? (
        <p className="hy-secondary hy-num">{node.count}</p>
      ) : (
        <p className="hy-secondary">{t("mapSummary", { notes: data.notes.length, facts: data.facts.length, skills: data.skills.length })}</p>
      )}
    </section>
  )
}

/**
 * What John keeps, in plain counts by where it came from (facts and skills live under Advanced and
 * the List). Beside the map it also lists the newest notes, each one press from its detail.
 */
function MemorySummary({ data, onPick }: { data: Memory; onPick?: (id: string) => void }) {
  const { t } = useI18n()
  const owned = data.notes.filter((n) => n.source === "owner").length
  return (
    <section className="jc-pane hy-stack gap-3" aria-label={t("sumTitle")} data-testid="memory-summary">
      <p className="john-subhead">{t("sumTitle")}</p>
      <dl className="hy-kv">
        <dt>{t("sumNotes")}</dt>
        <dd className="hy-num">{data.notes.length}</dd>
        <dt>{t("mapToldJohn")}</dt>
        <dd className="hy-num">{owned}</dd>
        <dt>{t("mapNoticed")}</dt>
        <dd className="hy-num">{data.notes.length - owned}</dd>
        <dt>{t("sumPinned")}</dt>
        <dd className="hy-num">{data.notes.filter((n) => n.pinned).length}</dd>
      </dl>
      {data.conversation_turns > 0 ? <p className="hy-meta">{t("mapNoticedCount", { n: data.conversation_turns })}</p> : null}
      {onPick ? (
        <>
          <p className="john-subhead" id="memory-newest">
            {t("mapNewest")}
          </p>
          <ul className="hy-stack gap-1" aria-labelledby="memory-newest">
            {newestNotes(data.notes).map((n) => (
              <li key={n.id}>
                <button type="button" className="hy-btn hy-btn--ghost min-h-12 w-full justify-start px-2 text-left font-normal md:min-h-9" onClick={() => onPick(`note-${n.id}`)}>
                  <span className="truncate">
                    <Text value={n.text} />
                  </span>
                </button>
              </li>
            ))}
          </ul>
          <p className="hy-meta">{t("mapKeys")}</p>
        </>
      ) : null}
    </section>
  )
}

type View = "map" | "list" | "timeline"

function MemoryBody({ data }: { data: Memory }) {
  const { t } = useI18n()
  const layout = useLayout()
  const inspector = useHasInspector()
  const now = useNow(60_000).getTime()
  // The map is the overview on a desktop; a phone starts with the list, which reads better narrow.
  // The list answers "what does John know?" fastest; the map is there for browsing connections.
  const [view, setView] = useState<View>("list")
  const [picked, setPicked] = useState<string | null>(null)
  const nodes = useMemo(() => layoutMemory(data, t).nodes, [data, t])
  const pickedNode = nodes.find((n) => n.id === picked) ?? null
  const [query, setQuery] = useState("")
  const needle = query.trim().toLowerCase()
  const match = (text: string | null) => needle === "" || (text ?? "").toLowerCase().includes(needle)
  const nothing =
    data.notes.filter((n) => match(n.text)).length + data.skills.filter((s) => match(s.name)).length + data.facts.filter((f) => match(f.label)).length === 0
  const note = "memory-actions-note"
  const actions = useActions()
  const chat = useChat()
  const detail = <NodeDetail node={pickedNode} data={data} onPick={setPicked} />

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
                className="hy-input h-12 w-full md:h-9"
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
            value={view}
            onChange={setView}
            options={[
              { value: "list", label: t("memViewList"), icon: List },
              { value: "map", label: t("memViewMap"), icon: Network },
              { value: "timeline", label: t("memViewTimeline"), icon: GanttChart },
            ]}
          />
        </div>
        <div className="flex flex-wrap items-center justify-end gap-x-4 gap-y-2">
          <button
            type="button"
            className="hy-btn hy-btn--sm min-h-12 md:min-h-8"
            onClick={() => {
              chat.requestFocus()
              navigate(hrefFor("chat"))
            }}
          >
            <MessageCircle aria-hidden="true" />
            {t("tellJohn")}
          </button>
        </div>
        {actions.lan ? (
          <Waiting feature="lan" />
        ) : actions.waiting && data.notes[0] ? (
          <Waiting feature="memory" command={command.memoryForget(data.notes[0].id)} id={note} />
        ) : null}
      </div>

      {nothing && needle !== "" ? (
        <EmptyState icon={Search} title={t("noResultsTitle", { q: query.trim() })} body={t("noResultsBody")}>
          <button type="button" className="hy-btn min-h-12 md:min-h-9" onClick={() => setQuery("")}>
            {t("clearSearch")}
          </button>
        </EmptyState>
      ) : null}

      {view === "list" ? <ListView data={data} match={match} /> : null}
      {view === "map" ? (
        <div className="hy-stack gap-2">
          <MemoryMap data={data} needle={needle} selected={picked} onSelect={(node) => setPicked(node.id)} />
          <div className="jc-map-legend">
            <span>
              <i style={{ background: "var(--ink)" }} aria-hidden="true" />
              {t("youSaid")}
            </span>
            <span>
              <i aria-hidden="true" />
              {t("johnNoted")}
            </span>
            <span>
              <i style={{ borderColor: "var(--warning)", background: "var(--warning)", width: 6, height: 6 }} aria-hidden="true" />
              {t("pinned")}
            </span>
          </div>
          {inspector ? <InspectorSlot>{detail}</InspectorSlot> : <div className="hy-glass hy-glass--card">{detail}</div>}
        </div>
      ) : null}
      {view === "timeline" ? <MemoryTimeline data={data} now={now} needle={needle} narrow={layout === "phone"} /> : null}
      {view !== "map" && inspector ? (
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
      isEmpty={(d) => d.notes.length + d.skills.length + d.facts.length === 0}
      empty={
        <EmptyState icon={Brain} title={t("memoryEmptyTitle")} body={t("memoryEmptyBody")}>
          <button
            type="button"
            className="hy-btn min-h-12 md:min-h-9"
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
      {(data) => <MemoryBody data={data} />}
    </DataView>
  )
}
