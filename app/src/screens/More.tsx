import {
  Activity as ActivityIcon,
  ArrowLeft,
  ChevronRight,
  Copy,
  Cpu,
  Globe,
  Info,
  Plug,
  Settings as SettingsIcon,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react"
import type { ReactNode } from "react"
import type { Agents, AgentRun, Source, Sources, Status, StatusRow } from "@/api/types"
import { useResource } from "@/api/useResource"
import { searchHint } from "@/components/Header"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, EmptyState, PageTitle, Tip } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatInstant } from "@/lib/format"
import { lookup } from "@/lib/lookup"
import { hrefFor, type MoreSub } from "@/lib/route"
import { useToasts } from "@/state/toasts"

const entries: { sub: MoreSub; title: Key; hint: Key; icon: LucideIcon }[] = [
  { sub: "status", title: "moreStatus", hint: "moreStatusHint", icon: ActivityIcon },
  { sub: "sources", title: "moreSources", hint: "moreSourcesHint", icon: Plug },
  { sub: "agents", title: "moreAgents", hint: "moreAgentsHint", icon: Cpu },
  { sub: "settings", title: "moreSettings", hint: "moreSettingsHint", icon: SettingsIcon },
  { sub: "browser", title: "moreBrowser", hint: "moreBrowserHint", icon: Globe },
  { sub: "about", title: "moreAbout", hint: "moreAboutHint", icon: Info },
]

function Back() {
  const { t } = useI18n()
  return (
    <a href={hrefFor("more")} className="hy-btn hy-btn--ghost -ml-2 min-h-12 w-fit px-2 md:min-h-10">
      <ArrowLeft aria-hidden="true" />
      {t("more")}
    </a>
  )
}

