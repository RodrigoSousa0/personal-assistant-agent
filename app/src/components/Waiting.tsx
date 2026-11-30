import { MonitorSmartphone } from "lucide-react"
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
 * never invented data. APP-7: one quiet inline badge (a "Soon" tag and the sentence), never a dashed
 * box, so it cannot be mistaken for an error. A `lan` note says where to do it instead, so it gets
 * a device mark, not the tag. `handle` is the task handle the commands line builds its example from;
 * `command` replaces the whole example.
 */
export function Waiting(props: { feature: WaitingFeature; handle?: string; command?: string; id?: string; className?: string }) {
  const { t } = useI18n()
  const lan = props.feature === "lan" || props.feature === "lanApproval"
  const marker = "\u0000"
  const command = props.command ?? `/done ${props.handle ?? "#…"}`
  const text = t(keys[props.feature], { command: marker })
  const [before = "", after = ""] = text.split(marker)
  return (
    <p id={props.id} role="status" data-waiting={props.feature} className={`jc-soon w-fit ${props.className ?? ""}`}>
      {lan ? <MonitorSmartphone aria-hidden="true" /> : <span className="jc-soon__tag">{t("soon")}</span>}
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
