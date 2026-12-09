import { useEffect, useRef, useState } from "react"
import type { Memory } from "@/api/types"
import { useI18n, type Key } from "@/i18n"
import { valueText } from "@/lib/format"
import { factTitle, skillName } from "@/lib/labels"
import { recency } from "./MemoryMap"

// The memory timeline: one row per note, chat line, fact and skill, a dot on the day John learned
// it (filled for "Kept by you", outlined otherwise). A note gets a tick at its last use, joined by a
// thin line, only when it was used. A fact's dot is when its source was seen, and a faint band
// shows the window it is valid in when that window has a date (only an end: from the left edge).

type Lane = "note" | "digest" | "fact" | "skill"

interface Row {
  key: string
  lane: Lane
  label: string
  at: number | null
  used: number | null
  /** A fact's valid window: start and end (an open end reads to the edge of the axis). */
  valid: [number | null, number | null] | null
  filled: boolean
  /** Faded by last use, like the map; the other lanes keep full strength. */
  glow: number
}

const LANES: { lane: Lane; key: Key }[] = [
  { lane: "note", key: "tlNotes" },
  { lane: "digest", key: "tlDigest" },
  { lane: "fact", key: "tlFacts" },
  { lane: "skill", key: "tlSkills" },
]

// A phone draws a narrower picture at its own size, so labels stay 12px and nothing scrolls sideways.
// The wide drawing takes its box's width (viewBox units = pixels, so text stays 12px and today's line
// stays in view beside the inspector); below the floor it scrolls rather than squash the labels.
const WIDE = { W: 760, LEFT: 210, LABEL: 30 }
const FLOOR = 560
const PAD = 16
const NARROW = { W: 360, LEFT: 128, LABEL: 15 }
const RIGHT = 24
const ROW = 26
const TOP = 34
const GAP = 18

const time = (value: string | null) => {
  if (value === null) return null
  // A date-only value is read at noon UTC, as `formatDay` does, so it never shifts a day.
  const ms = new Date(/^\d{4}-\d{2}-\d{2}$/.test(value) ? `${value}T12:00:00Z` : value).getTime()
  return Number.isNaN(ms) ? null : ms
}

