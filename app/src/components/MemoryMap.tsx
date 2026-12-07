import { useId, useMemo, useRef, useState, type KeyboardEvent } from "react"
import type { Memory, MemoryDigest, MemoryFact, MemoryNote } from "@/api/types"
import { useI18n, type T } from "@/i18n"
import { digestKindLabel, factTitle, relationLabel, skillName, sourceLabel } from "@/lib/labels"

// The memory map: a deterministic radial layout in SVG, built only from what `/memory` returns.
// Every item John keeps is a point on the outer ring, in five groups (about you, things to remember,
// people and plans, facts, skills). A group is a dashed arc with its name: it is a way of sorting,
// not a stored link, so it draws no line. Lines are only the relations the store holds: a note to
// the sources it came from (grouped by their label), a chat line to the relation or person it
// names, a fact to its subject. Those targets sit on the inner ring, near what links to them. A
// person is one target whether a chat line names them or a fact is about them.

export type MapNodeKind = "note" | "digest" | "fact" | "skill" | "target"

export interface MapNode {
  id: string
  kind: MapNodeKind
  label: string
  x: number
  y: number
  note?: MemoryNote
  digest?: MemoryDigest
  fact?: MemoryFact
  source?: "owner" | "derived"
  on?: boolean
  learnedAt?: string | null
  /** For a target: how many items link to it. */
  count?: number
  /** The text the search matches. */
  text: string
}

export interface MapEdge {
  id: string
  from: string
  to: string
}

export interface MapGroup {
  id: string
  label: string
  start: number
  end: number
}

const R1 = 116
const R2 = 212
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

type Leaf = Omit<MapNode, "x" | "y"> & { links: { id: string; label: string }[] }

/** What a leaf links to, from the stored relation only. */
function noteLeaf(note: MemoryNote, t: T): Leaf {
  const text = note.text ?? t("hidden")
  // A source that is gone has no date and one shared phrase: it is not a place to link notes to.
  const labels = [...new Set(note.sources.filter((s) => s.at !== null).map((s) => (s.label === null ? t("hidden") : sourceLabel(t, s.label))))]
  return {
    id: `note-${note.id}`,
    kind: "note",
    label: text,
    note,
    source: note.source,
    text,
    links: labels.map((label) => ({ id: `src:${label}`, label })),
  }
}

function digestLeaf(line: MemoryDigest, t: T): Leaf {
  const text = line.text ?? t("hidden")
  const links: Leaf["links"] = []
  if (line.relation) links.push({ id: `rel:${line.relation}`, label: relationLabel(t, line.relation) })
  if (line.with_whom) links.push({ id: `ent:${line.with_whom}`, label: line.with_whom })
  return { id: `digest-${line.id}`, kind: "digest", label: text, digest: line, text: `${text} ${line.with_whom ?? ""}`, links }
}

function factLeaf(fact: MemoryFact, t: T, day: (value: string) => string): Leaf {
  const label = factTitle(t, fact, day)
  const subject = fact.subject ?? t("hidden")
  return { id: `fact-${fact.id}`, kind: "fact", label, fact, text: `${label} ${subject}`, links: [{ id: `ent:${subject}`, label: subject }] }
}

/** The layout, as plain data so a test can pin it: same input, same picture. `day` says a
 * date-only fact value in words. */
