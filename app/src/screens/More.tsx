import {
  Activity as ActivityIcon,
  ArrowLeft,
  CircleCheck,
  ChevronRight,
  Copy,
  Cpu,
  Globe,
  Info,
  Moon,
  Plug,
  Sun,
  ListChecks,
  Settings as SettingsIcon,
  Smartphone,
  TriangleAlert,
  Wrench,
  type LucideIcon,
} from "lucide-react"
import { motion } from "motion/react"
import type { ReactNode } from "react"
import type { Onboarding } from "@/api/setup"
import type { Agents, Fraction, Source, Sources, Status, StatusEvidence, StatusRow } from "@/api/types"
import { useResource } from "@/api/useResource"
import { searchHint } from "@/components/Header"
import { Waiting } from "@/components/Waiting"
import { ActivityList } from "@/components/Activity"
import { Badge, DataView, Details, EmptyState, PageTitle, SegmentedControl, Tip } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDay, formatInstant } from "@/lib/format"
import { useLayout } from "@/lib/layout"
import { lookup } from "@/lib/lookup"
import { dur, ease } from "@/lib/motion"
import { whereRan } from "@/lib/proof"
import { hrefFor, type MoreSub } from "@/lib/route"
import { setupHref } from "./setup/common"
import { useToasts } from "@/state/toasts"
import { SourceControls } from "@/components/SourceControls"
import { DevicesScreen } from "./Devices"
import { ToolsScreen } from "./Tools"
import { ComputerOnly, essentialsLeft, SetupScreen } from "./Setup"
import { btn, card, divide, Empty, Fold, KV, List as KitList, muted, Note, Page, Row as KitRow, Section, Segmented, Setting, strong, Switch, Tag, toneText } from "@/phone/ui"

const entries: { sub: MoreSub; title: Key; hint: Key; icon: LucideIcon }[] = [
  { sub: "status", title: "moreStatus", hint: "moreStatusHint", icon: ActivityIcon },
  { sub: "sources", title: "moreSources", hint: "moreSourcesHint", icon: Plug },
  { sub: "tools", title: "moreTools", hint: "moreToolsHint", icon: Wrench },
  { sub: "agents", title: "moreAgents", hint: "moreAgentsHint", icon: Cpu },
  { sub: "devices", title: "moreDevices", hint: "moreDevicesHint", icon: Smartphone },
  { sub: "settings", title: "moreSettings", hint: "moreSettingsHint", icon: SettingsIcon },
  { sub: "setup", title: "moreSetup", hint: "moreSetupHint", icon: ListChecks },
  { sub: "browser", title: "moreBrowser", hint: "moreBrowserHint", icon: Globe },
  { sub: "about", title: "moreAbout", hint: "moreAboutHint", icon: Info },
]

function Back() {
  const { t } = useI18n()
  // A phone keeps .jc-back only for its place in the app bar; the look is the kit's, not a desktop button.
  const phone = useLayout() === "phone"
  const look = phone
    ? "jc-back inline-flex h-11 items-center gap-1 rounded-kit-md outline-none focus-visible:ring-2 focus-visible:ring-kit-ring"
    : "hy-btn hy-btn--ghost jc-back -ml-2 min-h-12 w-fit px-2 lg:min-h-10"
  return (
    <a href={hrefFor("more")} className={look}>
      <ArrowLeft aria-hidden="true" />
      {t("more")}
    </a>
  )
}

/** Devices are managed from the computer only (AD-39 item 5): the server answers them on loopback. */
function useLoopback(): boolean {
  return useApp().me.data?.origin === "loopback"
}

// A phone groups More like a settings app: what John is and did, what it connects to, this app.
const phoneGroups: { title: Key; subs: MoreSub[] }[] = [
  { title: "groupJohn", subs: ["status", "agents", "tools"] },
  { title: "groupConnections", subs: ["sources", "devices", "browser"] },
  { title: "groupApp", subs: ["settings", "setup", "about"] },
]

