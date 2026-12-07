import { MoreHorizontal } from "lucide-react"
import { useId, useState, type KeyboardEvent } from "react"
import { toolLine } from "@/api/toolLines"
import { useI18n } from "@/i18n"
import { useChat } from "@/state/chat"
import { HeldCard, ReplyText, ToolForm, useToolBtn, useToolLine } from "./tools/parts"

const chipClass = "hy-chip min-h-12 md:min-h-8"

/**
 * The chat's own controls (APP-7a): Stop while John is answering, and a small menu with New
 * conversation, "Tell John it got something wrong" and Help. Each sends the router's line through
 * the chat route, so Telegram and the terminal give the same result. Nothing is drawn in a `lan`
 * session or while the commands route is waiting (the chat says so itself).
 */
export function ChatControls({ answering }: { answering: boolean }) {
  const btn = useToolBtn()
  const { t } = useI18n()
  const line = useToolLine()
  const [open, setOpen] = useState(false)
  const [correcting, setCorrecting] = useState(false)
  const menu = useId()
  const chat = useChat()
  if (line.lan || line.waiting) return null
  const close = () => {
    setOpen(false)
    setCorrecting(false)
  }
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Escape" || !open) return
    event.stopPropagation()
    close()
    document.getElementById(`${menu}-toggle`)?.focus()
  }
  const direct = (label: string, text: string) => (
    <button type="button" className={chipClass} disabled={line.off} onClick={() => void line.send(text)}>
      {label}
    </button>
  )
  return (
    <div className="hy-stack gap-2" onKeyDown={onKey}>
      <div className="flex items-center justify-end gap-2">
        {answering ? (
          <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.stop())}>
            {t("chStop")}
          </button>
        ) : null}
        <button
          type="button"
          id={`${menu}-toggle`}
          className={`${btn} px-2`}
          aria-label={t("chOptions")}
          aria-expanded={open}
          aria-controls={menu}
          onClick={() => (open ? close() : setOpen(true))}
        >
          <MoreHorizontal aria-hidden="true" />
        </button>
      </div>
      {open ? (
        <div id={menu} className="hy-stack gap-2" role="group" aria-label={t("chOptions")}>
          <div className="hy-row gap-2">
            <button
              type="button"
              className={chipClass}
              disabled={line.off}
              onClick={() =>
                void line.send(toolLine.newChat()).then((answer) => {
                  if (answer?.kind === "command" && answer.executed) chat.startNew()
                })
              }
            >
              {t("chNew")}
            </button>
            <button type="button" className={chipClass} aria-pressed={correcting} onClick={() => setCorrecting(!correcting)}>
              {t("chCorrect")}
            </button>
            {direct(t("chHelp"), toolLine.help())}
          </div>
          {correcting ? (
            <ToolForm
              legend={t("chCorrect")}
              fields={[{ label: t("chCorrectField") }]}
              disabled={line.off}
              send={(text) => void line.send(text)}
              buttons={[{ label: t("chCorrectSend"), build: ([v = ""]) => toolLine.correct(v) }]}
            />
          ) : null}
          <ReplyText text={line.reply} />
          <HeldCard id={line.heldId} />
        </div>
      ) : null}
    </div>
  )
}