export function layoutMemory(data: Memory, t: T, day: (value: string) => string = (v) => v): { nodes: MapNode[]; edges: MapEdge[]; groups: MapGroup[] } {
  const sets: { id: string; label: string; leaves: Leaf[] }[] = [
    { id: "about", label: t("aboutYou"), leaves: data.notes.filter((n) => n.kind === "profile").map((n) => noteLeaf(n, t)) },
    { id: "remember", label: t("thingsToRemember"), leaves: data.notes.filter((n) => n.kind !== "profile").map((n) => noteLeaf(n, t)) },
    { id: "digest", label: t("mapDigest"), leaves: data.digest.map((d) => digestLeaf(d, t)) },
    { id: "facts", label: t("sumFacts"), leaves: data.facts.map((f) => factLeaf(f, t, day)) },
    {
      id: "skills",
      label: t("sumSkills"),
      leaves: data.skills.map((skill) => ({
        id: `skill-${skill.name}`,
        kind: "skill" as const,
        label: skillName(skill.name),
        on: skill.state === "on",
        learnedAt: skill.learned_at,
        text: skill.name,
        links: [],
      })),
    },
  ].filter((s) => s.leaves.length > 0)
  const total = sets.reduce((a, s) => a + s.leaves.length, 0)
  const nodes: MapNode[] = []
  const edges: MapEdge[] = []
  const groups: MapGroup[] = []
  // Each target: its label, and the angles of the leaves that link to it.
  const targets = new Map<string, { label: string; angles: number[] }>()
  let start = -Math.PI / 2
  for (const set of sets) {
    const span = (set.leaves.length / total) * Math.PI * 2
    groups.push({ id: `group-${set.id}`, label: set.label, start, end: start + span })
    set.leaves.forEach(({ links, ...leaf }, i) => {
      const angle = start + ((i + 0.5) / set.leaves.length) * span
      nodes.push({ ...leaf, x: Math.cos(angle) * R2, y: Math.sin(angle) * R2 })
      for (const link of links) {
        const target = targets.get(link.id) ?? { label: link.label, angles: [] }
        target.angles.push(angle)
        targets.set(link.id, target)
        edges.push({ id: `${leaf.id}>${link.id}`, from: leaf.id, to: link.id })
      }
    })
    start += span
  }
  // A target sits at the mean direction of its leaves, pushed apart from its neighbour when close.
  // Past nine targets there is no room for that, so they share the ring evenly in the same order.
  const placed = [...targets.entries()]
    .map(([id, v]) => ({ id, ...v, angle: Math.atan2(v.angles.reduce((a, x) => a + Math.sin(x), 0), v.angles.reduce((a, x) => a + Math.cos(x), 0)) }))
    .sort((a, b) => a.angle - b.angle || a.id.localeCompare(b.id))
  const GAP = 0.6
  placed.forEach((p, i) => {
    const before = placed[i - 1]
    if (placed.length > 9 && before) p.angle = before.angle + (Math.PI * 2) / placed.length
    else if (before && p.angle - before.angle < GAP) p.angle = before.angle + GAP
  })
  for (const p of placed) {
    nodes.push({ id: p.id, kind: "target", label: p.label, x: Math.cos(p.angle) * R1, y: Math.sin(p.angle) * R1, count: p.angles.length, text: p.label })
  }
  return { nodes, edges, groups }
}

function leafKind(node: MapNode, t: T): string {
  if (node.kind === "note") return node.source === "owner" ? t("kept") : t("johnNoted")
  if (node.kind === "digest" && node.digest) return digestKindLabel(t, node.digest.kind)
  if (node.kind === "skill") return node.on ? t("mapSkillOn") : t("mapSkillOff")
  return ""
}

function nodeName(node: MapNode, t: T): string {
  if (node.kind === "target") return t("mapTargetNode", { label: node.label, n: node.count ?? 0 })
  const kind = leafKind(node, t)
  return kind ? `${node.label}, ${kind}` : node.label
}

/** An arc of the outer group ring, from one angle to another. */
function arc(start: number, end: number, r: number, reverse = false): string {
  // A clear gap between groups, so each arc reads as its own group and not one ring.
  const pad = Math.min(0.07, (end - start) / 4)
  const a = start + pad
  const b = end - pad
  const large = b - a > Math.PI ? 1 : 0
  const [p, q] = reverse ? [b, a] : [a, b]
  return `M${Math.cos(p) * r},${Math.sin(p) * r} A${r},${r} 0 ${large} ${reverse ? 0 : 1} ${Math.cos(q) * r},${Math.sin(q) * r}`
}

/**
 * The map itself. Hover or focus lights a node's links and shows its label; selecting opens it (the
 * caller shows it in the inspector); search dims what does not match. Every node is focusable in
 * ring order, the arrow keys move along it and Enter or Space selects. Nothing animates but the
 * opacity of links and nodes, which reduced motion turns instant.
 */
