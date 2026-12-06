import { useMemo, useRef, useState, type KeyboardEvent } from "react"
import type { Memory, MemoryNote } from "@/api/types"
import { useI18n, type T } from "@/i18n"
import { skillName } from "@/lib/labels"

// The memory map: a deterministic radial layout in SVG, built only from what `/memory` returns.
// "You" in the centre, four hubs on the first ring, every note, fact group and skill a leaf on the
// outer ring, and two origin nodes that show where the notes came from. No link is invented: a note
// links to its hub (its kind) and to its origin (its source); a fact group and a skill to their hub.

export type MapNodeKind = "you" | "hub" | "origin" | "note" | "fact" | "skill"

export interface MapNode {
  id: string
  kind: MapNodeKind
  label: string
  x: number
  y: number
  /** For notes: the note itself, so the inspector can act on it. */
  note?: MemoryNote
  source?: "owner" | "derived"
  pinned?: boolean
  on?: boolean
  count?: number
  learnedAt?: string | null
  /** 0.35 to 1: brighter when used recently. */
  glow: number
  /** The text the search matches. */
  text: string
}

export interface MapEdge {
  id: string
  from: string
  to: string
  origin: boolean
}

const R1 = 112
const R2 = 222
const DAY = 86_400_000

/** How bright a note is by its last use: recent ones bright, old and unused ones faded. */
export function recency(lastUsed: string | null, now: number): number {
  if (lastUsed === null) return 0.4
  const age = now - new Date(lastUsed).getTime()
  if (Number.isNaN(age)) return 0.4
  if (age < 7 * DAY) return 1
  if (age < 30 * DAY) return 0.75
  return 0.55
}

const short = (text: string, n = 24) => (text.length > n ? `${text.slice(0, n - 1).trimEnd()}…` : text)

/** The layout, as plain data so a test can pin it: same input, same picture. */
export function layoutMemory(data: Memory, t: T, now: number): { nodes: MapNode[]; edges: MapEdge[] } {
  const about = data.notes.filter((n) => n.kind === "profile")
  const remember = data.notes.filter((n) => n.kind !== "profile")
  const groups: { hub: MapNode; leaves: Omit<MapNode, "x" | "y">[] }[] = [
    {
      hub: { id: "hub-about", kind: "hub", label: t("aboutYou"), x: 0, y: 0, glow: 1, text: t("aboutYou"), count: about.length },
      leaves: about.map((note) => noteLeaf(note, t, now)),
    },
    {
      hub: { id: "hub-remember", kind: "hub", label: t("thingsToRemember"), x: 0, y: 0, glow: 1, text: t("thingsToRemember"), count: remember.length },
      leaves: remember.map((note) => noteLeaf(note, t, now)),
    },
    {
      hub: { id: "hub-facts", kind: "hub", label: t("mapFacts"), x: 0, y: 0, glow: 1, text: t("mapFacts"), count: data.facts.length },
      leaves: data.facts.map((fact, i) => ({ id: `fact-${i}`, kind: "fact" as const, label: fact.label, count: fact.count, glow: 0.85, text: fact.label })),
    },
    {
      hub: { id: "hub-skills", kind: "hub", label: t("mapSkills"), x: 0, y: 0, glow: 1, text: t("mapSkills"), count: data.skills.length },
      leaves: data.skills.map((skill) => ({
        id: `skill-${skill.name}`,
        kind: "skill" as const,
        label: skillName(skill.name),
        on: skill.state === "on",
        learnedAt: skill.learned_at,
        glow: skill.state === "on" ? 1 : 0.55,
        text: skill.name,
      })),
    },
  ]
  // Each hub gets a share of the ring by its number of leaves (at least one slot, so an empty hub
  // still has room), starting at the top and going clockwise.
  const slots = groups.map((g) => Math.max(1, g.leaves.length))
  const total = slots.reduce((a, b) => a + b, 0)
  const nodes: MapNode[] = [{ id: "you", kind: "you", label: t("mapYou"), x: 0, y: 0, glow: 1, text: t("mapYou") }]
  const edges: MapEdge[] = []
  let start = -Math.PI / 2 - Math.PI / total
  groups.forEach((group, gi) => {
    const span = (slots[gi]! / total) * Math.PI * 2
    const mid = start + span / 2
    nodes.push({ ...group.hub, x: Math.cos(mid) * R1, y: Math.sin(mid) * R1 })
    edges.push({ id: `you-${group.hub.id}`, from: "you", to: group.hub.id, origin: false })
    group.leaves.forEach((leaf, li) => {
      const angle = start + ((li + 0.5) / slots[gi]!) * span
      nodes.push({ ...leaf, x: Math.cos(angle) * R2, y: Math.sin(angle) * R2 })
      edges.push({ id: `${group.hub.id}-${leaf.id}`, from: group.hub.id, to: leaf.id, origin: false })
    })
    start += span
  })
  // Provenance: the owner's notes and the notes John derived, each from its own origin node.
  const owned = data.notes.filter((n) => n.source === "owner")
  const derived = data.notes.filter((n) => n.source !== "owner")
  if (owned.length > 0) {
    nodes.push({ id: "origin-owner", kind: "origin", label: t("mapToldJohn"), x: -300, y: -240, glow: 1, text: t("mapToldJohn"), count: owned.length })
    for (const note of owned) edges.push({ id: `origin-owner-${note.id}`, from: "origin-owner", to: `note-${note.id}`, origin: true })
  }
  if (derived.length > 0) {
    nodes.push({
      id: "origin-derived",
      kind: "origin",
      label: t("mapNoticed"),
      x: 300,
      y: 240,
      glow: 1,
      text: t("mapNoticed"),
      count: data.conversation_turns,
    })
    for (const note of derived) edges.push({ id: `origin-derived-${note.id}`, from: "origin-derived", to: `note-${note.id}`, origin: true })
  }
  return { nodes, edges }
}

