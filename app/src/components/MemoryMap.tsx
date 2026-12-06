import { useMemo, useRef, useState, type KeyboardEvent } from "react"
import type { Memory, MemoryNote } from "@/api/types"
import { useI18n, type T } from "@/i18n"
import { skillName } from "@/lib/labels"

// The memory map: a deterministic radial layout in SVG, built only from what `/memory` returns.
// "You" in the centre, four hubs on the first ring, every note, fact group and skill a leaf on the
// outer ring. No link is invented: a note links to its hub (its kind); a fact group and a skill to
// theirs. Where a note came from is its dot (filled: you told John; hollow: John noticed), and the
// counts by origin sit in the side panel, so the picture carries three marks and no more.

export type MapNodeKind = "you" | "hub" | "note" | "fact" | "skill"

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
  /** The text the search matches. */
  text: string
}

export interface MapEdge {
  id: string
  from: string
  to: string
}

const R1 = 112
const R2 = 222
const DAY = 86_400_000

/** How bright a note is by its last use: recent ones bright, old and unused ones faded (the timeline). */
export function recency(lastUsed: string | null, now: number): number {
  if (lastUsed === null) return 0.4
  const age = now - new Date(lastUsed).getTime()
  if (Number.isNaN(age)) return 0.4
  if (age < 7 * DAY) return 1
  if (age < 30 * DAY) return 0.75
  return 0.55
}

/** The newest notes by when John learned them: the map labels them and the side panel lists them. */
export function newestNotes(notes: MemoryNote[], n = 5): MemoryNote[] {
  return [...notes].sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, n)
}

const short = (text: string, n = 24) => (text.length > n ? `${text.slice(0, n - 1).trimEnd()}…` : text)

/** The layout, as plain data so a test can pin it: same input, same picture. */
export function layoutMemory(data: Memory, t: T): { nodes: MapNode[]; edges: MapEdge[] } {
  const about = data.notes.filter((n) => n.kind === "profile")
  const remember = data.notes.filter((n) => n.kind !== "profile")
  const groups: { hub: MapNode; leaves: Omit<MapNode, "x" | "y">[] }[] = [
    {
      hub: { id: "hub-about", kind: "hub", label: t("aboutYou"), x: 0, y: 0, text: t("aboutYou"), count: about.length },
      leaves: about.map((note) => noteLeaf(note, t)),
    },
    {
      hub: { id: "hub-remember", kind: "hub", label: t("thingsToRemember"), x: 0, y: 0, text: t("thingsToRemember"), count: remember.length },
      leaves: remember.map((note) => noteLeaf(note, t)),
    },
    {
      hub: { id: "hub-facts", kind: "hub", label: t("mapFacts"), x: 0, y: 0, text: t("mapFacts"), count: data.facts.length },
      leaves: data.facts.map((fact, i) => ({ id: `fact-${i}`, kind: "fact" as const, label: fact.label, count: fact.count, text: fact.label })),
    },
    {
      hub: { id: "hub-skills", kind: "hub", label: t("mapSkills"), x: 0, y: 0, text: t("mapSkills"), count: data.skills.length },
      leaves: data.skills.map((skill) => ({
        id: `skill-${skill.name}`,
        kind: "skill" as const,
        label: skillName(skill.name),
        on: skill.state === "on",
        learnedAt: skill.learned_at,
        text: skill.name,
      })),
    },
  ]
  // Each hub gets a share of the ring by its number of leaves (at least one slot, so an empty hub
  // still has room), starting at the top and going clockwise.
  const slots = groups.map((g) => Math.max(1, g.leaves.length))
  const total = slots.reduce((a, b) => a + b, 0)
  const nodes: MapNode[] = [{ id: "you", kind: "you", label: t("mapYou"), x: 0, y: 0, text: t("mapYou") }]
  const edges: MapEdge[] = []
  let start = -Math.PI / 2 - Math.PI / total
  groups.forEach((group, gi) => {
    const span = (slots[gi]! / total) * Math.PI * 2
    const mid = start + span / 2
    nodes.push({ ...group.hub, x: Math.cos(mid) * R1, y: Math.sin(mid) * R1 })
    edges.push({ id: `you-${group.hub.id}`, from: "you", to: group.hub.id })
    group.leaves.forEach((leaf, li) => {
      const angle = start + ((li + 0.5) / slots[gi]!) * span
      nodes.push({ ...leaf, x: Math.cos(angle) * R2, y: Math.sin(angle) * R2 })
      edges.push({ id: `${group.hub.id}-${leaf.id}`, from: group.hub.id, to: leaf.id })
    })
    start += span
  })
  return { nodes, edges }
}

