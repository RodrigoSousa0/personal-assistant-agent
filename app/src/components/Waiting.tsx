import { Hourglass, MonitorSmartphone } from "lucide-react"
import { useI18n } from "@/i18n"

export type WaitingFeature = "chat" | "commands" | "memory" | "approvals" | "checks" | "lan" | "lanApproval"

const keys = {
  chat: "waitChat",
  commands: "waitCommands",
  memory: "waitMemory",
  approvals: "waitApprovals",
  checks: "waitChecks",
  lan: "refLan",
  lanApproval: "refLanApproval",
} as const

/**
 * What a control shows until its route answers: a fixed, honest line in the app's two languages,
 * never invented data. It looks unlike the error state (a calm note, not an alert). `handle` is the
 * task handle the commands line builds its example from; `command` replaces the whole example.
 */
export function Waiting(props: { feature: WaitingFeature; handle?: string; command?: string; id?: string; className?: string }) {
  const { t } = useI18n()
  const lan = props.feature === "lan" || props.feature === "lanApproval"
  const Icon = lan ? MonitorSmartphone : Hourglass
  const marker = "\u0000"
  const command = props.command ?? `/done ${props.handle ?? "#…"}`
  const text = t(keys[props.feature], { command: marker })
  const [before = "", after = ""] = text.split(marker)
  return (
    <p
      id={props.id}
      role="status"
      data-waiting={props.feature}
      className={`hy-meta john-note flex items-start gap-2 rounded-lg px-3 py-2 ${props.className ?? ""}`}
    >
      <Icon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
      <span>
        {before}
        {props.feature === "commands" || props.feature === "memory" ? (
          <code className="hy-kbd font-mono" translate="no">
            {command}
          </code>
        ) : null}
        {after}
      </span>
    </p>
  )
}