/** John at the head of More on a phone: who it is, whether it runs, and what waits. Opens Status. */
function ProfileCard() {
  const { t } = useI18n()
  const { me, needs } = useApp()
  const running = me.data?.run_state === "running" && me.data.model !== "unavailable"
  const waiting = needs ?? 0
  // KokonutUI account card: who it is with its state on the avatar's edge, then a footer row.
  return (
    <a href={hrefFor("more", "status")} className={`${card} block overflow-hidden transition-colors active:bg-kit-muted`} data-testid="more-profile">
      <span className="flex items-center gap-3 p-4">
        <span className="relative grid size-11 shrink-0 place-items-center rounded-full bg-kit-primary text-[17px] font-semibold text-kit-primary-fg" aria-hidden="true">
          J
          <span className={`absolute -right-0.5 -bottom-0.5 size-3 rounded-full ring-2 ring-kit-bg ${running ? "bg-kit-success" : "bg-kit-warning"}`} />
        </span>
        <span className="min-w-0 flex-1">
          <span className={`block text-[16px] font-semibold ${strong}`} translate="no">
            {t("appName")}
          </span>
          <span className={`block text-[14px] ${muted}`}>
            {me.data ? (
              <>
                {me.data.run_state === "running" ? t("barRunning") : t("barStopped")}
                {" · "}
                {me.data.provider === "anthropic" ? t("barClaude") : t("barLocal")}
              </>
            ) : (
              t("loading")
            )}
          </span>
        </span>
      </span>
      <span className={`flex min-h-11 items-center justify-between gap-3 border-t border-kit-border px-4 text-[14px] ${muted}`}>
        <span className="min-w-0 truncate">{waiting === 0 ? t("caughtUp") : waiting === 1 ? t("todaySummaryOne") : t("todaySummaryMany", { n: waiting })}</span>
        <span className={`flex shrink-0 items-center gap-0.5 font-medium ${strong}`}>
          {t("moreStatus")}
          <ChevronRight aria-hidden="true" className="size-4" />
        </span>
      </span>
    </a>
  )
}

