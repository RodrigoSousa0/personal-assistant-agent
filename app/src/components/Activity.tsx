import { Cpu } from "lucide-react"
import type { AgentRun, Agents } from "@/api/types"
import { useI18n, type Key, type T } from "@/i18n"
import { formatInstant } from "@/lib/format"
import { useApp } from "@/lib/app-context"
import { runsToday, whereRan } from "@/lib/proof"
import { useNow } from "@/lib/useNow"
import { useLayout } from "@/lib/layout"
import { hrefFor } from "@/lib/route"
import { muted, strong, Tag, Tile } from "@/phone/ui"
import { Badge, Meter } from "./ui"

const roleKeys: Record<string, Key> = {
  triage: "roleTriage",
  digest: "roleDigest",
  specialist: "roleSpecialist",
  chat: "roleChat",
  briefer: "roleBriefer",
  owner_facts: "roleOwnerFacts",
  skill_learner: "roleSkillLearner",
}

const outcomeKeys: Record<string, Key> = {
  completed: "runCompleted",
  waiting_user: "runWaitingUser",
  waiting_external: "runWaitingExternal",
  denied: "runDenied",
  unavailable: "runUnavailable",
  failed: "runFailed",
  budget_exhausted: "runBudget",
  unknown: "runUnknown",
}

export function roleName(t: T, role: string): string {
  const key = roleKeys[role]
  return key ? t(key) : t("roleOther")
}

function outcomeTone(outcome: string | null): "positive" | "warning" | "danger" | undefined {
  if (outcome === "completed") return "positive"
  if (outcome === null || outcome === "waiting_user" || outcome === "waiting_external") return undefined
  return outcome === "failed" || outcome === "denied" ? "danger" : "warning"
}

/**
 * One agent run, like the activity views of agent apps: the role in plain words, its outcome, one
 * mono line of facts, and two budget meters (model calls used of the cap, seconds used of the cap).
 * Every number is also written as text; the bars only repeat it.
 */
function RunRow({ run, compact }: { run: AgentRun; compact: boolean }) {
  const { t, zone } = useI18n()
  const { me, tasks } = useApp()
  const lan = me.data?.origin === "lan"
  const phone = useLayout() === "phone"
  // A number with its meter is said once, by the meter; the line keeps only what has no meter.
  const callsMeter = run.calls_used !== null && run.calls_cap !== null
  const timeMeter = run.seconds !== null && run.seconds_cap !== null
  const parts: string[] = []
  if (run.seconds !== null && !timeMeter) parts.push(t("seconds", { n: Math.round(run.seconds) }))
  const outcome =
    run.outcome === null
      ? null
      : outcomeKeys[run.outcome]
        ? t(outcomeKeys[run.outcome] as Key)
        : run.outcome.replaceAll("_", " ")
  const tone = outcomeTone(run.outcome)
  const facts = [...parts, run.provider === null ? null : whereRan(t, run.provider, lan), formatInstant(run.started_at, zone)].filter(Boolean).join(" · ")
  // Several runs can open the same task, so the link's name carries the task and which run it is.
  const taskTitle = tasks.data?.tasks.find((x) => x.id === run.task_id)?.title ?? null
  const linkName = t("openTaskNamed", {
    title: [taskTitle, roleName(t, run.role), formatInstant(run.started_at, zone)].filter(Boolean).join(", "),
  })
  const meters =
    callsMeter || timeMeter ? (
      <>
        {callsMeter ? <Meter name={t("meterCalls")} used={run.calls_used ?? 0} cap={run.calls_cap ?? 0} /> : null}
        {timeMeter ? <Meter name={t("meterTime")} used={Math.round(run.seconds ?? 0)} cap={run.seconds_cap ?? 0} unit="s" /> : null}
      </>
    ) : null
  if (phone)
    return (
      <li className="flex items-start gap-3 px-4 py-3">
        <Tile icon={Cpu} tone={tone ?? "neutral"} />
        <div className="flex min-w-0 flex-1 flex-col gap-2">
          <div>
            <div className="flex items-center justify-between gap-3">
              <span className={`text-[16px] font-medium ${strong}`}>{roleName(t, run.role)}</span>
              {outcome ? <Tag tone={tone ?? "neutral"}>{outcome}</Tag> : null}
            </div>
            <p className={`mt-0.5 text-[14px] tabular-nums ${muted}`}>{facts}</p>
          </div>
          {meters ? <div className="flex flex-col gap-2">{meters}</div> : null}
          {run.task_id ? (
            <a href={hrefFor("tasks", run.task_id)} aria-label={linkName} className={`inline-flex min-h-11 w-fit items-center text-[14px] font-medium underline underline-offset-4 decoration-kit-border ${strong}`}>
              {t("openTask")}
            </a>
          ) : null}
        </div>
      </li>
    )
  return (
    <li className={`hy-list__row items-start gap-3 ${compact ? "px-4" : "md:px-5"}`}>
      <span className={`hy-list__icon${tone ? ` hy-list__icon--${tone}` : ""}`} aria-hidden="true">
        <Cpu />
      </span>
      <div className="hy-stack min-w-0 flex-1 gap-1.5">
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <span className="text-sm font-medium text-ink">{roleName(t, run.role)}</span>
          {outcome ? <Badge tone={tone}>{outcome}</Badge> : null}
        </div>
        <p className="hy-meta hy-num">{facts}</p>
        {meters ? <div className="hy-stack mt-0.5 max-w-xs gap-1">{meters}</div> : null}
        {run.task_id ? (
          <a
            href={hrefFor("tasks", run.task_id)}
            aria-label={linkName}
            className="hy-secondary inline-flex min-h-11 w-fit items-center gap-1.5 text-ink underline decoration-[color-mix(in_srgb,currentColor_35%,transparent)] underline-offset-4 lg:min-h-0"
          >
            {t("openTask")}
          </a>
        ) : null}
      </div>
    </li>
  )
}

