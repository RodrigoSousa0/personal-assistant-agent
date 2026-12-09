import { CircleCheck, CircleX, Download, Stethoscope } from "lucide-react"
import { useEffect, useId, useState, type FormEvent } from "react"
import { ApiError } from "@/api/client"
import { exportMemory, setup, type ServiceState, type SetupSettings, type UpdateState } from "@/api/setup"
import { useResource } from "@/api/useResource"
import { Badge, DataView, Text } from "@/components/ui"
import { formatTime } from "@/lib/format"
import { useI18n } from "@/i18n"
import { asError, Done, HeldCard, JobFailed, Panel, Problem, SetupPage, useJob, useOnce } from "./common"

const AIRPORT = /^[A-Z]{3}$/

function SettingsForm({ data }: { data: SetupSettings }) {
  const { t } = useI18n()
  const id = useId()
  const [airport, setAirport] = useState(data.home_airport ?? "")
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const code = airport.trim().toUpperCase()
  const valid = AIRPORT.test(code)
  const once = useOnce()

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!valid) return
    void once.run(async () => {
      setSaved(false)
      setError(null)
      try {
        await setup.saveSettings({ home_airport: code })
        setSaved(true)
      } catch (caught) {
        setError(asError(caught))
      }
    })
  }

  return (
    <Panel label={t("setupSettings")}>
      <form className="hy-stack gap-4" onSubmit={submit}>
        <div className="hy-field">
          <label className="hy-field__label" htmlFor={`${id}-air`}>
            {t("setupAirport")}
          </label>
          <p className="hy-field__help" id={`${id}-air-hint`}>
            {t("setupAirportHint")}
          </p>
          <input
            id={`${id}-air`}
            className="hy-input w-32 uppercase"
            maxLength={3}
            autoComplete="off"
            spellCheck={false}
            aria-invalid={code !== "" && !valid}
            aria-describedby={`${id}-air-hint`}
            value={airport}
            onChange={(event) => {
              setAirport(event.target.value)
              setSaved(false)
            }}
          />
          {code !== "" && !valid ? <p className="hy-field__error">{t("setupAirportInvalid")}</p> : null}
        </div>
        <Problem error={error} />
        <button type="submit" className="hy-btn hy-btn--primary min-h-12 w-fit lg:min-h-10" disabled={!valid || once.busy}>
          {t("setupSave")}
        </button>
        {saved ? <Done>{t("setupSaved")}</Done> : null}
      </form>
    </Panel>
  )
}

/** The home airport John uses when it looks for flights. */
export function SettingsSetup() {
  const { t } = useI18n()
  const resource = useResource<SetupSettings>("/setup/settings")
  return (
    <SetupPage title={t("setupSettings")} hint={t("setupSettingsHint")}>
      {/* The form takes the first answer; later re-reads must not overwrite what the owner types. */}
      <DataView resource={resource}>{(data) => <SettingsForm data={data} />}</DataView>
    </SetupPage>
  )
}

/** Doctor: the same checks as `john doctor`, run as a job. */
export function DoctorSetup() {
  const { t } = useI18n()
  const run = useJob<{ checks: { name: string; ok: boolean; detail: string }[] }>()
  const checks = run.job?.state === "done" ? run.job.result?.checks ?? [] : []
  return (
    <SetupPage title={t("setupDoctor")} hint={t("setupDoctorHint")}>
      <Panel label={t("setupDoctor")}>
        <button type="button" className="hy-btn hy-btn--primary min-h-12 w-fit lg:min-h-10" disabled={run.busy} onClick={() => void run.start(setup.doctor)}>
          <Stethoscope aria-hidden="true" />
          {run.busy ? t("setupChecking") : t("setupDoctorRun")}
        </button>
        {checks.length > 0 ? (
          <ul className="hy-list overflow-clip border border-line" aria-label={t("setupDoctorResults")}>
            {checks.map((check) => (
              <li key={check.name} className="hy-list__row items-start px-3">
                <span className={`hy-list__icon${check.ok ? "" : " hy-list__icon--warning"}`} aria-hidden="true">
                  {check.ok ? <CircleCheck /> : <CircleX />}
                </span>
                <div className="hy-list__body min-w-0">
                  <b>
                    <Text value={check.name} />
                  </b>
                  <br />
                  <span className="hy-meta">
                    <Text value={check.detail} />
                  </span>
                </div>
                <Badge tone={check.ok ? "positive" : "warning"}>{check.ok ? t("setupCheckOk") : t("setupCheckFix")}</Badge>
              </li>
            ))}
          </ul>
        ) : null}
        <JobFailed job={run.job} />
        <Problem error={run.error} />
      </Panel>
    </SetupPage>
  )
}

