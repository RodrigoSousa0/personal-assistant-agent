import { useId, useState, type FormEvent } from "react"
import { command } from "@/api/harness"
import type { Task } from "@/api/types"
import { useI18n } from "@/i18n"
import { useActions } from "@/state/actions"
import { Waiting } from "./Waiting"

/** A snooze offers three ways: 3 hours, tomorrow morning, or the owner's own words on one line. */
function SnoozeMenu({ id, disabled, describedBy }: { id: string; disabled: boolean; describedBy?: string }) {
  const { t } = useI18n()
  const actions = useActions()
  const [open, setOpen] = useState(false)
  const [other, setOther] = useState(false)
  const [words, setWords] = useState("")
  const menuId = useId()

  const pick = (text: string) => {
    setOpen(false)
    setOther(false)
    setWords("")
    void actions.run(text)
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (words.trim() !== "") pick(command.snoozeWords(id, words))
  }

  return (
    <span className="relative inline-flex flex-col gap-2">
      <button
        type="button"
        className="hy-btn hy-btn--sm min-h-12 md:min-h-0"
        disabled={disabled}
        aria-describedby={describedBy}
        aria-expanded={open}
        aria-controls={menuId}
        onClick={() => setOpen(!open)}
      >
        {t("snooze")}
      </button>
      {open ? (
        <span id={menuId} role="group" aria-label={t("snoozeFor")} className="hy-row gap-2">
          <button type="button" className="hy-chip min-h-12 md:min-h-9" onClick={() => pick(command.snooze(id, "3h"))}>
            {t("snooze3h")}
          </button>
          <button type="button" className="hy-chip min-h-12 md:min-h-9" onClick={() => pick(command.snooze(id, "tomorrow"))}>
            {t("snoozeTomorrow")}
          </button>
          <button type="button" className="hy-chip min-h-12 md:min-h-9" aria-pressed={other} onClick={() => setOther(!other)}>
            {t("snoozeOther")}
          </button>
        </span>
      ) : null}
      {open && other ? (
        <form className="hy-row gap-2" onSubmit={submit}>
          <input
            className="hy-input h-12 md:h-10"
            aria-label={t("snoozeWords")}
            placeholder={t("snoozeWordsHint")}
            maxLength={120}
            value={words}
            onChange={(event) => setWords(event.target.value)}
          />
          <button type="submit" className="hy-btn hy-btn--sm min-h-12 md:min-h-0" disabled={words.trim() === ""}>
            {t("snooze")}
          </button>
        </form>
      ) : null}
    </span>
  )
}

/**
 * The buttons that follow a task's state: a suggestion gets Accept and Dismiss, every other open
 * state Done and Snooze. They send the router's command through the harness. While the commands
 * route is waiting they are disabled and point at the line that says so; in a `lan` session they
 * are not drawn at all (the screen says "Do this on the computer." once).
 */
export function TaskActions(props: {
  task: Pick<Task, "id" | "handle" | "state">
  /** Show the commands line under the buttons (the detail does; a list shows it once). */
  hint?: boolean
  /** The id of a commands line that is on the screen already. */
  describedBy?: string
}) {
  const actions = useActions()
  const { t } = useI18n()
  const own = useId()
  if (actions.lan) return null
  const hintId = props.describedBy ?? (props.hint ? own : undefined)
  const disabled = !actions.enabled || actions.busy
  const send = (text: string) => void actions.run(text)
  const id = props.task.id
  return (
    <div className="hy-stack gap-2">
      <div className="hy-row gap-2">
        {props.task.state === "proposed" ? (
          <>
            <button type="button" className="hy-btn hy-btn--primary hy-btn--sm min-h-12 md:min-h-0" disabled={disabled} aria-describedby={hintId} onClick={() => send(command.accept(id))}>
              {t("accept")}
            </button>
            <button type="button" className="hy-btn hy-btn--sm min-h-12 md:min-h-0" disabled={disabled} aria-describedby={hintId} onClick={() => send(command.dismiss(id))}>
              {t("dismiss")}
            </button>
          </>
        ) : (
          <>
            <button type="button" className="hy-btn hy-btn--sm min-h-12 md:min-h-0" disabled={disabled} aria-describedby={hintId} onClick={() => send(command.done(id))}>
              {t("done")}
            </button>
            <SnoozeMenu id={id} disabled={disabled} describedBy={hintId} />
          </>
        )}
      </div>
      {props.hint && actions.waiting ? <Waiting feature="commands" handle={props.task.handle} id={own} /> : null}
    </div>
  )
}