/** The runs and today's counts. `compact` is the inspector tab; the full one is under More. */
export function ActivityList({ data, compact = false }: { data: Agents; compact?: boolean }) {
  const { t, zone } = useI18n()
  const now = useNow(60_000)
  const day = runsToday(data.runs, now, zone)
  // `hosted` counts the runs whose provider is Claude; every other run stayed on this computer.
  const local = day.runs - day.hosted
  const privacy = day.runs === 1 ? t("privacyLineOne", { hosted: day.hosted, local }) : t("privacyLine", { n: day.runs, hosted: day.hosted, local })
  if (useLayout() === "phone")
    return (
      <div className="flex flex-col">
        <p className={`px-4 pt-4 pb-3 text-[14px] ${muted}`} data-testid="privacy-line">
          {privacy}
        </p>
        {data.roles.length > 0 ? (
          <div className="border-y border-kit-border px-4 py-3">
            <h2 className={`text-[14px] font-medium ${muted}`}>{t("agentsSummary")}</h2>
            <ul className={`mt-2 grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-1.5 text-[16px] ${strong}`}>
              {data.roles.map((r) => (
                <li key={r.role} className="contents">
                  <span>{roleName(t, r.role)}</span>
                  <span className={`tabular-nums ${muted}`}>{r.runs_today}</span>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <ul className="divide-y divide-kit-border">
          {data.runs.map((run) => (
            <RunRow key={run.id} run={run} compact={compact} />
          ))}
        </ul>
      </div>
    )
  return (
    <div className="hy-stack gap-0">
      <p className={`hy-secondary pt-3 pb-3 ${compact ? "px-4" : "px-4 md:px-5"}`} data-testid="privacy-line">
        {privacy}
      </p>
      {data.roles.length > 0 ? (
        <div className={`border-b border-line py-3 ${compact ? "px-4" : "px-4 md:px-5"}`}>
          <h2 className="john-subhead">{t("agentsSummary")}</h2>
          <ul className="mt-2 grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-1 text-sm text-ink">
            {data.roles.map((r) => (
              <li key={r.role} className="contents">
                <span>{roleName(t, r.role)}</span>
                <span className="hy-num text-ink-muted">{r.runs_today}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <ul className="hy-list">
        {data.runs.map((run) => (
          <RunRow key={run.id} run={run} compact={compact} />
        ))}
      </ul>
    </div>
  )
}
