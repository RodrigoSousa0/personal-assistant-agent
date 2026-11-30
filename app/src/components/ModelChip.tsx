import { Cpu } from "lucide-react"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"

/** Where John's answers come from: the provider from `/me` (the status route carries no model name),
 * as the quiet model chip of the AI input. */
export function ModelChip() {
  const { t } = useI18n()
  const { me } = useApp()
  const model = me.data?.provider === "anthropic" ? t("modelClaude") : t("modelLocal")
  return (
    <span className="jc-model" title={t("modelChip", { model })}>
      <Cpu aria-hidden="true" />
      {model}
    </span>
  )
}
