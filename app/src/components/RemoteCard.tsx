import { useCallback, useEffect, useState } from "react"
import { api } from "@/api/client"
import { setup } from "@/api/setup"
import { useI18n } from "@/i18n"
import { HeldCard } from "@/screens/setup/common"
import { useLayout } from "@/lib/layout"
import * as kit from "@/phone/ui"

interface RemoteStatus {
  installed: boolean
  signed_in: boolean
  https_enabled: boolean
  name: string | null
  on: boolean
}
/**
 * "Use the app away from home" (AD-41, under Advanced, desktop only). Self-contained,
 * placed under Setup → Advanced. Turning on or off is a held setup change: the confirmation card
 * shows the exact command and runs it only after the owner's one-use code; the server runs fixed
 * commands, nothing here chooses them.
 */
export function RemoteCard() {
  const phone = useLayout() === "phone"
  const { t } = useI18n()
  const [status, setStatus] = useState<RemoteStatus | null>(null)
  const [held, setHeld] = useState<string | null>(null)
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

  useEffect(() => {
    if (held === null) return
    const timer = setInterval(() => void load(), 3000) // the card does not tell this one it was answered
    return () => clearInterval(timer)
  }, [held, load])

  const ask = async (which: "on" | "off") => {
    setBusy(true)
    setProblem(false)
    try {
      setHeld((await setup.remote(which)).confirmation_id)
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
      {held !== null ? <HeldCard id={held} what={t("remoteRunsThis")} /> : null}
      {status.on ? (
        <button type="button" className={phone ? kit.btn.secondary : "hy-btn min-h-12 lg:min-h-10"} disabled={busy} onClick={() => void ask("off")}>
          {t("remoteTurnOff")}
        </button>
      ) : (
        <button type="button" className={phone ? kit.btn.primary : "hy-btn hy-btn--primary min-h-12 lg:min-h-10"} disabled={busy || !ready} onClick={() => void ask("on")}>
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
