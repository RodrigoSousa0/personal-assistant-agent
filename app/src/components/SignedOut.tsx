import { Lock } from "lucide-react"
import { useI18n } from "@/i18n"

/**
 * The one screen every 401 leads to (VectorLab "Form (auth)": a centred card with the logo and one
 * task). There is no form and no password: the sign-in link comes from `john app` on the computer.
 */
export function SignedOut() {
  const { t } = useI18n()
  const marker = "\u0000"
  const [before = "", after = ""] = t("signedOutBody", { command: marker }).split(marker)
  return (
    <div className="jc-empty-field grid min-h-dvh place-items-center bg-[var(--canvas)] p-4">
      <main className="hy-glass hy-glass--card hy-stack w-full max-w-md gap-5 p-6 md:p-8" aria-labelledby="signed-out-title">
        <div className="flex items-center gap-3">
          <span className="john-mark" aria-hidden="true">
            J
          </span>
          <p className="hy-label" translate="no">
            {t("appName")}
          </p>
        </div>
        <hr className="hy-divider" />
        <div className="hy-stack gap-2">
          <span className="hy-empty__icon" aria-hidden="true">
            <Lock />
          </span>
          <h1 className="hy-title" id="signed-out-title">
            {t("signedOutTitle")}
          </h1>
          <p className="hy-secondary text-ink">
            {before}
            <code className="hy-kbd font-mono" translate="no">
              john app
            </code>
            {after}
          </p>
          <p className="hy-meta">{t("signedOutNote")}</p>
        </div>
      </main>
    </div>
  )
}
