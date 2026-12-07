import { useId, useState, type KeyboardEvent } from "react"
import type { Task } from "@/api/types"
import { toolLine } from "@/api/toolLines"
import { useI18n } from "@/i18n"
import { useLayout } from "@/lib/layout"
import { btn as kit } from "@/phone/ui"
import { btn, HeldCard, ReplyText, ToolForm, useToolLine } from "./tools/parts"

type Choice = "due" | "rename" | "remind" | "wait" | "steps"


/**
 * The one "Change" menu of a task (APP-7a, AD-40 rule 1). The choices open below the buttons, never
 * inside their row, so opening it moves nothing. Each form sends the router's own line through the
 * chat route; the reply stays as text and a held answer shows the existing confirmation card.
 */
export function TaskChange({ task }: { task: Pick<Task, "id" | "state"> }) {
  const { t } = useI18n()
  const line = useToolLine()
  const [open, setOpen] = useState(false)
  const [choice, setChoice] = useState<Choice | null>(null)
  const panel = useId()
  const phone = useLayout() === "phone"
  const chipClass = phone ? kit.chip : "hy-chip min-h-12 md:min-h-8"
  if (line.lan || line.waiting) return null
  const id = task.id
  const send = (text: string) => void line.send(text)
  const close = () => {
    setOpen(false)
    setChoice(null)
  }
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Escape" || !open) return
    event.stopPropagation()
    close()
    document.getElementById(`${panel}-toggle`)?.focus()
  }
  const chip = (next: Choice, label: string) => (
    <button type="button" className={chipClass} aria-pressed={choice === next} onClick={() => setChoice(choice === next ? null : next)}>
      {label}
    </button>
  )
  const direct = (label: string, text: string) => (
    <button type="button" className={chipClass} disabled={line.off} onClick={() => send(text)}>
      {label}
    </button>
  )
  const form = (legend: string, label: string, button: string, build: (value: string) => string, hint?: string) => (
    <ToolForm
      legend={legend}
      fields={[{ label, hint }]}
      disabled={line.off}
      send={send}
      buttons={[{ label: button, build: ([v = ""]) => build(v) }]}
    />
  )

  return (
    <div className="hy-stack gap-2" onKeyDown={onKey}>
      <button
        type="button"
        id={`${panel}-toggle`}
        className={phone ? `${kit.secondary} w-full` : `${btn} w-fit`}
        aria-expanded={open}
        aria-controls={open ? panel : undefined}
        onClick={() => (open ? close() : setOpen(true))}
      >
        {t("tkChange")}
      </button>
      {open ? (
        <div id={panel} className="hy-stack gap-3" role="group" aria-label={t("tkChangeGroup")}>
          <div className="hy-row gap-2">
            {chip("due", t("tkDue"))}
            {chip("rename", t("tkRename"))}
            {chip("remind", t("tkRemind"))}
            {task.state === "waiting_external" ? direct(t("tkStopWaiting"), toolLine.resumeTask(id)) : chip("wait", t("tkWait"))}
            {chip("steps", t("tkSteps"))}
            {direct(t("tkShowPlan"), toolLine.plan(id))}
          </div>
          {choice === "due" ? form(t("tkDue"), t("tkDueField"), t("tkSave"), (v) => toolLine.due(id, v), t("tkWhenHint")) : null}
          {choice === "remind" ? form(t("tkRemind"), t("tkRemindField"), t("tkSave"), (v) => toolLine.remind(id, v), t("tkWhenHint")) : null}
          {choice === "wait" ? form(t("tkWait"), t("tkWaitField"), t("tkWait"), (v) => toolLine.wait(id, v), t("tkWaitHint")) : null}
          {choice === "rename" ? form(t("tkRename"), t("tkRenameField"), t("tkSave"), (v) => toolLine.rename(id, v)) : null}
          {choice === "steps" ? (
            <>
              <ToolForm
                legend={t("tkSteps")}
                fields={[{ label: t("tkStepNumber") }]}
                disabled={line.off}
                send={send}
                buttons={[
                  { label: t("tkStepDone"), build: ([n = ""]) => toolLine.stepMark(id, n, "done") },
                  { label: t("tkStepSkip"), build: ([n = ""]) => toolLine.stepMark(id, n, "skip") },
                ]}
              />
              {form(t("tkStepAdd"), t("tkStepNew"), t("tkStepAdd"), (v) => toolLine.stepAdd(id, v))}
            </>
          ) : null}
          <ReplyText text={line.reply} />
          <HeldCard id={line.heldId} />
        </div>
      ) : null}
    </div>
  )
}