function noteLeaf(note: MemoryNote, t: T): Omit<MapNode, "x" | "y"> {
  const text = note.text ?? t("hidden")
  return { id: `note-${note.id}`, kind: "note", label: text, note, source: note.source, pinned: note.pinned, text }
}

function nodeName(node: MapNode, t: T): string {
  if (node.kind === "note") return `${node.label}, ${node.source === "owner" ? t("youSaid") : t("johnNoted")}${node.pinned ? `, ${t("pinned")}` : ""}`
  if (node.kind === "skill") return `${node.label}, ${node.on ? t("mapSkillOn") : t("mapSkillOff")}`
  if (node.kind === "fact") return `${node.label}, ${t("mapFactCount", { n: node.count ?? 0 })}`
  if (node.count !== undefined) return `${node.label}, ${node.count}`
  return node.label
}

/**
 * The map itself. Hover or focus lights a node's edges and shows its label; selecting opens it (the
 * caller shows it in the inspector); search dims what does not match. Every node is focusable in
 * ring order, the arrow keys move along the ring and Enter or Space selects. Nothing animates but the
 * opacity of edges and nodes, which reduced motion turns instant.
 */
export function MemoryMap(props: { data: Memory; needle: string; selected: string | null; onSelect: (node: MapNode) => void }) {
  const { t } = useI18n()
  const { nodes, edges } = useMemo(() => layoutMemory(props.data, t), [props.data, t])
  const newest = useMemo(() => new Set(newestNotes(props.data.notes).map((n) => `note-${n.id}`)), [props.data.notes])
  const [hot, setHot] = useState<string | null>(null)
  const refs = useRef(new Map<string, SVGGElement>())
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const lit = hot ?? props.selected
  // Beyond 16 leaves the outer ring is too dense to label every point: the five newest notes keep
  // their label, and any other leaf shows it when hovered, focused, selected or matched by the search.
  const leafCount = nodes.filter((n) => n.kind === "note" || n.kind === "fact" || n.kind === "skill").length
  const matches = (node: MapNode) => props.needle === "" || node.text.toLowerCase().includes(props.needle)
  // Ring order for the arrow keys: the centre, the hubs, then the leaves clockwise.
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
      <svg viewBox="-400 -255 800 510" role="group" aria-label={t("mapSummary", { notes, facts: props.data.facts.length, skills: props.data.skills.length })}>
        <circle className="jc-map__ring" r={R1} aria-hidden="true" />
        <circle className="jc-map__ring" r={R2} aria-hidden="true" />
        <g aria-hidden="true">
          {edges.map((edge) => {
            const a = byId.get(edge.from)
            const b = byId.get(edge.to)
            if (!a || !b) return null
            const on = lit !== null && (edge.from === lit || edge.to === lit)
            const dim = props.needle !== "" && !(matches(a) && matches(b))
            return <path key={edge.id} d={`M${a.x},${a.y} L${b.x},${b.y}`} className={`jc-map__edge${on ? " is-lit" : ""}`} opacity={dim ? 0.25 : undefined} />
          })}
        </g>
        {nodes.map((node) => {
          const r = node.kind === "you" ? 26 : node.kind === "hub" ? 9 : 6
          const outward = node.kind === "note" || node.kind === "fact" || node.kind === "skill"
          const right = node.x >= 0
          const lx = node.kind === "you" ? 0 : outward ? node.x + (right ? 12 : -12) : node.x
          const ly = node.kind === "you" ? 4 : outward ? node.y + 4 : node.y - 16
          const anchor = node.kind === "you" || node.kind === "hub" ? "middle" : right ? "start" : "end"
          const selected = props.selected === node.id
          const labelled = !outward || leafCount <= 16 || newest.has(node.id) || selected || hot === node.id || (props.needle !== "" && matches(node))
          return (
            <g
              key={node.id}
              ref={(el) => {
                if (el) refs.current.set(node.id, el)
                else refs.current.delete(node.id)
              }}
              className={`jc-map__node ${node.kind === "hub" ? "jc-map__hub" : node.kind === "you" ? "jc-map__centre" : ""}${matches(node) ? "" : " is-dim"}`}
              data-kind={node.kind}
              data-node-kind={node.kind}
              data-source={node.source}
              data-on={node.on === undefined ? undefined : String(node.on)}
              role="button"
              tabIndex={0}
              aria-label={nodeName(node, t)}
              aria-pressed={selected}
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
                  {node.kind === "you" ? node.label : short(node.label, node.kind === "hub" ? 22 : 24)}
                </text>
              ) : null}
            </g>
          )
        })}
      </svg>
    </figure>
  )
}