export function MemoryTimeline({ data, now, needle, narrow = false }: { data: Memory; now: number; needle: string; narrow?: boolean }) {
  const { t, zone } = useI18n()
  const box = useRef<HTMLElement>(null)
  const [fit, setFit] = useState<number | null>(null)
  useEffect(() => {
    const el = box.current
    if (narrow || !el || typeof ResizeObserver === "undefined") return
    const watch = new ResizeObserver(() => setFit(Math.max(FLOOR, Math.round(el.clientWidth - 2 * PAD))))
    watch.observe(el)
    return () => watch.disconnect()
  }, [narrow])
  const { LEFT, LABEL } = narrow ? NARROW : WIDE
  const W = narrow ? NARROW.W : (fit ?? WIDE.W)
  const match = (text: string) => needle === "" || text.toLowerCase().includes(needle)
  const all: Row[] = [
    ...data.notes.map((note) => ({
      key: `n-${note.id}`,
      lane: "note" as const,
      label: note.text ?? t("hidden"),
      at: time(note.created_at),
      used: time(note.last_used_at),
      valid: null,
      filled: note.source === "owner",
      glow: recency(note.last_used_at, now),
    })),
    ...data.digest.map((line) => ({
      key: `d-${line.id}`,
      lane: "digest" as const,
      label: line.text ?? t("hidden"),
      at: time(line.recorded_at),
      used: null,
      valid: null,
      filled: false,
      glow: 1,
    })),
    ...data.facts.map((fact) => {
      const from = time(fact.valid_from)
      const to = time(fact.valid_to)
      return {
        key: `f-${fact.id}`,
        lane: "fact" as const,
        label: factTitle(t, fact, (v) => valueText(v, zone)),
        at: time(fact.observed_at),
        used: null,
        valid: from === null && to === null ? null : ([from, to] as [number | null, number | null]),
        filled: false,
        glow: 1,
      }
    }),
    ...data.skills.map((skill) => ({
      key: `s-${skill.name}`,
      lane: "skill" as const,
      label: skillName(skill.name),
      at: time(skill.learned_at),
      used: null,
      valid: null,
      filled: skill.state === "on",
      glow: 1,
    })),
  ]
  const lanes = LANES.map(({ lane, key }) => ({
    key,
    rows: all.filter((r) => r.lane === lane).sort((a, b) => (a.at ?? 0) - (b.at ?? 0)),
  })).filter((l) => l.rows.length > 0)
  const rows = lanes.flatMap((l) => l.rows)
  // The window's start can be long before John learned it, so it does not set the axis; its end
  // does, up to a year ahead, so a window that ends soon is drawn to its end and one that ends in
  // 2100 does not squash every other row to the left edge.
  const ahead = now + 365 * 86_400_000
  const stamps = rows.flatMap((r) => [r.at, r.used, r.valid?.[1] === undefined || r.valid[1] === null ? null : Math.min(r.valid[1], ahead)]).filter((v): v is number => v !== null)
  const first = stamps.length ? Math.min(...stamps) : now - 30 * 86_400_000
  const last = Math.max(now, ...stamps)
  const span = Math.max(last - first, 86_400_000)
  const x = (ms: number) => LEFT + ((Math.min(Math.max(ms, first), last) - first) / span) * (W - LEFT - RIGHT)
  const fmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: zone })
  const tickCount = narrow ? 3 : 5
  const ticks = Array.from({ length: tickCount }, (_, i) => first + (span * i) / (tickCount - 1))
  const height = TOP + rows.length * ROW + (lanes.length - 1) * GAP + 12
  const short = (text: string) => (text.length > LABEL ? `${text.slice(0, LABEL - 1).trimEnd()}…` : text)

  let y = TOP - GAP
  return (
    <figure ref={box} className="jc-tl m-0" data-testid="memory-timeline">
      <svg viewBox={`0 0 ${W} ${height}`} style={narrow ? undefined : { minWidth: W }} role="img" aria-label={t("tlSummary")}>
        {ticks.map((tick, i) => (
          <g key={i} aria-hidden="true">
            <line x1={x(tick)} x2={x(tick)} y1={TOP - 12} y2={height - 8} className="jc-tl__axis" strokeDasharray="2 4" />
            <text x={x(tick)} y={14} textAnchor={i === 0 ? "start" : i === tickCount - 1 ? "end" : "middle"} className="jc-tl__tick">
              {fmt.format(new Date(tick)).replace(/\./g, "")}
            </text>
          </g>
        ))}
        <line x1={x(now)} x2={x(now)} y1={TOP - 14} y2={height - 8} stroke="var(--accent)" strokeOpacity={0.6} aria-hidden="true" />
        {lanes.map((lane) => {
          y += GAP
          return (
            <g key={lane.key} data-lane={lane.key}>
              {lane.rows.map((row, i) => {
                const cy = y + ROW / 2
                y += ROW
                const dim = !match(row.label)
                const skill = row.lane === "skill"
                return (
                  <g key={row.key} opacity={dim ? 0.25 : undefined} data-glow={row.glow} data-row={row.key} aria-hidden="true">
                    {i === 0 ? (
                      <text x={0} y={cy - ROW / 2 - 4} className="jc-tl__lane">
                        {t(lane.key).toUpperCase()}
                      </text>
                    ) : null}
                    <text x={0} y={cy + 4} className="jc-tl__tick" style={{ fill: "var(--ink)", fontFamily: "var(--font-text)", fontSize: 12 }}>
                      {short(row.label)}
                    </text>
                    <line x1={LEFT} x2={W - RIGHT} y1={cy} y2={cy} stroke="var(--line)" />
                    {/* Last use fades the marks only: the label stays readable. */}
                    <g opacity={row.glow === 1 ? undefined : row.glow} data-marks>
                    {row.valid ? (
                      <rect
                        data-valid
                        x={x(row.valid[0] ?? first)}
                        y={cy - 4}
                        width={Math.max(2, x(row.valid[1] ?? last) - x(row.valid[0] ?? first))}
                        height={8}
                        rx={4}
                        fill="var(--accent)"
                        fillOpacity={0.18}
                      />
                    ) : null}
                    {row.at !== null && row.used !== null ? <line x1={x(row.at)} x2={x(row.used)} y1={cy} y2={cy} className="jc-tl__used" /> : null}
                    {row.used !== null ? <line data-used x1={x(row.used)} x2={x(row.used)} y1={cy - 6} y2={cy + 6} className="jc-tl__used" strokeWidth={2} /> : null}
                    {row.at !== null ? (
                      <circle
                        cx={x(row.at)}
                        cy={cy}
                        r={5}
                        fill={row.filled ? (skill ? "var(--positive)" : "var(--ink)") : "var(--surface)"}
                        stroke={skill ? "var(--positive)" : "var(--ink)"}
                        strokeWidth={1.5}
                      />
                    ) : null}
                    </g>
                  </g>
                )
              })}
            </g>
          )
        })}
      </svg>
      <figcaption className="jc-map-legend mt-3">
        <span>
          <i style={{ background: "var(--ink)" }} aria-hidden="true" />
          {t("kept")}
        </span>
        <span>
          <i aria-hidden="true" />
          {t("notKept")}
        </span>
        <span>
          <i style={{ borderColor: "var(--positive)", background: "var(--positive)" }} aria-hidden="true" />
          {t("skillOn")}
        </span>
        <span>
          <span className="inline-block h-3 w-0.5 bg-[var(--accent)]" aria-hidden="true" />
          {t("tlUsed")}
        </span>
        {data.facts.length > 0 ? (
          <span>
            <span className="inline-block h-2 w-4 rounded-full bg-[color-mix(in_srgb,var(--accent)_18%,transparent)]" aria-hidden="true" />
            {t("tlValid")}
          </span>
        ) : null}
      </figcaption>
    </figure>
  )
}
