import { Cpu, ExternalLink } from "lucide-react"
import type { AgentRun, Agents } from "@/api/types"
import { useResource } from "@/api/useResource"
import { useI18n, type Key, type T } from "@/i18n"
import { formatInstant } from "@/lib/format"
import { hrefFor } from "@/lib/route"
import { Badge, DataView, EmptyState, Meter } from "./ui"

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
  const { t, language, zone } = useI18n()
  const parts: string[] = []
  if (run.calls_used !== null && run.calls_cap !== null) {
    parts.push(t("steps", { used: run.calls_used, cap: run.calls_cap }))
  }
  if (run.seconds !== null) parts.push(t("seconds", { n: Math.round(run.seconds) }))
  const outcome =
    run.outcome === null
      ? null
      : outcomeKeys[run.outcome]
        ? t(outcomeKeys[run.outcome] as Key)
        : run.outcome.replaceAll("_", " ")
  const tone = outcomeTone(run.outcome)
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
        <p className="hy-meta jc-mono">
          {[
            ...parts,
            run.provider === null ? null : run.provider === "anthropic" ? t("onClaude") : t("onComputer"),
            formatInstant(run.started_at, zone, language),
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
        {(run.calls_used !== null && run.calls_cap !== null) || (run.seconds !== null && run.seconds_cap !== null) ? (
          <div className="hy-stack mt-0.5 max-w-xs gap-1">
            {run.calls_used !== null && run.calls_cap !== null ? <Meter name={t("meterCalls")} used={run.calls_used} cap={run.calls_cap} /> : null}
            {run.seconds !== null && run.seconds_cap !== null ? (
              <Meter name={t("meterTime")} used={Math.round(run.seconds)} cap={run.seconds_cap} unit="s" />
            ) : null}
          </div>
        ) : null}
        {run.task_id ? (
          <a
            href={hrefFor("tasks", run.task_id)}
            className="hy-secondary inline-flex min-h-11 w-fit items-center gap-1.5 text-ink underline decoration-[color-mix(in_srgb,currentColor_35%,transparent)] underline-offset-4 md:min-h-0"
          >
            {t("openTask")}
            <ExternalLink aria-hidden="true" className="size-3.5 text-ink-muted" />
          </a>
        ) : null}
      </div>
    </li>
  )
}

/** The runs and today's counts. `compact` is the inspector tab; the full one is under More. */
export function ActivityList({ data, compact = false }: { data: Agents; compact?: boolean }) {
  const { t } = useI18n()
  return (
    <div className="hy-stack gap-0">
      {data.roles.length > 0 ? (
        <div className={`border-b border-line py-3 ${compact ? "px-4" : "px-4 md:px-5"}`}>
          <h2 className="john-subhead">{t("agentsSummary")}</h2>
          <ul className="mt-2 grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-1 text-sm text-ink">
            {data.roles.map((r) => (
              <li key={r.role} className="contents">
                <span>{roleName(t, r.role)}</span>
                <span className="jc-mono text-ink-muted">{r.runs_today}</span>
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

/** The inspector's Activity tab: the same route, read only while the tab is open. */
export function ActivityPanel() {
  const { t } = useI18n()
  const resource = useResource<Agents>("/agents")
  return (
    <section aria-label={t("activityTitle")}>
      <p className="hy-meta px-4 pt-4 pb-3">{t("activityHint")}</p>
      <DataView
        resource={resource}
        skeletonRows={2}
        isEmpty={(d) => d.runs.length === 0}
        empty={<EmptyState icon={Cpu} title={t("agentsEmptyTitle")} body={t("agentsEmptyBody")} />}
      >
        {(data) => <ActivityList data={data} compact />}
      </DataView>
    </section>
  )
}
