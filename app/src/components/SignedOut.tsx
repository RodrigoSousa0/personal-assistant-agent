import { Lock, QrCode, Smartphone, type LucideIcon } from "lucide-react"
import type { ReactNode } from "react"
import { wasUnpaired } from "@/api/device"
import { useI18n } from "@/i18n"

/** The centred card of the screens before the app (VectorLab "Form (auth)"): the logo and one task.
 * Shared by the sign-in screen, the "no longer paired" screen and the phone's pairing page. */
export function AuthCard(props: { icon: LucideIcon; title: string; children: ReactNode }) {
  const { t } = useI18n()
  const Icon = props.icon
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
            <Icon />
          </span>
          <h1 className="hy-title" id="signed-out-title">
            {props.title}
          </h1>
          {props.children}
        </div>
      </main>
    </div>
  )
}

// `john app`'s sign-in link is taken only on this computer's own address (the app server listens on
// 127.0.0.1); on any other address, the home network's or the tailnet's, the app is a phone's.
const THIS_COMPUTER = new Set(["127.0.0.1", "localhost", "[::1]"])

/**
 * The one screen every 401 leads to. There is no form and no password: the sign-in link comes from
 * `john app` on the computer. A phone whose pairing was refused says so, and how to pair again; a
 * phone never paired at this address (an app installed before pairing, or opened at the tailnet's
 * address) says where its code is.
 */
export function SignedOut() {
  const { t } = useI18n()
  if (wasUnpaired()) {
    return (
      <AuthCard icon={Smartphone} title={t("unpairedTitle")}>
        <p className="hy-secondary text-ink">{t("unpairedBody")}</p>
      </AuthCard>
    )
  }
  if (!THIS_COMPUTER.has(window.location.hostname)) {
    return (
      <AuthCard icon={QrCode} title={t("pairNoCodeTitle")}>
        <p className="hy-secondary text-ink">{t("pairNoCodeBody")}</p>
      </AuthCard>
    )
  }
  const marker = "\u0000"
  const [before = "", after = ""] = t("signedOutBody", { command: marker }).split(marker)
  return (
    <AuthCard icon={Lock} title={t("signedOutTitle")}>
      <p className="hy-secondary text-ink">
        {before}
        <code className="hy-kbd jc-code" translate="no">
          john app
        </code>
        {after}
      </p>
      <p className="hy-meta">{t("signedOutNote")}</p>
    </AuthCard>
  )
}
