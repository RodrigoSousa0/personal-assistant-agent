import { Lock } from "lucide-react"
import { useI18n } from "@/i18n"

/** The one screen every 401 leads to: no form and no password, only where to start. */
export function SignedOut() {
  const { t } = useI18n()
  const marker = "\u0000"
  const [before = "", after = ""] = t("signedOutBody", { command: marker }).split(marker)
  return (
    <div className="hy-backdrop grid min-h-dvh place-items-center bg-[url(/hyaline/backdrops/dusk-grid.svg)] bg-cover p-4 day:bg-[url(/hyaline/backdrops/day-grid.svg)]">
      <main className="hy-glass hy-glass--card hy-empty w-full max-w-md">
        <span className="hy-empty__icon">
          <Lock aria-hidden="true" />
        </span>
        <h1 className="hy-title">{t("signedOutTitle")}</h1>
        <p className="hy-secondary text-ink">
          {before}
          <code className="hy-kbd font-mono">john app</code>
          {after}
        </p>
      </main>
    </div>
  )
}