/** Backups: make one (it is verified as it is written) and verify any backup file by its path. */
export function BackupSetup() {
  const { t } = useI18n()
  const id = useId()
  const make = useJob<{ path: string; verified: boolean }>()
  const verify = useJob<{ ok: boolean; detail: string }>()
  const [path, setPath] = useState("")
  const made = make.job?.state === "done" ? make.job.result : null
  useEffect(() => {
    if (made) setPath(made.path)
  }, [made])
  const checked = verify.job?.state === "done" ? verify.job.result : null
  return (
    <SetupPage title={t("setupBackups")} hint={t("setupBackupsHint")}>
      <Panel label={t("setupBackupMake")}>
        <button type="button" className="hy-btn hy-btn--primary min-h-12 w-fit lg:min-h-10" disabled={make.busy} onClick={() => void make.start(setup.backup)}>
          {make.busy ? t("setupWorking") : t("setupBackupMake")}
        </button>
        {made ? (
          <Done>
            {t(made.verified ? "setupBackupMadeVerified" : "setupBackupMade")}{" "}
            <span className="break-all" translate="no">
              {made.path}
            </span>
          </Done>
        ) : null}
        <JobFailed job={make.job} />
        <Problem error={make.error} />
      </Panel>
      <Panel label={t("setupBackupVerify")}>
        <form
          className="hy-field"
          onSubmit={(event) => {
            event.preventDefault()
            void verify.start(() => setup.verifyBackup(path.trim()))
          }}
        >
          <label className="hy-field__label" htmlFor={id}>
            {t("setupBackupPath")}
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <input id={id} className="hy-input min-w-0 flex-1 basis-64" autoComplete="off" spellCheck={false} value={path} onChange={(event) => setPath(event.target.value)} />
            <button type="submit" className="hy-btn min-h-12 lg:min-h-10" disabled={verify.busy || path.trim() === ""}>
              {verify.busy ? t("setupChecking") : t("setupBackupVerify")}
            </button>
          </div>
        </form>
        {checked ? (
          checked.ok ? (
            <Done>
              <Text value={checked.detail} />
            </Done>
          ) : (
            <Problem text={checked.detail} />
          )
        ) : null}
        <JobFailed job={verify.job} />
        <Problem error={verify.error} />
      </Panel>
    </SetupPage>
  )
}

/** The Windows service that starts John AI when the owner signs in; both changes go through the card. */
export function ServiceSetup() {
  const { t } = useI18n()
  const resource = useResource<ServiceState>("/setup/service")
  const [held, setHeld] = useState<{ id: string; action: "install" | "uninstall" } | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const once = useOnce()
  const change = (action: "install" | "uninstall") =>
    once.run(async () => {
      setError(null)
      try {
        setHeld({ id: (await setup.service(action)).confirmation_id, action })
      } catch (caught) {
        setError(asError(caught))
      }
    })
  return (
    <SetupPage title={t("setupService")} hint={t("setupServiceHint")}>
      <DataView resource={resource}>
        {(data) => (
          <Panel label={t("setupService")}>
            <p className="hy-secondary flex flex-wrap items-center gap-2 text-ink" data-testid="service-state">
              {data.installed ? t("setupServiceInstalled") : t("setupServiceNotInstalled")}
              {data.state ? <Badge tone={data.state === "running" ? "positive" : undefined}>{data.state}</Badge> : null}
            </p>
            <button
              type="button"
              className={`hy-btn min-h-12 w-fit lg:min-h-10 ${data.installed ? "hy-btn--danger" : "hy-btn--primary"}`}
              disabled={once.busy}
              onClick={() => void change(data.installed ? "uninstall" : "install")}
            >
              {data.installed ? t("setupServiceUninstall") : t("setupServiceInstall")}
            </button>
            <Problem error={error} />
          </Panel>
        )}
      </DataView>
      {held ? <HeldCard id={held.id} what={t(held.action === "install" ? "setupWhatServiceInstall" : "setupWhatServiceUninstall")} /> : null}
    </SetupPage>
  )
}

