import { useCallback, useEffect, useState } from "react"
import { api } from "@/api/client"
import { useI18n } from "@/i18n"

interface RemoteStatus {
  installed: boolean
  signed_in: boolean
  https_enabled: boolean
  name: string | null
  on: boolean
}
interface Held {
  confirmation_id: string
  command: string
}

/**
 * "Use the app away from home" (AD-41, under Advanced, desktop only). Self-contained and not yet
 * placed on the Setup screen. Turning on or off shows the exact command first and runs it only
 * after the owner confirms; the server runs fixed commands, nothing here chooses them.
 */
export function RemoteCard() {
  const { t } = useI18n()
  const [status, setStatus] = useState<RemoteStatus | null>(null)
  const [held, setHeld] = useState<Held | null>(null)
  const [problem, setProblem] = useState(false)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      setStatus(await api<RemoteStatus>("/setup/remote"))
    } catch {
      setStatus(null)
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load])

  const ask = async (which: "on" | "off") => {
    setBusy(true)
    setProblem(false)
    try {
      setHeld(await api<Held>(`/setup/remote/${which}`, { method: "POST", json: {} }))
    } catch {
      setProblem(true)
    } finally {
      setBusy(false)
    }
  }
  const confirm = async () => {
    if (held === null) return
    setBusy(true)
    try {
      await api("/setup/remote/confirm", { method: "POST", json: { confirmation_id: held.confirmation_id } })
      setHeld(null)
      await load()
    } catch {
      setProblem(true)
    } finally {
      setBusy(false)
    }
  }

  if (status === null) return null
  const ready = status.installed && status.signed_in && status.https_enabled
  return (
    <section className="hy-card" aria-labelledby="remote-title" data-testid="remote-card">
      <h2 id="remote-title" className="hy-title">
        {t("remoteTitle")}
      </h2>
      <p className="hy-secondary text-ink">{t("remoteIntro")}</p>
      <ol className="hy-secondary text-ink">
        <li>{t("remoteStepInstall")}</li>
        <li>{t("remoteStepSignIn")}</li>
        <li>{t("remoteStepTurnOn")}</li>
      </ol>
      <ul className="hy-secondary text-ink">
        <li>{status.installed ? t("remoteInstalled") : t("remoteNotInstalled")}</li>
        <li>{status.signed_in ? t("remoteSignedIn") : t("remoteNotSignedIn")}</li>
        <li>{status.https_enabled ? t("remoteHttps") : t("remoteNoHttps")}</li>
      </ul>
      {status.on && status.name !== null ? <p className="hy-secondary text-ink">{t("remoteOnAt", { name: status.name })}</p> : null}
      {held !== null ? (
        <div role="group" aria-label={t("remoteConfirmLabel")}>
          <p className="hy-secondary text-ink">{t("remoteRunsThis")}</p>
          <code>{held.command}</code>
          <button type="button" className="hy-btn hy-btn--primary min-h-12 md:min-h-10" disabled={busy} onClick={() => void confirm()}>
            {t("remoteConfirm")}
          </button>
          <button type="button" className="hy-btn hy-btn--ghost min-h-12 md:min-h-10" onClick={() => setHeld(null)}>
            {t("cancel")}
          </button>
        </div>
      ) : status.on ? (
        <button type="button" className="hy-btn min-h-12 md:min-h-10" disabled={busy} onClick={() => void ask("off")}>
          {t("remoteTurnOff")}
        </button>
      ) : (
        <button type="button" className="hy-btn hy-btn--primary min-h-12 md:min-h-10" disabled={busy || !ready} onClick={() => void ask("on")}>
          {t("remoteTurnOn")}
        </button>
      )}
      {problem ? (
        <p role="alert" className="hy-secondary text-ink">
          {t("remoteFailed")}
        </p>
      ) : null}
    </section>
  )
}