function noteLeaf(note: MemoryNote, t: T, now: number): Omit<MapNode, "x" | "y"> {
  const text = note.text ?? t("hidden")
  return {
    id: `note-${note.id}`,
    kind: "note",
    label: text,
    note,
    source: note.source,
    pinned: note.pinned,
    glow: recency(note.last_used_at, now),
    text,
  }
}

function nodeName(node: MapNode, t: T): string {
  if (node.kind === "note") return `${node.label}, ${node.source === "owner" ? t("youSaid") : t("johnNoted")}${node.pinned ? `, ${t("pinned")}` : ""}`
  if (node.kind === "skill") return `${node.label}, ${node.on ? t("mapSkillOn") : t("mapSkillOff")}`
  if (node.kind === "fact") return `${node.label}, ${t("mapFactCount", { n: node.count ?? 0 })}`
  if (node.kind === "origin" && node.id === "origin-derived") return `${node.label}, ${t("mapNoticedCount", { n: node.count ?? 0 })}`
  if (node.count !== undefined) return `${node.label}, ${node.count}`
  return node.label
}

/**
 * The map itself. Hover or focus lights a node's edges; selecting opens it (the caller shows it in
 * the inspector); search dims what does not match. Every node is focusable in ring order, the arrow
 * keys move along the ring and Enter or Space selects. Nothing animates but the opacity of edges and
 * nodes, which reduced motion turns instant.
 */