export function MemoryMap(props: { data: Memory; needle: string; selected: string | null; onSelect: (node: MapNode) => void; day?: (value: string) => string }) {
  const { t } = useI18n()
  const { day } = props
  const { nodes, edges, groups } = useMemo(() => layoutMemory(props.data, t, day), [props.data, t, day])
  const uid = useId()
  const newest = useMemo(() => new Set(newestNotes(props.data.notes).map((n) => `note-${n.id}`)), [props.data.notes])
  const [hot, setHot] = useState<string | null>(null)
  const refs = useRef(new Map<string, SVGGElement>())
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const lit = hot ?? props.selected
  // Beyond 12 leaves the outer ring is too dense to label every point: the five newest notes keep
  // their label, and any other leaf shows it when hovered, focused, selected or matched by the search.
  const leafCount = nodes.filter((n) => n.kind !== "target").length
  const matches = (node: MapNode) => props.needle === "" || node.text.toLowerCase().includes(props.needle)
  const order = nodes.map((n) => n.id)
  // One Tab stop for the whole map (the arrows move between points): the picked point, else the first.
  const stop = props.selected !== null && order.includes(props.selected) ? props.selected : order[0]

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

  const summary = t("mapSummary", { notes: props.data.notes.length, digest: props.data.digest.length, facts: props.data.facts.length, skills: props.data.skills.length })
  return (
    <figure className="jc-map m-0" data-testid="memory-map">
      <svg viewBox="-400 -265 800 530" role="group" aria-label={summary}>
        <g aria-hidden="true">
          {groups.map((g) => {
            // The name follows its arc, outside the ring; on the lower half the path runs the other
            // way so the words still read left to right.
            const below = Math.sin((g.start + g.end) / 2) > 0
            return (
              <g key={g.id} data-group={g.id}>
                <path d={arc(g.start, g.end, R2 + 20)} className="jc-map__group" />
                <path id={`${uid}-${g.id}`} d={arc(g.start, g.end, R2 + 28, below)} fill="none" />
                <text className="jc-map__group-label" dy={below ? "0.9em" : 0}>
                  <textPath href={`#${uid}-${g.id}`} startOffset="50%" textAnchor="middle">
                    {short(g.label, 22)}
                  </textPath>
                </text>
              </g>
            )
          })}
          {edges.map((edge) => {
            const a = byId.get(edge.from)
            const b = byId.get(edge.to)
            if (!a || !b) return null
            const on = lit !== null && (edge.from === lit || edge.to === lit)
            const dim = props.needle !== "" && !(matches(a) || matches(b))
            return <path key={edge.id} d={`M${a.x},${a.y} L${b.x},${b.y}`} className={`jc-map__edge${on ? " is-lit" : ""}`} data-from={edge.from} data-to={edge.to} opacity={dim ? 0.25 : undefined} />
          })}
        </g>
        {nodes.map((node) => {
          const target = node.kind === "target"
          const r = target ? 7 : 6
          const right = node.x >= 0
          // Leaf labels point outward. Target labels run along the radius into the empty centre, so
          // neighbours on a full inner ring never overlap; they are turned to read left to right.
          const angle = Math.atan2(node.y, node.x)
          const lx = target ? node.x - Math.cos(angle) * 12 : node.x + (right ? 12 : -12)
          const ly = target ? node.y - Math.sin(angle) * 12 : node.y + 4
          const anchor = target ? (right ? "end" : "start") : right ? "start" : "end"
          const turn = target ? `rotate(${(angle * 180) / Math.PI + (right ? 0 : 180)} ${lx} ${ly})` : undefined
          const selected = props.selected === node.id
          // The inner ring names the people and relations several items share; a source's long
          // phrase and the rest show on demand, so neighbouring labels never run into each other.
          const labelled =
            (target ? (node.count ?? 0) > 1 && !node.id.startsWith("src:") : leafCount <= 12 || newest.has(node.id)) ||
            selected ||
            hot === node.id ||
            (props.needle !== "" && matches(node))
          return (
            <g
              key={node.id}
              ref={(el) => {
                if (el) refs.current.set(node.id, el)
                else refs.current.delete(node.id)
              }}
              className={`jc-map__node${target ? " jc-map__target" : ""}${matches(node) ? "" : " is-dim"}`}
              data-kind={node.kind}
              data-node-kind={node.kind}
              data-source={node.source}
              data-on={node.on === undefined ? undefined : String(node.on)}
              role="button"
              tabIndex={node.id === stop ? 0 : -1}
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
              {/* A wider invisible target, so a 6px point is easy to hit. */}
              <circle cx={node.x} cy={node.y} r={Math.max(r, 14)} fill="transparent" />
              {labelled ? (
                <text className="jc-map__label" x={lx} y={ly} dy={target ? 4 : 0} transform={turn} textAnchor={anchor} aria-hidden="true">
                  {short(node.label, target ? 17 : 24)}
                </text>
              ) : null}
            </g>
          )
        })}
      </svg>
    </figure>
  )
}
