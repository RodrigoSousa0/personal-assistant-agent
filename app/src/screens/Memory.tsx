import { Brain, GanttChart, List, MessageCircle, Network, Pin, PinOff, Search, Trash2 } from "lucide-react"
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react"
import type { Memory, MemoryNote } from "@/api/types"
import { command } from "@/api/harness"
import { useResource } from "@/api/useResource"
import { MemoryMap, type MapNode } from "@/components/MemoryMap"
import { MemoryTimeline } from "@/components/MemoryTimeline"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, EmptyState, SectionTitle, SegmentedControl, Switch, Text, Tip } from "@/components/ui"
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
  const note = props.note ?? ""
  // By code point, so an emoji is never cut in half.
  const chars = Array.from(note)
  const short = chars.length > 60 ? `${chars.slice(0, 59).join("").trimEnd()}…` : note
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
  if (labelled) {
    // In the inspector there is room for words: the same two controls, with their labels shown.
    return (
      <div className="hy-row gap-2">
        <button
          type="button"
          className={small}
          disabled={disabled}
          onClick={() => void actions.run(note.pinned ? command.memoryUnpin(note.id) : command.memoryPin(note.id))}
        >
          {note.pinned ? <PinOff aria-hidden="true" /> : <Pin aria-hidden="true" />}
          {pinLabel}
        </button>
        <button ref={forgetRef} type="button" className={`${small} hy-btn--danger`} disabled={disabled} onClick={() => setAsking(true)}>
          <Trash2 aria-hidden="true" />
          {t("forget")}
        </button>
      </div>
    )
  }
  return (
    <div className="hy-row flex-nowrap gap-1">
      <Tip label={pinLabel}>
        <button
          type="button"
          className={square}
          disabled={disabled}
          aria-label={pinLabel}
          onClick={() => void actions.run(note.pinned ? command.memoryUnpin(note.id) : command.memoryPin(note.id))}
        >
          {note.pinned ? <PinOff aria-hidden="true" /> : <Pin aria-hidden="true" />}
        </button>
      </Tip>
      <Tip label={t("forget")} align="end">
        <button ref={forgetRef} type="button" className={square} disabled={disabled} aria-label={t("forget")} onClick={() => setAsking(true)}>
          <Trash2 aria-hidden="true" />
        </button>
      </Tip>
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
function NodeDetail({ node, data }: { node: MapNode | null; data: Memory }) {
  const { t, language, zone } = useI18n()
  if (node === null) {
    return (
      <div className="hy-stack gap-3 p-5" data-testid="memory-pick">
        <span className="hy-empty__icon" aria-hidden="true">
          <Network />
        </span>
        <p className="hy-secondary max-w-[40ch]">{t("mapPick")}</p>
        <p className="hy-meta">{t("mapKeys")}</p>
      </div>
    )
  }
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
      ) : node.id === "origin-derived" ? (
        <p className="hy-secondary">{t("mapNoticedCount", { n: node.count ?? 0 })}</p>
      ) : node.count !== undefined ? (
        <p className="hy-secondary hy-num">{node.count}</p>
      ) : (
        <p className="hy-secondary">{t("mapSummary", { notes: data.notes.length, facts: data.facts.length, skills: data.skills.length })}</p>
      )}
    </section>
  )
}

/** The inspector beside the List and the Timeline: what John keeps, in numbers, by where it came from. */
function MemorySummary({ data }: { data: Memory }) {
  const { t } = useI18n()
  const owned = data.notes.filter((n) => n.source === "owner").length
  return (
    <section className="jc-pane hy-stack gap-3" aria-label={t("sumTitle")} data-testid="memory-summary">
      <p className="john-subhead">{t("sumTitle")}</p>
      <dl className="hy-kv">
        <dt>{t("sumNotes")}</dt>
        <dd className="hy-num">{data.notes.length}</dd>
        <dt>{t("sumFromYou")}</dt>
        <dd className="hy-num">{owned}</dd>
        <dt>{t("sumNoticed")}</dt>
        <dd className="hy-num">{data.notes.length - owned}</dd>
        <dt>{t("sumPinned")}</dt>
        <dd className="hy-num">{data.notes.filter((n) => n.pinned).length}</dd>
        <dt>{t("sumFacts")}</dt>
        <dd className="hy-num">{data.facts.reduce((sum, f) => sum + f.count, 0)}</dd>
        <dt>{t("sumSkills")}</dt>
        <dd className="hy-num">
          {data.skills.filter((s) => s.state === "on").length}/{data.skills.length}
        </dd>
      </dl>
      <p className="hy-meta">{t("mapPick")}</p>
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
  const [picked, setPicked] = useState<MapNode | null>(null)
  const [query, setQuery] = useState("")
  const needle = query.trim().toLowerCase()
  const match = (text: string | null) => needle === "" || (text ?? "").toLowerCase().includes(needle)
  const nothing =
    data.notes.filter((n) => match(n.text)).length + data.skills.filter((s) => match(s.name)).length + data.facts.filter((f) => match(f.label)).length === 0
  const note = "memory-actions-note"
  const actions = useActions()
  const chat = useChat()
  const detail = <NodeDetail node={picked} data={data} />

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
          <MemoryMap data={data} now={now} needle={needle} selected={picked?.id ?? null} onSelect={setPicked} />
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
            <span>
              <i style={{ borderColor: "var(--info)", background: "var(--info)" }} aria-hidden="true" />
              {t("mapFacts")}
            </span>
            <span>
              <i style={{ borderColor: "var(--positive)", background: "var(--positive)" }} aria-hidden="true" />
              {t("mapSkills")}
            </span>
            <span>{t("mapRecent")}</span>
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
