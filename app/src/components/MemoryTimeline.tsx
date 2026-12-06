import type { Memory } from "@/api/types"
import { useI18n } from "@/i18n"
import { skillName } from "@/lib/labels"

// The memory timeline: one row per note and per skill, a dot on the day John learned it (filled for
// "You said", outlined for "John noted"), and for a note a tick at its last use joined by a thin line.
// Only `created_at`, `last_used_at` and `learned_at` are used; a skill without a date has no dot.

interface Row {
  key: string
  lane: "note" | "skill"
  label: string
  at: number | null
  used: number | null
  filled: boolean
}

const W = 760
const LEFT = 210
const RIGHT = 24
const ROW = 26
const TOP = 34

const time = (value: string | null) => {
  if (value === null) return null
  const ms = new Date(value).getTime()
  return Number.isNaN(ms) ? null : ms
}

export function MemoryTimeline({ data, now, needle }: { data: Memory; now: number; needle: string }) {
  const { t, language, zone } = useI18n()
  const match = (text: string) => needle === "" || text.toLowerCase().includes(needle)
  const rows: Row[] = [
    ...[...data.notes]
      .sort((a, b) => a.created_at.localeCompare(b.created_at))
      .map((note) => ({
        key: `n-${note.id}`,
        lane: "note" as const,
        label: note.text ?? t("hidden"),
        at: time(note.created_at),
        used: time(note.last_used_at),
        filled: note.source === "owner",
      })),
    ...data.skills.map((skill) => ({
      key: `s-${skill.name}`,
      lane: "skill" as const,
      label: skillName(skill.name),
      at: time(skill.learned_at),
      used: null,
      filled: skill.state === "on",
    })),
  ]
  const stamps = rows.flatMap((r) => [r.at, r.used]).filter((v): v is number => v !== null)
  const first = stamps.length ? Math.min(...stamps) : now - 30 * 86_400_000
  const last = Math.max(now, ...stamps)
  const span = Math.max(last - first, 86_400_000)
  const x = (ms: number) => LEFT + ((ms - first) / span) * (W - LEFT - RIGHT)
  const fmt = new Intl.DateTimeFormat(language === "pt" ? "pt-PT" : "en-GB", { day: "numeric", month: "short", timeZone: zone })
  const ticks = Array.from({ length: 5 }, (_, i) => first + (span * i) / 4)
  const notesCount = rows.filter((r) => r.lane === "note").length
  const height = TOP + rows.length * ROW + (rows.length > notesCount && notesCount > 0 ? 18 : 0) + 12
  const short = (text: string) => (text.length > 30 ? `${text.slice(0, 29).trimEnd()}…` : text)

  let y = TOP
  return (
    <figure className="jc-tl m-0" data-testid="memory-timeline">
      <svg viewBox={`0 0 ${W} ${height}`} role="img" aria-label={t("tlSummary")}>
        {ticks.map((tick, i) => (
          <g key={i} aria-hidden="true">
            <line x1={x(tick)} x2={x(tick)} y1={TOP - 12} y2={height - 8} className="jc-tl__axis" strokeDasharray="2 4" />
            <text x={x(tick)} y={14} textAnchor={i === 0 ? "start" : i === 4 ? "end" : "middle"} className="jc-tl__tick">
              {fmt.format(new Date(tick)).replace(/\./g, "")}
            </text>
          </g>
        ))}
        <line x1={x(now)} x2={x(now)} y1={TOP - 14} y2={height - 8} stroke="var(--accent)" strokeOpacity={0.6} aria-hidden="true" />
        {rows.map((row, i) => {
          if (i === notesCount && notesCount > 0) y += 18
          const cy = y + ROW / 2
          y += ROW
          const dim = !match(row.label)
          return (
            <g key={row.key} opacity={dim ? 0.25 : 1} aria-hidden="true">
              {i === 0 || i === notesCount ? (
                <text x={0} y={cy - ROW / 2 - 4} className="jc-tl__lane">
                  {(row.lane === "note" ? t("tlNotes") : t("tlSkills")).toUpperCase()}
                </text>
              ) : null}
              <text x={0} y={cy + 4} className="jc-tl__tick" fill="var(--ink)" style={{ fill: "var(--ink)", fontFamily: "var(--font-text)", fontSize: 12 }}>
                {short(row.label)}
              </text>
              <line x1={LEFT} x2={W - RIGHT} y1={cy} y2={cy} stroke="var(--line)" />
              {row.at !== null && row.used !== null ? <line x1={x(row.at)} x2={x(row.used)} y1={cy} y2={cy} className="jc-tl__used" /> : null}
              {row.used !== null ? <line x1={x(row.used)} x2={x(row.used)} y1={cy - 6} y2={cy + 6} className="jc-tl__used" strokeWidth={2} /> : null}
              {row.at !== null ? (
                <circle
                  cx={x(row.at)}
                  cy={cy}
                  r={5}
                  fill={row.filled ? (row.lane === "skill" ? "var(--positive)" : "var(--ink)") : "var(--surface)"}
                  stroke={row.lane === "skill" ? "var(--positive)" : "var(--ink)"}
                  strokeWidth={1.5}
                />
              ) : null}
            </g>
          )
        })}
      </svg>
      <figcaption className="jc-map-legend mt-3">
        <span>
          <i style={{ background: "var(--ink)" }} aria-hidden="true" />
          {t("youSaid")}
        </span>
        <span>
          <i aria-hidden="true" />
          {t("johnNoted")}
        </span>
        <span>
          <i style={{ borderColor: "var(--positive)", background: "var(--positive)" }} aria-hidden="true" />
          {t("skillOn")}
        </span>
        <span>
          <span className="inline-block h-3 w-0.5 bg-[var(--accent)]" aria-hidden="true" />
          {t("tlUsed")}
        </span>
      </figcaption>
    </figure>
  )
}
