import { MoreHorizontal } from "lucide-react"
import { useState, type KeyboardEvent } from "react"
import { toolLine } from "@/api/toolLines"
import { useI18n } from "@/i18n"
import { useLayout } from "@/lib/layout"
import { useChat } from "@/state/chat"
import { HeldCard, ReplyText, ToolForm, useToolBtn, useToolLine } from "./tools/parts"

const deskChip = "hy-chip min-h-12 lg:min-h-8"
// The kit's chip, filled so the menu reads apart from the outlined suggestions under it.
const phoneChip = "h-11 shrink-0 rounded-full bg-kit-muted px-3.5 text-[14px] font-medium text-kit-fg whitespace-nowrap transition-colors active:bg-kit-border aria-pressed:bg-kit-primary aria-pressed:text-kit-primary-fg disabled:opacity-40"

/**
 * The chat's own controls (APP-7a): Stop while John is answering, and a small menu with New
 * conversation, "Tell John it got something wrong" and Help. Each sends the router's line through
 * the chat route, so Telegram and the terminal give the same result. Nothing is drawn in a `lan`
 * session or while the commands route is waiting (the chat says so itself).
 */
export function ChatControls({ answering, open, onClose, menu }: { answering: boolean; open: boolean; onClose: () => void; menu: string }) {
  const btn = useToolBtn()
  const { t } = useI18n()
  const line = useToolLine()
  const chat = useChat()
  const chipClass = useLayout() === "phone" ? phoneChip : deskChip
  if (line.lan || line.waiting) return null
  // Nothing to draw: the toggle lives in the composer, so an idle chat has no empty row here.
  if (!answering && !open) return null
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Escape" || !open) return
    event.stopPropagation()
    onClose()
    document.getElementById(`${menu}-toggle`)?.focus()
  }
  return (
    <div className="hy-stack gap-2" onKeyDown={onKey}>
      {answering ? (
        <div className="flex items-center justify-end gap-2">
          <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.stop())}>
            {t("chStop")}
          </button>
        </div>
      ) : null}
      {open ? <Menu id={menu} line={line} chipClass={chipClass} onNew={chat.startNew} /> : null}
    </div>
  )
}

/** The open menu. Its own component, so a half-typed correction goes when the menu closes, however it closed. */
function Menu({ id, line, chipClass, onNew }: { id: string; line: ReturnType<typeof useToolLine>; chipClass: string; onNew: () => void }) {
  const { t } = useI18n()
  const [correcting, setCorrecting] = useState(false)
  return (
    <div id={id} className="hy-stack gap-2" role="group" aria-label={t("chOptions")}>
      <div className="hy-row gap-2">
        <button
          type="button"
          className={chipClass}
          disabled={line.off}
          onClick={() =>
            void line.send(toolLine.newChat()).then((answer) => {
              if (answer?.kind === "command" && answer.executed) onNew()
            })
          }
        >
          {t("chNew")}
        </button>
        <button type="button" className={chipClass} aria-pressed={correcting} onClick={() => setCorrecting(!correcting)}>
          {t("chCorrect")}
        </button>
        <button type="button" className={chipClass} disabled={line.off} onClick={() => void line.send(toolLine.help())}>
          {t("chHelp")}
        </button>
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
  )
}

/** The chat menu's toggle, a leading icon button inside the composer (where a messenger keeps its
 * "more" action), so the menu opens just above the field it acts on. */
export function ChatOptionsToggle({ open, onToggle, menu }: { open: boolean; onToggle: () => void; menu: string }) {
  const { t } = useI18n()
  const line = useToolLine()
  const phone = useLayout() === "phone"
  if (line.lan || line.waiting) return null
  return (
    <button
      type="button"
      id={`${menu}-toggle`}
      className={
        phone
          ? "grid size-11 shrink-0 place-items-center rounded-full text-kit-muted-fg transition-colors active:bg-kit-muted aria-expanded:bg-kit-muted aria-expanded:text-kit-fg [&>svg]:size-5"
          : "hy-btn hy-btn--ghost hy-btn--icon"
      }
      aria-label={t("chOptions")}
      aria-expanded={open}
      aria-controls={open ? menu : undefined}
      onClick={onToggle}
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) {
          event.stopPropagation()
          onToggle()
        }
      }}
    >
      <MoreHorizontal aria-hidden="true" />
    </button>
  )
}