function MoreIndex() {
  const { t } = useI18n()
  const phone = useLayout() === "phone"
  const loopback = useLoopback()
  // While an essential is still to do, Setup leads the list with its count (the same count as the
  // Setup hub and Today's banner); once all is done it goes back to its place.
  const left = essentialsLeft(useResource<Onboarding>(loopback ? "/setup/onboarding" : null).data, useApp().me.data?.mode)
  const shown = entries.filter((e) => loopback || (e.sub !== "devices" && e.sub !== "setup"))
  const ordered = left > 0 ? [...shown.filter((e) => e.sub === "setup"), ...shown.filter((e) => e.sub !== "setup")] : shown
  if (phone) {
    const setupTodo = left > 0 ? shown.find((e) => e.sub === "setup") : undefined
    const row = ({ sub, title, hint, icon }: (typeof entries)[number]) => {
      const todo = sub === "setup" && left > 0
      return (
        <KitRow
          key={sub}
          href={hrefFor("more", sub)}
          icon={icon}
          label={t(title)}
          tone={todo ? "warning" : "neutral"}
          title={t(title)}
          subtitle={todo ? t(left === 1 ? "setupStepsLeftOne" : "setupStepsLeft", { n: left }) : t(hint)}
          trailing={todo ? <Tag tone="warning">{left}</Tag> : null}
        />
      )
    }
    return (
      <Page title={t("moreTitle")}>
        <nav className="flex flex-col gap-6" aria-label={t("moreTitle")}>
          <ProfileCard />
          {setupTodo ? <KitList>{row(setupTodo)}</KitList> : null}
          {phoneGroups.map((group) => {
            const items = group.subs.flatMap((sub) => shown.filter((e) => e.sub === sub && e !== setupTodo))
            if (items.length === 0) return null
            return (
              <Section key={group.title} title={t(group.title)}>
                <KitList>{items.map(row)}</KitList>
              </Section>
            )
          })}
        </nav>
      </Page>
    )
  }
  return (
    <>
      <nav className="hy-glass hy-glass--card hy-cells max-w-3xl" aria-label={t("moreTitle")}>
        {ordered.map(({ sub, title, hint, icon: Icon }) => {
          const todo = sub === "setup" && left > 0
          return (
            <a key={sub} href={hrefFor("more", sub)} className="hy-cellrow min-h-14 text-sm" aria-label={t(title)}>
              <span className={`hy-cellrow__icon${todo ? " text-warning" : ""}`}>
                <Icon aria-hidden="true" />
              </span>
              <span className="hy-cellrow__text">
                <span className="font-medium">{t(title)}</span>
                <span className="hy-meta">{todo ? t(left === 1 ? "setupStepsLeftOne" : "setupStepsLeft", { n: left }) : t(hint)}</span>
              </span>
              {todo ? (
                <Badge tone="warning">
                  <span className="hy-num">{left}</span>
                </Badge>
              ) : null}
              <ChevronRight aria-hidden="true" />
            </a>
          )
        })}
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

const stateOrder = ["ok", "paused", "failing", "off"] as const

// Health segments adapted from ObsidianUI's status-bars block (MIT): its day strip became a source strip.
/** One segment per source, grouped by state, and the counts in words. A source that changes state
 * grows its segment back in, so the change is seen; the words carry the meaning, the bar pictures them. */
function SourceHealth({ sources }: { sources: Source[] }) {
  const { t } = useI18n()
  const sorted = [...sources].sort((a, b) => stateOrder.indexOf(a.state) - stateOrder.indexOf(b.state))
  return (
    <div className="jc-health" data-testid="source-health">
      <div className="jc-health__bar" aria-hidden="true">
        {sorted.map((s, i) => (
          <motion.span
            key={`${s.name}:${s.state}`}
            className="jc-health__seg"
            data-state={s.state}
            initial={{ opacity: 0, scaleY: 0.4 }}
            animate={{ opacity: 1, scaleY: 1 }}
            transition={{ duration: dur.base, ease: ease.out, delay: Math.min(i, 6) * dur.stagger }}
          />
        ))}
      </div>
      <ul className="jc-health__legend">
        {stateOrder.map((state) => {
          const n = sources.filter((s) => s.state === state).length
          return n === 0 ? null : (
            <li key={state} data-state={state}>
              <span className="jc-health__dot" aria-hidden="true" />
              {`${t(sourceKeys[state])} · ${n}`}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/** Which Setup screen repairs a source; the names are the server's own provider labels, so this
 * is a lookup on a fixed identifier, not a reading of owner text. */
const SOURCE_SETUP: Record<string, string> = {
  gmail: "google",
  calendar: "google",
  "google calendar": "google",
  whatsapp: "whatsapp",
  telegram: "telegram",
}
const sourceSetupPart = (name: string): string | undefined => SOURCE_SETUP[name.trim().toLowerCase()]

/** On the computer the fix is a link into Setup; on a phone it is where to go. */
function FixHere({ part, className }: { part?: string; className?: string }) {
  const { t } = useI18n()
  const loopback = useLoopback()
  if (!loopback) return <span className={className}>{t("fixOnComputer")}</span>
  return (
    <a href={setupHref(part)} className={`${className ?? ""} font-medium underline underline-offset-2`}>
      {t("fixInSetup")}
    </a>
  )
}

function SourceRow({ source }: { source: Source }) {
  const { t, zone } = useI18n()
  const tone = source.state === "ok" ? "positive" : source.state === "failing" ? "warning" : undefined
  return (
    <li className="hy-list__row jc-stripe items-center" data-stripe={source.state === "failing" ? "source" : undefined}>
      <span className={`hy-list__icon${source.state === "failing" ? " hy-list__icon--danger" : ""}`} aria-hidden="true">
        {source.state === "failing" ? <TriangleAlert /> : <Plug />}
      </span>
      <div className="hy-list__body">
        <b>{source.name}</b>
        <br />
        <span className="hy-meta">
          {source.last_sync_at
            ? t("lastRead", { when: formatInstant(source.last_sync_at, zone) })
            : t("neverRead")}
          {source.next_due_at ? ` · ${t("nextCheck", { when: formatInstant(source.next_due_at, zone) })}` : ""}
        </span>
        {source.problem ? (
          <>
            <br />
            <span>{source.problem}</span>
          </>
        ) : null}
        {/* The server's fix names a command, so the daily line says where; the steps are Details. */}
        {source.fix ? (
          <>
            <FixHere className="hy-secondary block" part={sourceSetupPart(source.name)} />
            <Details>
              <p className="jc-code">{source.fix}</p>
            </Details>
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
            <Details>
              <code className="hy-kbd jc-code" translate="no">
                john connect
              </code>
            </Details>
          </EmptyState>
        }
      >
        {(data) => {
          const ok = data.sources.filter((s) => s.state === "ok").length
          const failing = data.sources.filter((s) => s.state === "failing").length
          return (
            <>
            <section className="hy-glass hy-glass--card max-w-3xl overflow-clip" aria-label={t("moreSources")}>
              <div className="jc-panel-head border-b border-line">
                <p className="hy-title">{t("sourcesSummary", { ok, total: data.sources.length })}</p>
              </div>
              <SourceHealth sources={data.sources} />
              {failing > 0 ? (
                <p className="hy-banner hy-banner--warning m-3 w-auto" role="status">
                  <TriangleAlert aria-hidden="true" />
                  <span className="hy-banner__body">
                    {t(failing === 1 ? "sourcesProblem" : "sourcesProblems", { n: failing })}. {t(failing === 1 ? "blindSpot" : "blindSpotMany")}
                  </span>
                </p>
              ) : null}
              <ul className="hy-list">
                {data.sources.map((s) => (
                  <SourceRow key={s.name} source={s} />
                ))}
              </ul>
            </section>
            <SourceControls sources={data.sources} />
            </>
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
  hosted_key_unreadable: "codeHostedKeyUnknown",
  hosted_key_unchecked: "codeHostedKeyUnknown",
  hosted_model_refused: "codeHostedModelRefused",
  poll_conflict: "codePollConflict",
  channel_failing: "codeChannelFailing",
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
        className="hy-btn hy-btn--ghost hy-btn--icon hy-btn--sm size-11 lg:size-8"
        aria-label={t("copyCommand")}
        onClick={() => {
          navigator.clipboard.writeText(text).then(
            () => toasts.push({ text: t("copied") }),
            () => toasts.push({ text: t("copyFailed"), tone: "danger" }),
          )
        }}
      >
        <Copy aria-hidden="true" />
      </button>
    </Tip>
  )
}

/** A status row: the area and code in words where the app knows them, as written where it does not. */
function StatusRows({ rows, title, neutral = false }: { rows: StatusRow[]; title: string; neutral?: boolean }) {
  const { t } = useI18n()
  if (rows.length === 0) return null
  return (
    <section className="hy-stack gap-2" aria-label={title}>
      <h3 className="john-subhead">{title}</h3>
      <ul className="hy-list overflow-clip border border-line">
        {rows.map((row, index) => {
          const area = lookup(areaKeys, row.area)
          const code = lookup(codeKeys, row.code)
          return (
            <li key={`${row.area}-${row.code}-${index}`} className="hy-list__row items-start px-3">
              <span className={neutral ? "hy-list__icon" : "hy-list__icon hy-list__icon--warning"} aria-hidden="true">
                {neutral ? <Info /> : <TriangleAlert />}
              </span>
              <div className="hy-list__body">
                <b>{area ? t(area) : t("areaUnknown")}</b>
                <br />
                <span>{code ? t(code) : t("codeUnknown")}</span>
                {row.fix.length > 0 ? (
                  <>
                    <span className="hy-secondary mt-1 block">{t("fixOnComputer")}</span>
                    {/* Commands are literal data: under Details, never on the daily line. */}
                    <Details>
                      {row.fix.map((fix, i) => (
                        <span key={i} className="mt-1.5 flex flex-wrap items-center gap-2 text-ink">
                          {fix.command ? (
                            <code className="hy-kbd jc-code" translate="no">
                              {fix.command}
                            </code>
                          ) : null}
                          {fix.command ? <CopyButton text={fix.command} /> : null}
                          {fix.note ? <span>{fix.note}</span> : null}
                        </span>
                      ))}
                    </Details>
                  </>
                ) : null}
              </div>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

const conditionKeys = { baseline: "condBaseline" } as const

/** The evaluation condition in words; one the app does not know reads as a plain "Test set". */
function conditionLabel(t: T, condition: string): string {
  const key = lookup(conditionKeys, condition)
  return t(key ?? "condOther")
}

/** A fraction with denominator 0 is undefined: "n/a", never 0 percent. */
function fractionText(t: T, f: Fraction): string {
  return f.denominator === 0 ? t("testedNa") : t("testedFraction", { n: f.numerator, d: f.denominator })
}

/** The published development evaluation in plain words: when, how many runs, and how it did. */
function TestedBlock({ evidence }: { evidence: StatusEvidence }) {
  const { t, zone } = useI18n()
  if (evidence.state !== "ok") {
    return <p className="hy-secondary">{t(evidence.state === "not_run" ? "testedNotRun" : "testedUnavailable")}</p>
  }
  return (
    <>
      <p className="hy-meta hy-num">
        {t("testedOn", { date: formatDay(evidence.run_date, zone), runs: evidence.runs, model: evidence.model })}
      </p>
      {evidence.conditions.map((c) => (
        <dl key={c.condition} className="hy-kv">
          <dt>{conditionLabel(t, c.condition)}</dt>
          <dd className="hy-num">{t("testedRuns", { valid: c.valid, executed: c.executed })}</dd>
          <dt>{t("testedPrecision")}</dt>
          <dd className="hy-num">{fractionText(t, c.detection_precision)}</dd>
          <dt>{t("testedRecall")}</dt>
          <dd className="hy-num">{fractionText(t, c.primary_recall)}</dd>
          <dt>{t("testedPolicy")}</dt>
          <dd className="hy-num">{fractionText(t, c.policy_valid_success)}</dd>
          <dt>{t("testedNoAction")}</dt>
          <dd className="hy-num">{fractionText(t, c.no_action_correctness)}</dd>
        </dl>
      ))}
    </>
  )
}

/** The full checks run from Setup on the computer; elsewhere the owner is told where to go. */
function ChecksFooter() {
  const { t } = useI18n()
  const loopback = useLoopback()
  if (!loopback) return <Waiting feature="checks" />
  return (
    <a href={setupHref("doctor")} className="font-medium underline underline-offset-2">
      {t("runFullChecks")}
    </a>
  )
}

function StatusScreen() {
  const { t, zone } = useI18n()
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
            <section className="hy-glass hy-glass--card hy-stack max-w-3xl gap-4 p-4 md:p-5" aria-label={t("statusTitle")}>
              <p className="hy-title flex items-center gap-2.5" data-testid="verdict">
                <span className="jc-dot" data-tone={data.verdict === "ok" ? undefined : data.verdict === "decisions" ? "warning" : "danger"} aria-hidden="true" />
                {t(verdict)}
              </p>
              <dl className="hy-kv">
                <dt>{t("status")}</dt>
                <dd>{data.runtime.state === "running" ? t("runStateRunning") : t("runStateOther")}</dd>
                <dt>{t("lastActive")}</dt>
                <dd className="hy-num">{data.runtime.last_tick ? formatInstant(data.runtime.last_tick, zone) : t("neverActive")}</dd>
                {Object.entries(data.tasks).map(([name, count]) => (
                  <div key={name} className="contents">
                    <dt>{t(lookup(taskCountKeys, name) ?? "countOther")}</dt>
                    <dd className="hy-num">{count}</dd>
                  </div>
                ))}
              </dl>
              <StatusRows rows={data.problems} title={t("statusProblems")} />
              <StatusRows rows={data.decisions} title={t("statusDecisions")} />
              <StatusRows rows={data.notes ?? []} title={t("statusNotes")} neutral />
              {data.evidence ? (
                <section className="hy-stack gap-2" aria-label={t("testedTitle")} data-testid="tested">
                  <h3 className="john-subhead">{t("testedTitle")}</h3>
                  <TestedBlock evidence={data.evidence} />
                </section>
              ) : null}
              <ChecksFooter />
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
  const keeps: Key[] = ["keepsSignIn", "keepsTheme", "keepsSolid", "keepsPlace", "keepsRail"]
  return (
    <>
      <Back />
      <PageTitle>{t("browserTitle")}</PageTitle>
      <section className="hy-glass hy-glass--card hy-stack max-w-3xl gap-4 p-4 md:p-5" aria-label={t("browserTitle")}>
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
          <code className="hy-kbd jc-code" translate="no">
            /forget chat
          </code>
        </p>
        <button type="button" className="hy-btn hy-btn--danger min-h-12 w-fit lg:min-h-10" onClick={() => void signOut(true)}>
          {t("signOutClear")}
        </button>
      </section>
    </>
  )
}

function AgentsScreen() {
  const { t } = useI18n()
  const resource = useResource<Agents>("/agents")
  return (
    <>
      <Back />
      <PageTitle>{t("agentsTitle")}</PageTitle>
      <p className="hy-secondary -mt-2 max-w-[60ch]">{t("activityHint")}</p>
      <DataView
        resource={resource}
        isEmpty={(d) => d.runs.length === 0}
        empty={<EmptyState icon={Cpu} title={t("agentsEmptyTitle")} body={t("agentsEmptyBody")} />}
      >
        {(data) => (
          <section className="hy-glass hy-glass--card max-w-3xl overflow-clip" aria-label={t("agentsTitle")} data-testid="activity">
            <ActivityList data={data} />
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
  const loopback = useLoopback()
  const { theme, setTheme, solid, setSolid, signOut } = useApp()
  return (
    <>
      <Back />
      <PageTitle>{t("settingsTitle")}</PageTitle>
      <section className="hy-glass hy-glass--card hy-stack max-w-3xl gap-4 p-4 md:p-5">
        <Row id="set-theme" title={t("theme")}>
          <SegmentedControl
            label={t("theme")}
            labelId="set-theme"
            value={theme}
            onChange={setTheme}
            options={[
              { value: "dusk", label: t("themeDusk"), icon: Moon },
              { value: "day", label: t("themeDay"), icon: Sun },
            ]}
          />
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
        <Row id="set-out" title={t("signOut")} hint={loopback ? undefined : t("signOutHint")}>
          <button type="button" className="hy-btn hy-btn--danger min-h-12 lg:min-h-10" onClick={() => void signOut(false)}>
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
          <section className="hy-glass hy-glass--card max-w-3xl p-4 md:p-5" aria-label={t("aboutTitle")}>
            <dl className="hy-kv">
              <dt>{t("appName")}</dt>
              <dd>
                {t("version")} <span className="hy-num">{data.app_version}</span>
              </dd>
              <dt>{t("build")}</dt>
              <dd className="hy-num">{data.build}</dd>
              <dt>{t("status")}</dt>
              <dd>{data.run_state === "running" ? t("runStateRunning") : t("runStateOther")}</dd>
              <dt>{t("runsOn")}</dt>
              <dd>{whereRan(t, data.provider, data.origin === "lan")}</dd>
              <dt>{t("zone")}</dt>
              <dd>{data.zone}</dd>
            </dl>
            <p className="hy-meta mt-3">{t("shortcutHint", { keys: searchHint() })}</p>
            <p className="hy-meta mt-3">{t("chHistoryNote")}</p>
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


// ------------------------------------------------------------------ phone sub-pages, on the kit

const sourceTone = { ok: "positive", paused: "neutral", failing: "danger", off: "neutral" } as const
const segColour = { ok: "bg-kit-success", paused: "bg-kit-muted-fg", failing: "bg-kit-danger", off: "bg-kit-input" } as const

/** A phone's pushed page: the way back, its large title, then its groups 24px apart. */
function Sub(props: { title: string; intro?: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        <Back />
        <PageTitle>{props.title}</PageTitle>
        {props.intro ? <p className={`text-[14px] ${muted}`}>{props.intro}</p> : null}
      </div>
      {props.children}
    </div>
  )
}

/** Fix steps are literal commands: folded away, each with Copy where the browser allows it. */
function FixSteps({ fix, part }: { fix: { command: string | null; note: string | null }[]; part?: string }) {
  const { t } = useI18n()
  const loopback = useLoopback()
  return (
    <div className="mt-1">
      {part !== undefined && loopback ? (
        <FixHere className={`block text-[14px] ${muted}`} part={part} />
      ) : (
        <p className={`text-[14px] ${muted}`}>{t("fixOnComputer")}</p>
      )}
      <Fold label={t("details")}>
        <div className="flex flex-col gap-1.5">
          {fix.map((f, i) => (
            <span key={i} className={`flex flex-wrap items-center gap-2 text-[14px] ${strong}`}>
              {f.command ? (
                <code className="jc-code" translate="no">
                  {f.command}
                </code>
              ) : null}
              {f.command ? <CopyButton text={f.command} /> : null}
              {f.note ? <span>{f.note}</span> : null}
            </span>
          ))}
        </div>
      </Fold>
    </div>
  )
}

function PhoneStatusRows({ rows, title, neutral = false }: { rows: StatusRow[]; title: string; neutral?: boolean }) {
  const { t } = useI18n()
  if (rows.length === 0) return null
  return (
    <Section title={title} count={rows.length}>
      <KitList label={title}>
        {rows.map((row, index) => {
          const area = lookup(areaKeys, row.area)
          const code = lookup(codeKeys, row.code)
          return (
            <KitRow
              key={`${row.area}-${row.code}-${index}`}
              icon={neutral ? Info : TriangleAlert}
              tone={neutral ? "neutral" : "warning"}
              title={area ? t(area) : t("areaUnknown")}
              subtitle={code ? t(code) : t("codeUnknown")}
              after={row.fix.length > 0 ? <div className="-mt-1 pr-3.5 pb-3 pl-[58px]"><FixSteps fix={row.fix} /></div> : null}
            />
          )
        })}
      </KitList>
    </Section>
  )
}

function PhoneStatus() {
  const { t, zone } = useI18n()
  const resource = useResource<Status>("/status")
  return (
    <Sub title={t("statusTitle")}>
      <DataView resource={resource}>
        {(data) => (
          <div className="flex flex-col gap-6">
            <div data-testid="verdict">
              <Note icon={data.verdict === "ok" ? CircleCheck : TriangleAlert} tone={data.verdict === "ok" ? "positive" : data.verdict === "decisions" ? "warning" : "danger"}>
                <span className="font-medium">{t(data.verdict === "ok" ? "verdictOk" : data.verdict === "decisions" ? "verdictDecisions" : "verdictAttention")}</span>
              </Note>
            </div>
            <KV
              label={t("statusTitle")}
              rows={[
                { label: t("status"), value: data.runtime.state === "running" ? t("runStateRunning") : t("runStateOther") },
                { label: t("lastActive"), value: data.runtime.last_tick ? formatInstant(data.runtime.last_tick, zone) : t("neverActive") },
                ...Object.entries(data.tasks).map(([name, count]) => ({ label: t(lookup(taskCountKeys, name) ?? "countOther"), value: count })),
              ]}
            />
            <PhoneStatusRows rows={data.problems} title={t("statusProblems")} />
            <PhoneStatusRows rows={data.decisions} title={t("statusDecisions")} />
            <PhoneStatusRows rows={data.notes ?? []} title={t("statusNotes")} neutral />
            {data.evidence ? (
              <div data-testid="tested">
                <Section title={t("testedTitle")}>
                  {data.evidence.state !== "ok" ? (
                    <p className={`px-1 text-[14px] ${muted}`}>{t(data.evidence.state === "not_run" ? "testedNotRun" : "testedUnavailable")}</p>
                  ) : (
                    <>
                      <p className={`px-1 text-[14px] ${muted}`}>
                        {t("testedOn", { date: formatDay(data.evidence.run_date, zone), runs: data.evidence.runs, model: data.evidence.model })}
                      </p>
                      {data.evidence.conditions.map((c) => (
                        <KV
                          key={c.condition}
                          label={conditionLabel(t, c.condition)}
                          rows={[
                            { label: conditionLabel(t, c.condition), value: t("testedRuns", { valid: c.valid, executed: c.executed }) },
                            { label: t("testedPrecision"), value: fractionText(t, c.detection_precision) },
                            { label: t("testedRecall"), value: fractionText(t, c.primary_recall) },
                            { label: t("testedPolicy"), value: fractionText(t, c.policy_valid_success) },
                            { label: t("testedNoAction"), value: fractionText(t, c.no_action_correctness) },
                          ]}
                        />
                      ))}
                    </>
                  )}
                </Section>
              </div>
            ) : null}
            <ChecksFooter />
          </div>
        )}
      </DataView>
    </Sub>
  )
}

function PhoneSources() {
  const { t, zone } = useI18n()
  const { sources: resource } = useApp()
  return (
    <Sub title={t("moreSources")}>
      <DataView
        resource={resource}
        isEmpty={(d) => d.sources.length === 0}
        empty={
          <Empty icon={Plug} title={t("sourcesEmptyTitle")} body={t("sourcesEmptyBody")}>
            <code className="jc-code" translate="no">
              john connect
            </code>
          </Empty>
        }
      >
        {(data) => {
          const ok = data.sources.filter((x) => x.state === "ok").length
          const failing = data.sources.filter((x) => x.state === "failing").length
          const sorted = [...data.sources].sort((a, b) => stateOrder.indexOf(a.state) - stateOrder.indexOf(b.state))
          return (
            <div className="flex flex-col gap-6">
              <section className={`${card} flex flex-col gap-3 p-4`} aria-label={t("moreSources")} data-testid="source-health">
                <p className={`text-[16px] font-medium ${strong}`}>{t("sourcesSummary", { ok, total: data.sources.length })}</p>
                <div className="flex h-2 gap-1" aria-hidden="true">
                  {sorted.map((x, i) => (
                    <motion.span
                      key={`${x.name}:${x.state}`}
                      className={`flex-1 rounded-full ${segColour[x.state]}`}
                      initial={{ opacity: 0, scaleY: 0.4 }}
                      animate={{ opacity: 1, scaleY: 1 }}
                      transition={{ duration: dur.base, ease: ease.out, delay: Math.min(i, 6) * dur.stagger }}
                    />
                  ))}
                </div>
                <ul className={`flex flex-wrap gap-x-4 gap-y-1 text-[14px] ${muted}`}>
                  {stateOrder.map((state) => {
                    const n = data.sources.filter((x) => x.state === state).length
                    return n === 0 ? null : (
                      <li key={state} className="flex items-center gap-1.5">
                        <span className={`size-2 rounded-full ${segColour[state]}`} aria-hidden="true" />
                        {`${t(sourceKeys[state])} · ${n}`}
                      </li>
                    )
                  })}
                </ul>
              </section>
              {failing > 0 ? (
                <Note icon={TriangleAlert} tone="warning" role="status">
                  {t(failing === 1 ? "sourcesProblem" : "sourcesProblems", { n: failing })}. {t(failing === 1 ? "blindSpot" : "blindSpotMany")}
                </Note>
              ) : null}
              <KitList label={t("moreSources")}>
                {data.sources.map((x) => (
                  <KitRow
                    key={x.name}
                    icon={x.state === "failing" ? TriangleAlert : Plug}
                    tone={x.state === "failing" ? "danger" : "neutral"}
                    title={x.name}
                    subtitle={
                      <>
                        {x.last_sync_at ? t("lastRead", { when: formatInstant(x.last_sync_at, zone) }) : t("neverRead")}
                        {x.problem ? <span className={`block ${strong}`}>{x.problem}</span> : null}
                      </>
                    }
                    trailing={<span className={`shrink-0 text-[14px] font-medium ${toneText[sourceTone[x.state]]}`}>{t(sourceKeys[x.state])}</span>}
                    after={x.fix ? <div className="-mt-1 pr-3.5 pb-3 pl-[58px]"><FixSteps fix={[{ command: x.fix, note: null }]} part={sourceSetupPart(x.name)} /></div> : null}
                  />
                ))}
              </KitList>
              <SourceControls sources={data.sources} />
            </div>
          )
        }}
      </DataView>
    </Sub>
  )
}

function PhoneSettings() {
  const { t } = useI18n()
  const loopback = useLoopback()
  const { theme, setTheme, solid, setSolid, signOut } = useApp()
  return (
    <Sub title={t("settingsTitle")}>
      <Section title={t("theme")}>
        <Segmented
          label={t("theme")}
          value={theme}
          onChange={setTheme}
          options={[
            { value: "dusk", label: t("themeDusk"), icon: Moon },
            { value: "day", label: t("themeDay"), icon: Sun },
          ]}
        />
      </Section>
      <div className={`${card} ${divide} overflow-hidden`}>
        <Setting id="set-solid" title={t("solidSurfaces")} hint={t("solidHint")}>
          <Switch id="set-solid-switch" checked={solid} onChange={setSolid} labelledBy="set-solid" />
        </Setting>
      </div>
      <Section title={t("signOut")}>
        {loopback ? null : <p className={`px-1 text-[14px] ${muted}`}>{t("signOutHint")}</p>}
        <button type="button" className={`${btn.danger} w-full`} onClick={() => void signOut(false)}>
          {t("signOut")}
        </button>
      </Section>
    </Sub>
  )
}

function PhoneAbout() {
  const { t } = useI18n()
  const { me } = useApp()
  return (
    <Sub title={t("aboutTitle")}>
      <DataView resource={me} skeletonRows={1}>
        {(data) => (
          <div className="flex flex-col gap-3">
            <KV
              label={t("aboutTitle")}
              rows={[
                { label: t("appName"), value: `${t("version")} ${data.app_version}` },
                { label: t("build"), value: data.build },
                { label: t("status"), value: data.run_state === "running" ? t("runStateRunning") : t("runStateOther") },
                { label: t("runsOn"), value: whereRan(t, data.provider, data.origin === "lan") },
                { label: t("zone"), value: data.zone },
              ]}
            />
            <p className={`px-1 text-[14px] ${muted}`}>{t("chHistoryNote")}</p>
            {data.minimal_replies ? <p className={`px-1 text-[14px] ${muted}`}>{t("hiddenNote")}</p> : null}
          </div>
        )}
      </DataView>
    </Sub>
  )
}

function PhoneBrowser() {
  const { t } = useI18n()
  const { signOut } = useApp()
  const keeps: Key[] = ["keepsSignIn", "keepsTheme", "keepsSolid", "keepsPlace", "keepsRail"]
  return (
    <Sub title={t("browserTitle")}>
      <Section title={t("browserKeeps")}>
        <KitList label={t("browserKeeps")}>
          {keeps.map((key) => (
            <KitRow key={key} title={t(key)} />
          ))}
        </KitList>
        <p className={`px-1 text-[14px] ${muted}`}>{t("browserNothing")}</p>
      </Section>
      <Section title={t("signOutClear")}>
        <p className={`px-1 text-[14px] ${muted}`}>
          {t("browserForget")}{" "}
          <code className="jc-code" translate="no">
            /forget chat
          </code>
        </p>
        <button type="button" className={`${btn.danger} w-full`} onClick={() => void signOut(true)}>
          {t("signOutClear")}
        </button>
      </Section>
    </Sub>
  )
}

function PhoneAgents() {
  const { t } = useI18n()
  const resource = useResource<Agents>("/agents")
  return (
    <Sub title={t("agentsTitle")} intro={t("activityHint")}>
      <DataView resource={resource} isEmpty={(d) => d.runs.length === 0} empty={<Empty icon={Cpu} title={t("agentsEmptyTitle")} body={t("agentsEmptyBody")} />}>
        {(data) => (
          <section className={`${card} overflow-hidden`} aria-label={t("agentsTitle")} data-testid="activity">
            <ActivityList data={data} />
          </section>
        )}
      </DataView>
    </Sub>
  )
}

export function MoreScreen({ sub }: { sub: MoreSub | null }) {
  const { t } = useI18n()
  const loopback = useLoopback()
  const phone = useLayout() === "phone"
  if (phone && sub === "status") return <PhoneStatus />
  if (phone && sub === "sources") return <PhoneSources />
  if (phone && sub === "settings") return <PhoneSettings />
  if (phone && sub === "about") return <PhoneAbout />
  if (phone && sub === "browser") return <PhoneBrowser />
  if (phone && sub === "agents") return <PhoneAgents />
  if (sub === "devices") return loopback ? <DevicesScreen back={<Back />} /> : <ComputerOnly title={t("moreDevices")} />
  if (sub === "setup") return <SetupScreen />
  if (sub === "status") return <StatusScreen />
  if (sub === "browser") return <BrowserScreen />
  if (sub === "sources") return <SourcesScreen />
  if (sub === "tools") return <ToolsScreen back={<Back />} />
  if (sub === "agents") return <AgentsScreen />
  if (sub === "settings") return <SettingsScreen />
  if (sub === "about") return <AboutScreen />
  return <MoreIndex />
}
