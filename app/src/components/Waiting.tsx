import { MonitorSmartphone } from "lucide-react"
import { useI18n } from "@/i18n"
import { Details } from "./ui"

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
 * What a control shows until its route answers: one quiet, honest sentence in the app's two
 * languages, never invented data and never a badge, so it cannot be mistaken for an error and the
 * dead control is simply not drawn. A `lan` note says where to do it instead, with a device mark.
 * The Telegram command that does the same today is literal data, so it sits under "Details";
 * `handle` is the task handle it is built from, `command` replaces it.
 */
export function Waiting(props: { feature: WaitingFeature; handle?: string; command?: string; id?: string; className?: string }) {
  const { t } = useI18n()
  const lan = props.feature === "lan" || props.feature === "lanApproval"
  const command = props.feature === "commands" || props.feature === "memory" ? (props.command ?? `/done ${props.handle ?? "#…"}`) : null
  return (
    <div id={props.id} role="status" data-waiting={props.feature} className={`jc-soon w-fit ${props.className ?? ""}`}>
      <p className="flex items-start gap-2">
        {lan ? <MonitorSmartphone aria-hidden="true" className="mt-1" /> : null}
        <span>{t(keys[props.feature])}</span>
      </p>
      {command ? (
        <Details>
          <p>
            {t("waitInTelegram")}{" "}
            <code className="hy-kbd jc-code" translate="no">
              {command}
            </code>
          </p>
        </Details>
      ) : null}
    </div>
  )
}
