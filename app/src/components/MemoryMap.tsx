import { useMemo, useRef, useState, type KeyboardEvent } from "react"
import type { Memory, MemoryDigest } from "@/api/types"
import { useI18n, type T } from "@/i18n"

// The memory map: people on the left, plans on the right, a line wherever the store says a person and
// a plan come from the same message (`linked`, computed by the server from shared source events,
// never from names). Every node shows its label. Notes, facts, preferences and skills stay in the
// list: they have no stored link to draw.

export interface MapNode {
  id: string
  kind: "person" | "plan"
  label: string
  /** The second line: a person's `about`, a plan's `when`. */
  sub: string | null
  x: number
  y: number
  digest: MemoryDigest
  /** The text the search matches. */
  text: string
}

export interface MapEdge {
  id: string
  /** The person's node id. */
  from: string
  /** The plan's node id. */
  to: string
}

const WIDTH = 800
const DOT = { person: 340, plan: 460 }
const TOP = 44
const ROW = 48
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

const short = (text: string, n: number) => (text.length > n ? `${text.slice(0, n - 1).trimEnd()}…` : text)

/** The map as plain data so a test can pin it: same input, same picture. People keep the digest's
 * order (newest first); plans are ordered by where their people sit, so lines cross less. */
export function layoutMemory(data: Memory, t: T): { nodes: MapNode[]; edges: MapEdge[]; height: number } {
  const node = (line: MemoryDigest, kind: MapNode["kind"]): Omit<MapNode, "x" | "y"> => {
    const label = line.text ?? t("hidden")
    const sub = kind === "person" ? line.about : line.when
    return { id: `digest-${line.id}`, kind, label, sub, digest: line, text: `${label} ${sub ?? ""} ${line.with_whom ?? ""}` }
  }
  const people = data.digest.filter((d) => d.kind === "person").map((d) => node(d, "person"))
  const plans = data.digest.filter((d) => d.kind === "plan").map((d) => node(d, "plan"))
  const planIds = new Set(plans.map((p) => p.digest.id))
  const personIds = new Set(people.map((p) => p.digest.id))
  // A pair is drawn once even when both lines list each other.
  const pairs = new Map<string, MapEdge>()
  const add = (person: string, plan: string) => pairs.set(`${person}>${plan}`, { id: `${person}>${plan}`, from: `digest-${person}`, to: `digest-${plan}` })
  for (const line of data.digest) {
    for (const other of line.linked) {
      if (line.kind === "person" && planIds.has(other)) add(line.id, other)
      else if (line.kind === "plan" && personIds.has(other)) add(other, line.id)
    }
  }
  const edges = [...pairs.values()]
  const seat = new Map(people.map((p, i) => [p.id, i]))
  const centre = (plan: Omit<MapNode, "x" | "y">) => {
    const rows = edges.filter((e) => e.to === plan.id).map((e) => seat.get(e.from) ?? 0)
    return rows.length === 0 ? Infinity : rows.reduce((a, b) => a + b, 0) / rows.length
  }
  // A stable sort: plans with no person keep the digest's order, after the linked ones.
  const ordered = plans
    .map((p) => ({ p, c: centre(p) }))
    .sort((a, b) => (a.c === b.c ? 0 : a.c < b.c ? -1 : 1))
    .map(({ p }) => p)
  const place = (list: Omit<MapNode, "x" | "y">[]): MapNode[] => list.map((n, i) => ({ ...n, x: DOT[n.kind], y: TOP + i * ROW }))
  return { nodes: [...place(people), ...place(ordered)], edges, height: TOP + Math.max(people.length, plans.length) * ROW }
}

function nodeName(node: MapNode, t: T): string {
  return node.sub ? t("mapNodeName", { label: node.label, sub: node.sub }) : node.label
}

/**
 * The map itself. Hover or focus lights a node's lines; selecting opens it (the caller shows it in
 * the inspector); search dims what does not match. Every node is a button in one Tab stop: the
 * arrow keys move along people then plans and Enter or Space selects. Only opacity animates, which
 * reduced motion turns instant.
 */