export function MemoryMap(props: { data: Memory; now: number; needle: string; selected: string | null; onSelect: (node: MapNode) => void }) {
  const { t } = useI18n()
  const { nodes, edges } = useMemo(() => layoutMemory(props.data, t, props.now), [props.data, t, props.now])
  const [hot, setHot] = useState<string | null>(null)
  const refs = useRef(new Map<string, SVGGElement>())
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const lit = hot ?? props.selected
  // Beyond 16 leaves the outer ring is too dense to label every point: a leaf shows its label only
  // when it is hovered, focused, selected or matches the search (its aria-label always names it).
  const leafCount = nodes.filter((n) => n.kind === "note" || n.kind === "fact" || n.kind === "skill").length
  const matches = (node: MapNode) => props.needle === "" || node.text.toLowerCase().includes(props.needle)
  // Ring order for the arrow keys: the centre, the hubs, the leaves clockwise, then the origins.
  const order = nodes.map((n) => n.id)

  const move = (event: KeyboardEvent<SVGGElement>, node: MapNode) => {
    const at = order.indexOf(node.id)
    let next: string | undefined
    if (event.key === "ArrowRight" || event.key === "ArrowDown") next = order[(at + 1) % order.length]
    else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = order[(at - 1 + order.length) % order.length]
    else if (event.key === "Home") next = order[0]
    else if (event.key === "End") next = order[order.length - 1]
    else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault()
      props.onSelect(node)
      return
    }
    if (next) {
      event.preventDefault()
      refs.current.get(next)?.focus()
    }
  }

  const notes = props.data.notes.length
  return (
    <figure className="jc-map m-0" data-testid="memory-map">
      <svg viewBox="-400 -290 800 580" role="group" aria-label={t("mapSummary", { notes, facts: props.data.facts.length, skills: props.data.skills.length })}>
        <circle className="jc-map__ring" r={R1} aria-hidden="true" />
        <circle className="jc-map__ring" r={R2} aria-hidden="true" />
        <g aria-hidden="true">
          {edges.map((edge) => {
            const a = byId.get(edge.from)
            const b = byId.get(edge.to)
            if (!a || !b) return null
            const on = lit !== null && (edge.from === lit || edge.to === lit)
            // Origin links bow towards the centre, so they read as a different kind of line.
            const d = edge.origin ? `M${a.x},${a.y} Q${(a.x + b.x) / 4},${(a.y + b.y) / 4} ${b.x},${b.y}` : `M${a.x},${a.y} L${b.x},${b.y}`
            const dim = props.needle !== "" && !(matches(a) && matches(b))
            return <path key={edge.id} d={d} className={`jc-map__edge${on ? " is-lit" : ""}`} data-origin={edge.origin ? "true" : undefined} opacity={dim ? 0.25 : undefined} />
          })}
        </g>
        {nodes.map((node) => {
          const r = node.kind === "you" ? 26 : node.kind === "hub" ? 9 : node.kind === "origin" ? 8 : 6
          const outward = node.kind === "note" || node.kind === "fact" || node.kind === "skill"
          const right = node.x >= 0
          const lx = node.kind === "you" ? 0 : outward ? node.x + (right ? 12 : -12) : node.x
          const ly = node.kind === "you" ? 4 : outward ? node.y + 4 : node.kind === "origin" ? node.y + (node.y < 0 ? -16 : 26) : node.y - 16
          // Origins sit near the corners, so their labels run inwards and never leave the frame.
          const anchor = node.kind === "you" || node.kind === "hub" ? "middle" : node.kind === "origin" ? (right ? "end" : "start") : right ? "start" : "end"
          const selected = props.selected === node.id
          const labelled = !outward || leafCount <= 16 || selected || hot === node.id || (props.needle !== "" && matches(node))
          return (
            <g
              key={node.id}
              ref={(el) => {
                if (el) refs.current.set(node.id, el)
                else refs.current.delete(node.id)
              }}
              className={`jc-map__node ${node.kind === "hub" ? "jc-map__hub" : node.kind === "you" ? "jc-map__centre" : node.kind === "origin" ? "jc-map__origin" : ""}${matches(node) ? "" : " is-dim"}`}
              data-kind={node.kind}
              data-node-kind={node.kind}
              data-source={node.source}
              data-on={node.on === undefined ? undefined : String(node.on)}
              role="button"
              tabIndex={0}
              aria-label={nodeName(node, t)}
              aria-pressed={selected}
              opacity={node.kind === "note" ? node.glow : undefined}
              onClick={() => props.onSelect(node)}
              onKeyDown={(event) => move(event, node)}
              onPointerEnter={() => setHot(node.id)}
              onPointerLeave={() => setHot(null)}
              onFocus={() => setHot(node.id)}
              onBlur={() => setHot(null)}
            >
              <circle className="jc-map__focus" cx={node.x} cy={node.y} r={r + 5} />
              <circle className="jc-map__dot" cx={node.x} cy={node.y} r={r} />
              {node.pinned ? <circle className="jc-map__pin" cx={node.x + r} cy={node.y - r} r={3} /> : null}
              {/* A wider invisible target, so a 6px leaf is easy to hit. */}
              <circle cx={node.x} cy={node.y} r={Math.max(r, 14)} fill="transparent" />
              {labelled ? (
                <text className="jc-map__label" x={lx} y={ly} textAnchor={anchor} aria-hidden="true">
                  {node.kind === "origin" && node.id === "origin-derived"
                    ? `${short(node.label, 30)} · ${node.count ?? 0}`
                    : node.kind === "you"
                      ? node.label
                      : short(node.label, node.kind === "hub" ? 22 : 24)}
                </text>
              ) : null}
            </g>
          )
        })}
      </svg>
    </figure>
  )
}