/**
 * Update: the check is a read; the update itself is confirmed on the card. The contract says the
 * confirmed update then runs as a job but names no way to learn that job's id, so the screen reads
 * the check again after the answer (the card's answer refreshes every open read).
 */
export function UpdateSetup() {
  const { t, zone } = useI18n()
  const [checkedAt, setCheckedAt] = useState<string | null>(null)
  const resource = useResource<UpdateState>("/setup/update", null)
  const [held, setHeld] = useState<string | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const once = useOnce()
  const update = () =>
    once.run(async () => {
      setError(null)
      try {
        setHeld((await setup.update()).confirmation_id)
      } catch (caught) {
        setError(asError(caught))
      }
    })
  return (
    <SetupPage title={t("setupUpdate")} hint={t("setupUpdateHint")}>
      <DataView resource={resource}>
        {(data) => (
          <Panel label={t("setupUpdate")}>
            <dl className="hy-kv">
              <dt>{t("setupUpdateCurrent")}</dt>
              <dd>{data.current}</dd>
              <dt>{t("setupUpdateAvailable")}</dt>
              <dd>{data.available ?? t("setupUpdateNone")}</dd>
            </dl>
            {data.available ? (
              <button type="button" className="hy-btn hy-btn--primary min-h-12 w-fit lg:min-h-10" disabled={once.busy} onClick={() => void update()}>
                {t("setupUpdateRun", { version: data.available })}
              </button>
            ) : (
              <Done>{t("setupUpToDate")}</Done>
            )}
            <button type="button" className="hy-btn min-h-12 w-fit lg:min-h-10" onClick={() => void resource.retry().then(() => setCheckedAt(new Date().toISOString()))}>
              {t("setupUpdateCheck")}
            </button>
            {checkedAt ? <p className="hy-meta" role="status">{t("setupCheckedAt", { time: formatTime(checkedAt, zone) })}</p> : null}
            <Problem error={error} />
          </Panel>
        )}
      </DataView>
      {held ? <HeldCard id={held} what={t("setupWhatUpdate")} /> : null}
    </SetupPage>
  )
}

/** Memory export: a Markdown file of what John remembers, saved by the browser. */
export function ExportSetup() {
  const { t } = useI18n()
  const [file, setFile] = useState<{ url: string; name: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  useEffect(() => () => {
    if (file) URL.revokeObjectURL(file.url)
  }, [file])
  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      setFile(await exportMemory())
    } catch (caught) {
      setError(asError(caught))
    } finally {
      setBusy(false)
    }
  }
  return (
    <SetupPage title={t("setupExport")} hint={t("setupExportHint")}>
      <Panel label={t("setupExport")}>
        <button type="button" className="hy-btn hy-btn--primary min-h-12 w-fit lg:min-h-10" disabled={busy} onClick={() => void run()}>
          {busy ? t("setupWorking") : t("setupExportRun")}
        </button>
        {file ? (
          <a href={file.url} download={file.name} className="hy-btn min-h-12 w-fit lg:min-h-10" data-testid="export-link">
            <Download aria-hidden="true" />
            {t("setupExportSave", { name: file.name })}
          </a>
        ) : null}
        <Problem error={error} />
      </Panel>
    </SetupPage>
  )
}
