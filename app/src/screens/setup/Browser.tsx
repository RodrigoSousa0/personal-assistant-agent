import { useId, useState, type FormEvent } from "react"
import { ApiError } from "@/api/client"
import { setup, type Site, type SiteState, type Sites } from "@/api/setup"
import { useResource } from "@/api/useResource"
import { DataView, Switch } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { formatTime } from "@/lib/format"
import { asError, Done, HeldCard, JobFailed, Panel, Problem, SetupPage, useJob, useOnce } from "./common"

// AD-42: the sites John watches for deadlines. The owner signs in in a window John opens on this
// computer; John never sees the password. Everything here sits behind the desktop-only gate in
// Setup.tsx, so a phone never reaches it.

const stateKeys: Record<Exclude<SiteState, "ok">, Key> = {
  signed_out: "browserStateSignedOut",
  layout_changed: "browserStateChanged",
  never_read: "browserStateNever",
}

function statusLine(t: T, site: { state: SiteState; items: number; last_read_at: string | null }, when: string): string {
  if (site.state !== "ok") return t(stateKeys[site.state])
  return t(site.items === 1 ? "browserStateOkOne" : "browserStateOk", { n: site.items, when: site.last_read_at ? when : "–" })
}

function SiteRow({ site, reload }: { site: Site; reload: () => void }) {
  const { t, zone } = useI18n()
  const id = useId()
  const signIn = useJob<unknown>()
  const read = useJob<{ items: number; state: SiteState }>()
  const [watching, setWatching] = useState<boolean | null>(null)
  const [held, setHeld] = useState<string | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const idle = !signIn.busy && !read.busy
  const removing = useOnce()

  const run = async (start: typeof signIn.start, begin: () => ReturnType<typeof setup.siteRead>) => {
    await start(begin)
    reload()
  }
  const watch = async (on: boolean) => {
    setError(null)
    try {
      setWatching((await setup.siteWatch(site.id, on)).watching)
      reload()
    } catch (caught) {
      setError(asError(caught))
    }
  }
  const remove = () =>
    removing.run(async () => {
      setError(null)
      try {
        setHeld((await setup.removeSite(site.id)).confirmation_id)
      } catch (caught) {
        setError(asError(caught))
      }
    })

  const result = read.job?.state === "done" ? read.job.result : null
  const needsSignIn = site.state === "signed_out"
  return (
    <li className="hy-list__row" data-testid={`site-${site.id}`} data-state={site.approved ? site.state : "pending"}>
      <div className="hy-stack w-full gap-3">
        <div className="hy-list__body min-w-0">
          <b id={`${id}-name`}>{site.name}</b>
          <br />
          <span className="hy-meta">{site.host}</span>
          <br />
          <span className="hy-secondary text-ink" data-testid="site-status">
            {site.approved ? statusLine(t, site, formatTime(site.last_read_at ?? "", zone)) : t("browserStatePending")}
          </span>
          {site.approved && site.state === "layout_changed" ? (
            <p className="hy-meta mt-1 max-w-prose" data-testid="site-changed-next">
              {t("browserChangedNext")}
            </p>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            className={`hy-btn min-h-12 lg:min-h-10${needsSignIn ? " hy-btn--primary" : ""}`}
            aria-label={`${t("browserSignIn")}: ${site.name}`}
            disabled={!site.approved || !idle}
            onClick={() => void run(signIn.start, () => setup.siteSignIn(site.id))}
          >
            {signIn.busy ? t("browserSigningIn") : t("browserSignIn")}
          </button>
          <button
            type="button"
            className="hy-btn min-h-12 lg:min-h-10"
            aria-label={`${t("browserCheck")}: ${site.name}`}
            disabled={!site.approved || !idle}
            onClick={() => void run(read.start, () => setup.siteRead(site.id))}
          >
            {read.busy ? t("browserChecking") : t("browserCheck")}
          </button>
          <button type="button" className="hy-btn hy-btn--danger min-h-12 lg:min-h-10" aria-label={`${t("browserRemove")}: ${site.name}`} disabled={removing.busy} onClick={() => void remove()}>
            {t("browserRemove")}
          </button>
          <span className="flex min-h-11 items-center gap-3">
            <Switch
              checked={watching ?? site.watching}
              labelledBy={`${id}-watch ${id}-name`}
              disabled={!site.approved}
              onChange={(on) => void watch(on)}
            />
            <span id={`${id}-watch`} className="hy-secondary">
              {t("browserWatch")}
            </span>
          </span>
        </div>
        {signIn.busy ? <p className="hy-secondary text-ink">{t("browserWindow")}</p> : null}
        {signIn.job?.state === "done" ? <Done>{t("browserSignedDone")}</Done> : null}
        {result ? (
          <Done>
            {result.state === "ok" ? t(result.items === 1 ? "browserCheckedOne" : "browserChecked", { n: result.items }) : t(stateKeys[result.state])}
          </Done>
        ) : null}
        <JobFailed job={signIn.job} />
        <JobFailed job={read.job} />
        <Problem error={signIn.error ?? read.error ?? error} />
        {held ? <HeldCard id={held} what={t("browserWhatRemove", { name: site.name })} /> : null}
      </div>
    </li>
  )
}

const ASSET_LIMIT = 3

/** The host of what the owner typed: a pasted address (`https://leho.example/path`) or a bare host.
 * Parsed structurally with `URL`; a value that is neither goes on as typed, so the server's own
 * check (unchanged) says no. */
export function hostOf(typed: string): string {
  const text = typed.trim()
  for (const candidate of [text, `https://${text}`]) {
    try {
      const { hostname } = new URL(candidate)
      if (hostname !== "") return hostname
    } catch {
      // not an address in this form: try the next
    }
  }
  return text
}

function AddSite() {
  const { t } = useI18n()
  const id = useId()
  const [name, setName] = useState("")
  const [host, setHost] = useState("")
  const [assets, setAssets] = useState("")
  const [held, setHeld] = useState<{ id: string; host: string } | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const once = useOnce()
  const ready = name.trim() !== "" && host.trim() !== ""
  // Extra addresses the page loads its scripts and styles from, split on spaces or commas. The route
  // takes at most three; the rest are named on screen as left out, never dropped silently.
  const typed = assets.split(/[\s,]+/).filter((a) => a !== "")
  const assetHosts = typed.slice(0, ASSET_LIMIT)
  const leftOut = typed.length - assetHosts.length

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready) return
    void once.run(async () => {
      setError(null)
      const address = hostOf(host)
      try {
        const answer = await setup.addSite({ name: name.trim(), host: address, family: "course_deadlines", ...(assetHosts.length > 0 ? { asset_hosts: assetHosts } : {}) })
        setHeld({ id: answer.confirmation_id, host: address })
        setName("")
        setHost("")
        setAssets("")
      } catch (caught) {
        setError(asError(caught))
      }
    })
  }

  return (
    <>
      <Panel label={t("browserAdd")}>
        <form className="hy-stack gap-4" onSubmit={submit}>
          <p className="hy-title">{t("browserAdd")}</p>
          <div className="hy-field">
            <label className="hy-field__label" htmlFor={`${id}-name`}>
              {t("browserName")}
            </label>
            <input id={`${id}-name`} className="hy-input w-full max-w-sm" autoComplete="off" placeholder={t("browserNameExample")} value={name} onChange={(event) => setName(event.target.value)} />
          </div>
          <div className="hy-field">
            <label className="hy-field__label" htmlFor={`${id}-host`}>
              {t("browserAddress")}
            </label>
            <input
              id={`${id}-host`}
              className="hy-input w-full max-w-sm"
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              placeholder={t("browserAddressExample")}
              value={host}
              onChange={(event) => setHost(event.target.value)}
            />
          </div>
          <details>
            <summary className="hy-meta cursor-pointer">{t("browserAssetsMore")}</summary>
            <div className="hy-field mt-3">
              <label className="hy-field__label" htmlFor={`${id}-assets`}>
                {t("browserAssets")}
              </label>
              <input
                id={`${id}-assets`}
                className="hy-input w-full max-w-sm"
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
                placeholder={t("browserAssetsExample")}
                value={assets}
                onChange={(event) => setAssets(event.target.value)}
              />
              <p className="hy-meta">{t("browserAssetsHint")}</p>
              {leftOut > 0 ? (
                <p className="hy-meta text-warning" role="status" data-testid="assets-left-out">
                  {t("browserAssetsExtra", { n: leftOut })}
                </p>
              ) : null}
            </div>
          </details>
          <p className="hy-meta">{t("browserKind")}</p>
          <button type="submit" className="hy-btn hy-btn--primary min-h-12 w-fit lg:min-h-10" disabled={!ready || once.busy}>
            {t("browserAddGo")}
          </button>
          <Problem error={error} />
        </form>
      </Panel>
      {held ? <HeldCard id={held.id} what={t("browserWhatAdd", { host: held.host })} /> : null}
    </>
  )
}

/** More → Setup → School and other sites. */
export function BrowserSetup() {
  const { t } = useI18n()
  const resource = useResource<Sites>("/setup/browser")
  return (
    <SetupPage title={t("setupBrowser")} hint={t("setupBrowserHint")}>
      <DataView resource={resource} isEmpty={(d) => d.sites.length === 0} empty={<p className="hy-secondary">{t("browserNone")}</p>}>
        {(data) => (
          <section className="hy-glass hy-glass--card max-w-3xl overflow-clip" aria-label={t("browserSites")}>
            <div className="jc-panel-head border-b border-line">
              <p className="hy-meta">{t("browserNoPassword")}</p>
            </div>
            <ul className="hy-list">
              {data.sites.map((site) => (
                <SiteRow key={site.id} site={site} reload={resource.retry} />
              ))}
            </ul>
          </section>
        )}
      </DataView>
      <AddSite />
    </SetupPage>
  )
}
