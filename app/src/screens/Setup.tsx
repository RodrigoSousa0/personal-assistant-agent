import { RemoteCard } from "@/components/RemoteCard"
import {
  ArchiveRestore,
  ArrowLeft,
  Brain,
  Globe,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleDashed,
  CircleSlash,
  Download,
  KeyRound,
  Mail,
  MessageCircle,
  MessagesSquare,
  Monitor,
  Plane,
  Puzzle,
  RefreshCw,
  Send,
  Stethoscope,
  Wrench,
  X,
  type LucideIcon,
} from "lucide-react"
import { useId, useState } from "react"
import type { Onboarding } from "@/api/setup"
import { useResource } from "@/api/useResource"
import { Badge, DataView, PageTitle, Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { useLayout } from "@/lib/layout"
import { hrefFor, useRoute } from "@/lib/route"
import { card, Fold, List as KitList, muted, Note, Row as KitRow, Section, strong, Tile, toneText } from "@/phone/ui"
import { BrowserSetup } from "./setup/Browser"
import { GoogleSetup, TelegramSetup, WhatsAppChats, WhatsAppPair } from "./setup/Connect"
import { KeysSetup, McpSetup } from "./setup/Keys"
import { BackupSetup, DoctorSetup, ExportSetup, ServiceSetup, SettingsSetup, UpdateSetup } from "./setup/Maintain"
import { ThinksSetup } from "./setup/Thinks"
import { setupHref } from "./setup/common"

// More → Setup (AD-40 rule 2, APP-7c): everything `john onboard` and the maintenance commands do,
// on the computer only. A paired phone never sees the entry; the server refuses it anyway.

const screens = {
  google: GoogleSetup,
  whatsapp: WhatsAppPair,
  "whatsapp-chats": WhatsAppChats,
  telegram: TelegramSetup,
  thinks: ThinksSetup,
  browser: BrowserSetup,
  settings: SettingsSetup,
  doctor: DoctorSetup,
  backups: BackupSetup,
  update: UpdateSetup,
  export: ExportSetup,
  keys: KeysSetup,
  mcp: McpSetup,
  service: ServiceSetup,
} as const
type Part = keyof typeof screens

/** The four things everyone sets up (AD-40 rule 0), each with the `john onboard` sections that say
 * whether it is done. "Where John thinks" is done when either model section is. */
const essentials: { part: Part; title: Key; hint: Key; go: Key; icon: LucideIcon; sections: string[]; any?: true }[] = [
  { part: "google", title: "setupEssentialEmail", hint: "setupEssentialEmailHint", go: "setupEssentialEmailGo", icon: Mail, sections: ["google", "sources"] },
  { part: "whatsapp", title: "setupEssentialWhatsApp", hint: "setupEssentialWhatsAppHint", go: "setupEssentialWhatsAppGo", icon: MessageCircle, sections: ["whatsapp"] },
  { part: "telegram", title: "setupEssentialTelegram", hint: "setupEssentialTelegramHint", go: "setupEssentialTelegramGo", icon: Send, sections: ["telegram"] },
  { part: "thinks", title: "setupEssentialThinks", hint: "setupEssentialThinksHint", go: "setupEssentialThinksGo", icon: Brain, sections: ["model", "claude"], any: true },
]

/** Everything else, behind Advanced (collapsed by default). */
const advanced: { part: Part; title: Key; hint: Key; icon: LucideIcon }[] = [
  { part: "whatsapp-chats", title: "setupWhatsAppChats", hint: "setupWhatsAppChatsShort", icon: MessagesSquare },
  { part: "settings", title: "setupSettings", hint: "setupSettingsShort", icon: Plane },
  { part: "keys", title: "setupKeys", hint: "setupKeysShort", icon: KeyRound },
  { part: "mcp", title: "setupMcp", hint: "setupMcpShort", icon: Puzzle },
  { part: "service", title: "setupService", hint: "setupServiceShort", icon: Monitor },
  { part: "backups", title: "setupBackups", hint: "setupBackupsShort", icon: ArchiveRestore },
  { part: "update", title: "setupUpdate", hint: "setupUpdateShort", icon: RefreshCw },
  { part: "doctor", title: "setupDoctor", hint: "setupDoctorShort", icon: Stethoscope },
  { part: "export", title: "setupExport", hint: "setupExportShort", icon: Download },
]

/** Where each `john onboard` section is done in the app; a section not listed has no screen. */
const sectionScreen: Record<string, Part> = {
  settings: "settings",
  doctor: "doctor",
  model: "thinks",
  telegram: "telegram",
  claude: "thinks",
  google: "google",
  sources: "google",
  whatsapp: "whatsapp",
  web: "keys",
  travel: "settings",
  autostart: "service",
}

const stateIcon = { done: CircleCheck, todo: CircleDashed, blocked: CircleSlash } as const
const stateKey = { done: "setupStateDone", todo: "setupStateTodo", blocked: "setupStateBlocked" } as const
const stateTone = { done: "positive", todo: "warning", blocked: undefined } as const

/** Done, to do, or `null` when the server names none of the essential's sections. */
function essentialState(data: Onboarding, sections: string[], any?: true): "done" | "todo" | null {
  const found = data.sections.filter((s) => sections.includes(s.name))
  if (found.length === 0) return null
  const done = any ? found.some((s) => s.state === "done") : found.every((s) => s.state === "done")
  return done ? "done" : "todo"
}

/** The demo runs on made-up data and cannot reach Google: its sign-in is not offered there. */
const shownEssentials = (mode?: string) => essentials.filter((e) => !(mode === "fixture" && e.part === "google"))

const essentialStates = (data: Onboarding, mode?: string) => shownEssentials(mode).map((e) => essentialState(data, e.sections, e.any))

/** How many essentials are still to do; the hub rows, the hub title and Today's banner agree on it. */
export function essentialsLeft(data: Onboarding | null, mode?: string): number {
  return data ? essentialStates(data, mode).filter((s) => s === "todo").length : 0
}

function Essentials({ data }: { data: Onboarding }) {
  const { t } = useI18n()
  const mode = useApp().me.data?.mode
  const rows = shownEssentials(mode)
  const states = essentialStates(data, mode)
  const left = essentialsLeft(data, mode)
  const next = states.indexOf("todo")
  return (
    <section className="hy-glass hy-glass--card max-w-3xl overflow-clip" aria-labelledby="setup-essentials" data-testid="setup-essentials">
      <div className="jc-panel-head border-b border-line">
        <h2 className="hy-title" id="setup-essentials">
          {left === 0 ? t("setupAllDone") : t(left === 1 ? "setupStepsLeftOne" : "setupStepsLeft", { n: left })}
        </h2>
      </div>
      <ol className="hy-list">
        {rows.map(({ part, title, hint, go, icon: Icon }, index) => {
          const state = states[index] ?? null
          const action = t(state === "done" ? "setupChange" : go)
          return (
            <li key={part} className="hy-list__row flex-wrap items-center gap-3 py-4" data-state={state ?? "unknown"}>
              <span className={`hy-list__icon${state === "todo" ? " hy-list__icon--warning" : ""}`} aria-hidden="true">
                {state === "done" ? <CircleCheck /> : <Icon />}
              </span>
              <div className="hy-list__body min-w-0 flex-1 basis-48">
                <b>{t(title)}</b>{" "}
                {state ? <Badge tone={stateTone[state]}>{t(stateKey[state])}</Badge> : null}
                <br />
                <span className="hy-meta">{t(hint)}</span>
              </div>
              <a
                href={setupHref(part)}
                className={`hy-btn min-h-12 w-full justify-center px-5 sm:w-auto ${index === next ? "hy-btn--primary" : ""}`}
                aria-label={state === "done" ? `${action}: ${t(title)}` : undefined}
              >
                {action}
              </a>
            </li>
          )
        })}
      </ol>
      {mode === "fixture" ? <p className="hy-meta border-t border-line px-4 py-3">{t("setupFixtureGoogle")}</p> : null}
    </section>
  )
}

function AllSteps({ data }: { data: Onboarding }) {
  const { t } = useI18n()
  return (
    <section className="hy-glass hy-glass--card overflow-clip" aria-labelledby="setup-steps" data-testid="setup-steps">
      <div className="jc-panel-head border-b border-line">
        <h3 className="hy-title" id="setup-steps">
          {t("setupAllSteps")}
        </h3>
      </div>
      <ul className="hy-list">
        {data.sections
          .filter((s) => s.name !== "next")
          .map((section) => {
            const Icon = stateIcon[section.state]
            const part = sectionScreen[section.name]
            return (
              <li key={section.name} className="hy-list__row flex-wrap items-center gap-3" data-state={section.state}>
                <span className={`hy-list__icon${section.state === "todo" ? " hy-list__icon--warning" : ""}`} aria-hidden="true">
                  <Icon />
                </span>
                <div className="hy-list__body min-w-0">
                  <b>
                    <Text value={section.title} />
                  </b>
                  {section.next ? (
                    <>
                      <br />
                      <span className="hy-meta">
                        <Text value={section.next} />
                      </span>
                    </>
                  ) : null}
                </div>
                <Badge tone={stateTone[section.state]}>{t(stateKey[section.state])}</Badge>
                {part && section.state !== "done" ? (
                  <a href={setupHref(part)} className="hy-btn hy-btn--sm min-h-12 md:min-h-8" aria-label={t("setupOpenSection", { title: section.title })}>
                    {t("setupOpen")}
                  </a>
                ) : null}
              </li>
            )
          })}
      </ul>
    </section>
  )
}

function Advanced({ data }: { data: Onboarding | null }) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const id = useId()
  return (
    <section className="hy-stack max-w-3xl gap-3" aria-label={t("setupGroupAdvanced")}>
      <button
        type="button"
        className="hy-btn hy-btn--ghost -ml-2 min-h-12 w-fit flex-wrap px-2 text-left md:min-h-10"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen(!open)}
      >
        {open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
        <span className="font-medium">{t("setupGroupAdvanced")}</span>
        <span className="hy-meta">{t("setupAdvancedHint")}</span>
      </button>
      {open ? (
        <div id={id} className="hy-stack gap-4">
          <nav className="hy-glass hy-glass--card hy-cells" aria-label={t("setupAdvancedList")}>
            {advanced.map(({ part, title, hint, icon: Icon }) => (
              <a key={part} href={setupHref(part)} className="hy-cellrow min-h-14 text-sm">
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
          <RemoteCard />
          {data ? <AllSteps data={data} /> : null}
        </div>
      ) : null}
    </section>
  )
}

/** The fifth row, apart from the four essentials: nobody has to set it up. */
function SitesRow() {
  const { t } = useI18n()
  return (
    <nav className="hy-glass hy-glass--card hy-cells max-w-3xl" aria-label={t("setupBrowser")}>
      <a href={setupHref("browser")} className="hy-cellrow min-h-14 text-sm">
        <span className="hy-cellrow__icon">
          <Globe aria-hidden="true" />
        </span>
        <span className="hy-cellrow__text">
          <span className="font-medium">{t("setupBrowser")}</span>
          <span className="hy-meta">{t("setupBrowserShort")}</span>
        </span>
        <ChevronRight aria-hidden="true" />
      </a>
    </nav>
  )
}

/** The Setup hub on a phone, on the kit: the four essentials, then the sites row and Advanced. */
function PhoneHub({ resource }: { resource: ReturnType<typeof useResource<Onboarding>> }) {
  const { t } = useI18n()
  const mode = useApp().me.data?.mode
  const back = (
    <a href={hrefFor("more")} className="hy-btn hy-btn--ghost jc-back -ml-2 min-h-12 w-fit px-2">
      <ArrowLeft aria-hidden="true" />
      {t("more")}
    </a>
  )
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        {back}
        <PageTitle>{t("setupTitle")}</PageTitle>
        <p className={`text-[14px] ${muted}`}>{t("setupHubHint")}</p>
      </div>
      <DataView resource={resource} skeletonRows={4}>
        {(data) => {
          const rows = shownEssentials(mode)
          const states = essentialStates(data, mode)
          const left = essentialsLeft(data, mode)
          return (
            <div data-testid="setup-essentials">
              <Section title={left === 0 ? t("setupAllDone") : t(left === 1 ? "setupStepsLeftOne" : "setupStepsLeft", { n: left })}>
                <KitList>
                  {rows.map(({ part, title, hint, icon }, index) => {
                    const state = states[index] ?? null
                    return (
                      <KitRow
                        key={part}
                        href={setupHref(part)}
                        icon={state === "done" ? CircleCheck : icon}
                        tone={state === "done" ? "positive" : state === "todo" ? "warning" : "neutral"}
                        title={t(title)}
                        subtitle={t(hint)}
                        trailing={state ? <span className={`shrink-0 text-[13px] font-medium ${toneText[stateTone[state] ?? "neutral"]}`}>{t(stateKey[state])}</span> : null}
                      />
                    )
                  })}
                </KitList>
                {mode === "fixture" ? <p className={`px-1 text-[13px] ${muted}`}>{t("setupFixtureGoogle")}</p> : null}
              </Section>
            </div>
          )
        }}
      </DataView>
      <KitList label={t("setupBrowser")}>
        <KitRow href={setupHref("browser")} icon={Globe} title={t("setupBrowser")} subtitle={t("setupBrowserShort")} />
      </KitList>
      <Section title={t("setupGroupAdvanced")}>
        <p className={`-mt-1 px-1 text-[13px] ${muted}`}>{t("setupAdvancedHint")}</p>
        <KitList label={t("setupAdvancedList")}>
          {advanced.map(({ part, title, hint, icon }) => (
            <KitRow key={part} href={setupHref(part)} icon={icon} title={t(title)} subtitle={t(hint)} />
          ))}
        </KitList>
      </Section>
      <RemoteCard />
      {resource.data ? (
        <Fold label={t("setupAllSteps")}>
          <AllSteps data={resource.data} />
        </Fold>
      ) : null}
    </div>
  )
}

function Hub() {
  const { t } = useI18n()
  const resource = useResource<Onboarding>("/setup/onboarding")
  if (useLayout() === "phone") return <PhoneHub resource={resource} />
  return (
    <>
      <a href={hrefFor("more")} className="hy-btn hy-btn--ghost jc-back -ml-2 min-h-12 w-fit px-2 md:min-h-10">
        <ArrowLeft aria-hidden="true" />
        {t("more")}
      </a>
      <PageTitle>{t("setupTitle")}</PageTitle>
      <p className="hy-secondary -mt-2 max-w-[60ch]">{t("setupHubHint")}</p>
      <DataView resource={resource} skeletonRows={4}>
        {(data) => <Essentials data={data} />}
      </DataView>
      <SitesRow />
      <Advanced data={resource.data} />
    </>
  )
}

/** A More page that opens on the computer only (Setup, Devices): off it, the way back and where to
 * do it. */
export function ComputerOnly({ title }: { title: string }) {
  const { t } = useI18n()
  if (useLayout() === "phone")
    return (
      <div className="flex flex-col gap-6">
        <div className="flex flex-col gap-1">
          <a href={hrefFor("more")} className="hy-btn hy-btn--ghost jc-back -ml-2 min-h-12 w-fit px-2">
            <ArrowLeft aria-hidden="true" />
            {t("more")}
          </a>
          <PageTitle>{title}</PageTitle>
        </div>
        <Note icon={Wrench} role="status">
          {t("setupDesktopOnly")}
        </Note>
      </div>
    )
  return (
    <>
      <a href={hrefFor("more")} className="hy-btn hy-btn--ghost jc-back -ml-2 min-h-12 w-fit px-2 md:min-h-10">
        <ArrowLeft aria-hidden="true" />
        {t("more")}
      </a>
      <PageTitle>{title}</PageTitle>
      <p className="hy-banner max-w-3xl" role="status">
        <Wrench aria-hidden="true" />
        <span className="hy-banner__body">{t("setupDesktopOnly")}</span>
      </p>
    </>
  )
}

/** More → Setup and its screens. Off the computer it only says where to do it. */
export function SetupScreen() {
  const { t } = useI18n()
  const { part } = useRoute()
  const loopback = useApp().me.data?.origin === "loopback"
  if (!loopback) return <ComputerOnly title={t("setupTitle")} />
  const Part = part && Object.hasOwn(screens, part) ? screens[part as Part] : null
  return Part ? <Part /> : <Hub />
}

// Hidden until the page reloads; the app keeps no other store (build.test.ts).
let bannerHidden = false

/** Today's first-run line while an essential is still to do: computer only, hidden until reload
 * once dismissed. A server without the setup routes answers 404 and the line never shows. */
export function SetupBanner() {
  const { t } = useI18n()
  const loopback = useApp().me.data?.origin === "loopback"
  const [dismissed, setDismissed] = useState(bannerHidden)
  const resource = useResource<Onboarding>(loopback && !dismissed ? "/setup/onboarding" : null)
  const left = essentialsLeft(resource.data, useApp().me.data?.mode)
  const phone = useLayout() === "phone"
  if (!loopback || dismissed || left === 0) return null
  const hide = () => {
    bannerHidden = true
    setDismissed(true)
  }
  // A phone: KokonutUI's inline alert, a quiet card row rather than a tinted band.
  if (phone)
    return (
      <aside className={`${card} flex items-center gap-3 py-2.5 pr-1.5 pl-3`} aria-label={t("setupBannerLabel")} data-testid="setup-banner">
        <Tile icon={Wrench} tone="warning" />
        <a href={setupHref()} className="min-w-0 flex-1">
          <span className={`block text-[14px] font-medium ${strong}`}>{t("setupBannerGo")}</span>
          <span className={`block text-[13px] ${muted}`}>{t(left === 1 ? "setupBannerOne" : "setupBanner", { n: left })}</span>
        </a>
        <button type="button" className={`grid size-11 shrink-0 place-items-center rounded-full ${muted} hover:bg-zinc-100 dark:hover:bg-white/[0.06]`} aria-label={t("setupBannerHide")} onClick={hide}>
          <X aria-hidden="true" className="size-4" />
        </button>
      </aside>
    )
  return (
    <aside className="hy-banner hy-banner--warning items-center" aria-label={t("setupBannerLabel")} data-testid="setup-banner">
      <Wrench aria-hidden="true" />
      <span className="hy-banner__body">
        {t(left === 1 ? "setupBannerOne" : "setupBanner", { n: left })}{" "}
        <a href={setupHref()} className="font-medium underline underline-offset-2">
          {t("setupBannerGo")}
        </a>
      </span>
      <button
        type="button"
        className="hy-btn hy-btn--ghost hy-btn--icon size-11 shrink-0 md:size-9"
        aria-label={t("setupBannerHide")}
        onClick={hide}
      >
        <X aria-hidden="true" />
      </button>
    </aside>
  )
}
