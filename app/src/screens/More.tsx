import {
  ArrowLeft,
  ChevronRight,
  Cpu,
  Info,
  Plug,
  Settings as SettingsIcon,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react"
import type { ReactNode } from "react"
import type { Agents, AgentRun, Source, Sources } from "@/api/types"
import { useResource } from "@/api/useResource"
import { Badge, DataView, EmptyState, PageTitle } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatInstant } from "@/lib/format"
import { hrefFor, type MoreSub } from "@/lib/route"

const entries: { sub: MoreSub; title: Key; hint: Key; icon: LucideIcon }[] = [
  { sub: "sources", title: "moreSources", hint: "moreSourcesHint", icon: Plug },
  { sub: "agents", title: "moreAgents", hint: "moreAgentsHint", icon: Cpu },
  { sub: "settings", title: "moreSettings", hint: "moreSettingsHint", icon: SettingsIcon },
  { sub: "about", title: "moreAbout", hint: "moreAboutHint", icon: Info },
]

function Back() {
  const { t } = useI18n()
  return (
    <a href={hrefFor("more")} className="hy-btn min-h-12 w-fit md:min-h-0">
      <ArrowLeft aria-hidden="true" />
      {t("more")}
    </a>
  )
}

function MoreIndex() {
  const { t } = useI18n()
  return (
    <>
      <PageTitle>{t("moreTitle")}</PageTitle>
      <nav className="hy-glass hy-glass--card hy-cells max-w-2xl" aria-label={t("moreTitle")}>
        {entries.map(({ sub, title, hint, icon: Icon }) => (
          <a key={sub} href={hrefFor("more", sub)} className="hy-cellrow min-h-16">
            <span className="hy-cellrow__icon">
              <Icon aria-hidden="true" />
            </span>
            <span className="hy-cellrow__text">
              <span className="font-medium">{t(title)}</span>
              <span className="hy-meta">{t(hint)}</span>
            </span>
            <ChevronRight aria-hidden="true" />
          </a>
        ))}
      </nav>
    </>
  )
}

const sourceKeys = {
  ok: "sourceOk",
  paused: "sourcePaused",
  failing: "sourceFailing",
  off: "sourceOff",
} as const

function SourceRow({ source }: { source: Source }) {
  const { t, language, zone } = useI18n()
  const tone = source.state === "ok" ? "positive" : source.state === "failing" ? "warning" : undefined
  return (
    <li className="hy-list__row items-center">
      <span className={`hy-list__icon${source.state === "failing" ? " hy-list__icon--warning" : ""}`} aria-hidden="true">
        {source.state === "failing" ? <TriangleAlert /> : <Plug />}
      </span>
      <div className="hy-list__body">
        <b>{source.name}</b>
        <br />
        <span className="hy-meta">
          {source.last_sync_at
            ? t("lastRead", { when: formatInstant(source.last_sync_at, zone, language) })
            : t("neverRead")}
          {source.next_due_at ? ` · ${t("nextCheck", { when: formatInstant(source.next_due_at, zone, language) })}` : ""}
        </span>
        {source.problem ? (
          <>
            <br />
            <span>{source.problem}</span>
          </>
        ) : null}
        {source.fix ? (
          <>
            <br />
            <span className="hy-secondary">{source.fix}</span>
          </>
        ) : null}
      </div>
      <Badge tone={tone}>{t(sourceKeys[source.state])}</Badge>
    </li>
  )
}

function SourcesScreen() {
  const { t } = useI18n()
  const resource = useResource<Sources>("/sources")
  return (
    <>
      <Back />
      <PageTitle>{t("moreSources")}</PageTitle>
      <DataView
        resource={resource}
        isEmpty={(d) => d.sources.length === 0}
        empty={<EmptyState icon={Plug} title={t("sourcesEmptyTitle")} body={t("sourcesEmptyBody")} />}
      >
        {(data) => {
          const ok = data.sources.filter((s) => s.state === "ok").length
          const failing = data.sources.filter((s) => s.state === "failing").length
          return (
            <section className="hy-glass hy-glass--card max-w-3xl" aria-label={t("moreSources")}>
              <div className="hy-pad--sm border-b border-line">
                <p className="hy-title">{t("sourcesSummary", { ok, total: data.sources.length })}</p>
              </div>
              {failing > 0 ? (
                <p className="hy-banner hy-banner--warning m-3 w-auto" role="status">
                  <TriangleAlert aria-hidden="true" />
                  <span className="hy-banner__body">
                    {t(failing === 1 ? "sourcesProblem" : "sourcesProblems", { n: failing })}. {t("blindSpot")}
                  </span>
                </p>
              ) : null}
              <ul className="hy-list">
                {data.sources.map((s) => (
                  <SourceRow key={s.name} source={s} />
                ))}
              </ul>
            </section>
          )
        }}
      </DataView>
    </>
  )
}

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

