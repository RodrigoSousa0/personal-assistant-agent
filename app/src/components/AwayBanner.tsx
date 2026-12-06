import { WifiOff } from "lucide-react"
import { useI18n } from "@/i18n"
import { formatTime } from "@/lib/format"
import { useAwayFrom } from "@/lib/reach"

/** One calm line for a paired phone that cannot reach its computer: John keeps working there. */
export function AwayBanner() {
  const { t, language, zone } = useI18n()
  const since = useAwayFrom()
  if (since === null) return null
  return (
    <p className="hy-banner hy-banner--warning" role="status" data-testid="away-banner">
      <WifiOff aria-hidden="true" />
      <span className="hy-banner__body">{t("awayBanner", { time: formatTime(since, zone, language) })}</span>
    </p>
  )
}