function MoreIndex() {
  const { t } = useI18n()
  return (
    <>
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
  const { sources: resource } = useApp()
  return (
    <>
      <Back />
      <PageTitle>{t("moreSources")}</PageTitle>
      <DataView
        resource={resource}
        isEmpty={(d) => d.sources.length === 0}
        empty={
          <EmptyState icon={Plug} title={t("sourcesEmptyTitle")} body={t("sourcesEmptyBody")}>
            <p className="hy-secondary text-ink">
              {t("sourcesEmptyHow")}{" "}
              <code className="hy-kbd font-mono" translate="no">
                john onboard
              </code>
            </p>
          </EmptyState>
        }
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

const areaKeys: Record<string, Key> = {
  runtime: "areaRuntime",
  model: "areaModel",
  telegram: "areaTelegram",
  sources: "areaSources",
  tasks: "areaTasks",
  actions: "areaActions",
}

const codeKeys: Record<string, Key> = {
  not_running: "codeNotRunning",
  never_started: "codeNeverStarted",
  poll_stale: "codePollStale",
  component_failing: "codeComponentFailing",
  ollama_unreachable: "codeOllamaUnreachable",
  model_missing: "codeModelMissing",
  not_paired: "codeNotPaired",
  token_rejected: "codeTokenRejected",
  sign_in_rejected: "codeSignInRejected",
  sync_failing: "codeSyncFailing",
  search_degraded: "codeSearchDegraded",
  hosted_no_key: "codeHostedNoKey",
  hosted_budget_reached: "codeHostedBudget",
  proposed_waiting: "codeProposedWaiting",
  unconfirmed: "codeUnconfirmed",
  not_set_up: "codeNotSetUp",
}

const taskCountKeys: Record<string, Key> = {
  open: "countOpen",
  proposed: "countProposed",
  approvals: "countApprovals",
  unconfirmed: "countUnconfirmed",
}

/** Copy is offered only where the Clipboard API exists, which needs a secure context: on
 * loopback, not on the phone over plain HTTP. */
function canCopy(): boolean {
  return window.isSecureContext && typeof navigator.clipboard?.writeText === "function"
}

function CopyButton({ text }: { text: string }) {
  const { t } = useI18n()
  const toasts = useToasts()
  if (!canCopy()) return null
  return (
    <Tip label={t("copyCommand")}>
      <button
        type="button"
        className="hy-btn hy-btn--ghost hy-btn--icon hy-btn--sm size-11 md:size-8"
        aria-label={t("copyCommand")}
        onClick={() => {
          navigator.clipboard.writeText(text).then(
            () => toasts.push({ text: t("copied") }),
            () => undefined,
          )
        }}
      >
        <Copy aria-hidden="true" />
      </button>
    </Tip>
  )
}

/** A status row: the area and code in words where the app knows them, as written where it does not. */
function StatusRows({ rows, title }: { rows: StatusRow[]; title: string }) {
  const { t } = useI18n()
  if (rows.length === 0) return null
  return (
    <section className="hy-stack gap-2" aria-label={title}>
      <h3 className="john-subhead">{title}</h3>
      <ul className="hy-list">
        {rows.map((row, index) => {
          const area = lookup(areaKeys, row.area)
          const code = lookup(codeKeys, row.code)
          return (
            <li key={`${row.area}-${row.code}-${index}`} className="hy-list__row items-start">
              <span className="hy-list__icon hy-list__icon--warning" aria-hidden="true">
                <TriangleAlert />
              </span>
              <div className="hy-list__body">
                <b>{area ? t(area) : row.area}</b>
                <br />
                <span>{code ? t(code) : row.code}</span>
                {row.fix.map((fix, i) => (
                  <span key={i} className="hy-secondary mt-1 flex flex-wrap items-center gap-2 text-ink">
                    {fix.command ? (
                      <code className="hy-kbd font-mono" translate="no">
                        {fix.command}
                      </code>
                    ) : null}
                    {fix.command ? <CopyButton text={fix.command} /> : null}
                    {fix.note ? <span>{fix.note}</span> : null}
                  </span>
                ))}
              </div>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

function StatusScreen() {
  const { t, language, zone } = useI18n()
  const resource = useResource<Status>("/status")
  return (
    <>
      <Back />
      <PageTitle>{t("statusTitle")}</PageTitle>
      <DataView resource={resource}>
        {(data) => {
          const verdict =
            data.verdict === "ok" ? "verdictOk" : data.verdict === "decisions" ? "verdictDecisions" : "verdictAttention"
          return (
            <section className="hy-glass hy-glass--card hy-pad--sm hy-stack max-w-3xl gap-4 md:p-5" aria-label={t("statusTitle")}>
              <p className="hy-title" data-testid="verdict">
                {t(verdict)}
              </p>
              <dl className="hy-kv">
                <dt>{t("status")}</dt>
                <dd>{data.runtime.state === "running" ? t("runStateRunning") : t("runStateOther")}</dd>
                <dt>{t("lastActive")}</dt>
                <dd>{data.runtime.last_tick ? formatInstant(data.runtime.last_tick, zone, language) : t("neverActive")}</dd>
                {Object.entries(data.tasks).map(([name, count]) => (
                  <div key={name} className="contents">
                    <dt>{t(lookup(taskCountKeys, name) ?? "countOther")}</dt>
                    <dd className="hy-num">{count}</dd>
                  </div>
                ))}
              </dl>
              <StatusRows rows={data.problems} title={t("statusProblems")} />
              <StatusRows rows={data.decisions} title={t("statusDecisions")} />
              <Waiting feature="checks" />
            </section>
          )
        }}
      </DataView>
    </>
  )
}

/** What this browser keeps, and the one control that clears it. John's data is never among it. */
function BrowserScreen() {
  const { t } = useI18n()
  const { signOut } = useApp()
  const keeps: Key[] = ["keepsSignIn", "keepsTheme", "keepsSolid", "keepsPlace"]
  return (
    <>
      <Back />
      <PageTitle>{t("browserTitle")}</PageTitle>
      <section className="hy-glass hy-glass--card hy-pad--sm hy-stack max-w-2xl gap-4 md:p-5" aria-label={t("browserTitle")}>
        <p className="hy-secondary text-ink">{t("browserKeeps")}</p>
        <ul className="hy-stack gap-1" aria-label={t("browserKeeps")}>
          {keeps.map((key) => (
            <li key={key} className="hy-secondary text-ink">
              {t(key)}
            </li>
          ))}
        </ul>
        <p className="hy-meta">{t("browserNothing")}</p>
        <hr className="hy-divider" />
        <p className="hy-secondary">
          {t("browserForget")}{" "}
          <code className="hy-kbd font-mono" translate="no">
            /forget chat
          </code>
        </p>
        <button type="button" className="hy-btn hy-btn--danger min-h-12 w-fit md:min-h-10" onClick={() => void signOut(true)}>
          {t("signOutClear")}
        </button>
      </section>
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
            <a href={hrefFor("tasks", run.task_id)} className="hy-secondary inline-flex min-h-11 items-center underline underline-offset-4 md:min-h-0">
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

function Row(props: { id: string; title: string; hint?: string; control?: string; children: ReactNode }) {
  return (
    <div className="hy-section__row flex-wrap">
      <div className="min-w-0">
        {props.control ? (
          <label className="hy-label" id={props.id} htmlFor={props.control}>
            {props.title}
          </label>
        ) : (
          <p className="hy-label" id={props.id}>
            {props.title}
          </p>
        )}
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
                className="hy-chip min-h-12 min-w-16 justify-center md:min-h-9"
                aria-pressed={theme === value}
                onClick={() => setTheme(value)}
              >
                {t(value === "dusk" ? "themeDusk" : "themeDay")}
              </button>
            ))}
          </div>
        </Row>
        <hr className="hy-divider" />
        <Row id="set-solid" title={t("solidSurfaces")} hint={t("solidHint")} control="set-solid-switch">
          <button
            id="set-solid-switch"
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
          <button type="button" className="hy-btn hy-btn--danger min-h-12 md:min-h-10" onClick={() => void signOut(false)}>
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
            <p className="hy-meta mt-3">{t("shortcutHint", { keys: searchHint() })}</p>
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
  if (sub === "status") return <StatusScreen />
  if (sub === "browser") return <BrowserScreen />
  if (sub === "sources") return <SourcesScreen />
  if (sub === "agents") return <AgentsScreen />
  if (sub === "settings") return <SettingsScreen />
  if (sub === "about") return <AboutScreen />
  return <MoreIndex />
}