function RunRow({ run }: { run: AgentRun }) {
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
  return (
    <li className="hy-list__row items-center">
      <div className="hy-list__body">
        <b>{roleName(t, run.role)}</b>
        <br />
        <span className="hy-meta">
          {[
            ...parts,
            run.provider === null ? null : run.provider === "anthropic" ? t("onClaude") : t("onComputer"),
            formatInstant(run.started_at, zone, language),
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
        {run.task_id ? (
          <>
            <br />
            <a href={hrefFor("tasks", run.task_id)} className="hy-secondary underline underline-offset-4">
              {t("openTask")}
            </a>
          </>
        ) : null}
      </div>
      {outcome ? <Badge tone={outcomeTone(run.outcome)}>{outcome}</Badge> : null}
    </li>
  )
}

function AgentsScreen() {
  const { t } = useI18n()
  const resource = useResource<Agents>("/agents")
  return (
    <>
      <Back />
      <PageTitle>{t("agentsTitle")}</PageTitle>
      <DataView
        resource={resource}
        isEmpty={(d) => d.runs.length === 0}
        empty={<EmptyState icon={Cpu} title={t("agentsEmptyTitle")} body={t("agentsEmptyBody")} />}
      >
        {(data) => (
          <section className="hy-glass hy-glass--card max-w-3xl" aria-label={t("agentsTitle")}>
            {data.roles.length > 0 ? (
              <div className="hy-pad--sm border-b border-line">
                <h2 className="hy-label text-ink-muted">{t("agentsSummary")}</h2>
                <ul className="hy-secondary mt-1 text-ink">
                  {data.roles.map((r) => (
                    <li key={r.role} className="flex justify-between gap-3">
                      <span>{roleName(t, r.role)}</span>
                      <span className="hy-num">{r.runs_today}</span>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            <ul className="hy-list">
              {data.runs.map((run) => (
                <RunRow key={run.id} run={run} />
              ))}
            </ul>
          </section>
        )}
      </DataView>
    </>
  )
}

function Row(props: { id: string; title: string; hint?: string; children: ReactNode }) {
  return (
    <div className="hy-section__row">
      <div>
        <p className="hy-label" id={props.id}>
          {props.title}
        </p>
        {props.hint ? <p className="hy-meta">{props.hint}</p> : null}
      </div>
      {props.children}
    </div>
  )
}

function SettingsScreen() {
  const { t } = useI18n()
  const { theme, setTheme, solid, setSolid, signOut } = useApp()
  return (
    <>
      <Back />
      <PageTitle>{t("settingsTitle")}</PageTitle>
      <section className="hy-glass hy-glass--card hy-pad--sm hy-stack max-w-2xl gap-4 md:p-5">
        <Row id="set-theme" title={t("theme")}>
          <div className="hy-row gap-2" role="group" aria-labelledby="set-theme">
            {(["dusk", "day"] as const).map((value) => (
              <button
                key={value}
                type="button"
                className="hy-chip min-h-12 md:min-h-9"
                aria-pressed={theme === value}
                onClick={() => setTheme(value)}
              >
                {t(value === "dusk" ? "themeDusk" : "themeDay")}
              </button>
            ))}
          </div>
        </Row>
        <hr className="hy-divider" />
        <Row id="set-solid" title={t("solidSurfaces")} hint={t("solidHint")}>
          <button
            type="button"
            role="switch"
            className="hy-switch"
            aria-checked={solid}
            aria-labelledby="set-solid"
            onClick={() => setSolid(!solid)}
          />
        </Row>
        <hr className="hy-divider" />
        <Row id="set-out" title={t("signOut")} hint={t("signOutHint")}>
          <button type="button" className="hy-btn hy-btn--danger min-h-12 md:min-h-0" onClick={() => void signOut()}>
            {t("signOut")}
          </button>
        </Row>
      </section>
    </>
  )
}

function AboutScreen() {
  const { t } = useI18n()
  const { me } = useApp()
  return (
    <>
      <Back />
      <PageTitle>{t("aboutTitle")}</PageTitle>
      <DataView resource={me} skeletonRows={1}>
        {(data) => (
          <section className="hy-glass hy-glass--card hy-pad--sm max-w-2xl md:p-5" aria-label={t("aboutTitle")}>
            <dl className="hy-kv">
              <dt>{t("appName")}</dt>
              <dd>
                {t("version")} <span className="font-mono">{data.app_version}</span>
              </dd>
              <dt>{t("build")}</dt>
              <dd className="font-mono">{data.build}</dd>
              <dt>{t("status")}</dt>
              <dd>{data.run_state === "running" ? t("runStateRunning") : t("runStateOther")}</dd>
              <dt>{t("runsOn")}</dt>
              <dd>{data.provider === "anthropic" ? t("onClaude") : t("onComputer")}</dd>
              <dt>{t("zone")}</dt>
              <dd>{data.zone}</dd>
            </dl>
            {data.minimal_replies ? (
              <p className="hy-meta mt-3">
                {t("hiddenNote")}
              </p>
            ) : null}
          </section>
        )}
      </DataView>
    </>
  )
}

export function MoreScreen({ sub }: { sub: MoreSub | null }) {
  if (sub === "sources") return <SourcesScreen />
  if (sub === "agents") return <AgentsScreen />
  if (sub === "settings") return <SettingsScreen />
  if (sub === "about") return <AboutScreen />
  return <MoreIndex />
}