export function MemoryMap(props: { data: Memory; needle: string; selected: string | null; onSelect: (node: MapNode) => void }) {
  const { t } = useI18n()
  const { nodes, edges, height } = useMemo(() => layoutMemory(props.data, t), [props.data, t])
  const [hot, setHot] = useState<string | null>(null)
  const refs = useRef(new Map<string, SVGGElement>())
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const lit = hot ?? props.selected
  const matches = (node: MapNode) => props.needle === "" || node.text.toLowerCase().includes(props.needle)
  const order = nodes.map((n) => n.id)
  // One Tab stop for the whole map (the arrows move between nodes): the picked node, else the first.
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

  if (nodes.length === 0)
    return (
      <figure className="jc-map m-0" data-testid="memory-map">
        <p className="hy-meta p-4">{t("mapEmpty")}</p>
      </figure>
    )
  const people = nodes.filter((n) => n.kind === "person").length
  return (
    <figure className="jc-map m-0" data-testid="memory-map">
      <svg viewBox={`0 0 ${WIDTH} ${height}`} role="group" aria-label={t("mapSummary", { people, plans: nodes.length - people })}>
        <g aria-hidden="true">
          <text className="jc-map__head" x={DOT.person} y={20} textAnchor="end">
            {t("mapPeople")}
          </text>
          <text className="jc-map__head" x={DOT.plan} y={20}>
            {t("mapPlans")}
          </text>
          {edges.map((edge) => {
            const a = byId.get(edge.from)
            const b = byId.get(edge.to)
            if (!a || !b) return null
            const on = lit !== null && (edge.from === lit || edge.to === lit)
            const dim = props.needle !== "" && !(matches(a) || matches(b))
            const mid = (a.x + b.x) / 2
            return (
              <path
                key={edge.id}
                d={`M${a.x},${a.y} C${mid},${a.y} ${mid},${b.y} ${b.x},${b.y}`}
                className={`jc-map__edge${on ? " is-lit" : ""}`}
                data-from={edge.from}
                data-to={edge.to}
                opacity={dim ? 0.25 : undefined}
              />
            )
          })}
        </g>
        {nodes.map((node) => {
          const person = node.kind === "person"
          const x = person ? node.x - 14 : node.x + 14
          const anchor = person ? "end" : "start"
          return (
            <g
              key={node.id}
              ref={(el) => {
                if (el) refs.current.set(node.id, el)
                else refs.current.delete(node.id)
              }}
              className={`jc-map__node${matches(node) ? "" : " is-dim"}`}
              data-node-kind={node.kind}
              role="button"
              tabIndex={node.id === stop ? 0 : -1}
              aria-label={nodeName(node, t)}
              aria-pressed={props.selected === node.id}
              onClick={() => props.onSelect(node)}
              onKeyDown={(event) => move(event, node)}
              onPointerEnter={() => setHot(node.id)}
              onPointerLeave={() => setHot(null)}
              onFocus={() => setHot(node.id)}
              onBlur={() => setHot(null)}
            >
              {/* A wide invisible target covers the label too, so the whole row is easy to hit. */}
              <rect x={person ? 20 : node.x - 14} y={node.y - ROW / 2 + 2} width={WIDTH / 2 - 60} height={ROW - 4} fill="transparent" />
              <circle className="jc-map__focus" cx={node.x} cy={node.y} r={11} />
              <circle className="jc-map__dot" cx={node.x} cy={node.y} r={6} />
              <text className="jc-map__label" x={x} y={node.y + (node.sub ? -2 : 4)} textAnchor={anchor} aria-hidden="true">
                {short(node.label, 40)}
              </text>
              {node.sub ? (
                <text className="jc-map__sub" x={x} y={node.y + 14} textAnchor={anchor} aria-hidden="true">
                  {short(node.sub, 46)}
                </text>
              ) : null}
            </g>
          )
        })}
      </svg>
    </figure>
  )
}
