import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from "react"
import { command } from "@/api/harness"
import type { Task } from "@/api/types"
import { useI18n } from "@/i18n"
import { useLayout } from "@/lib/layout"
import { btn as kit } from "@/phone/ui"
import { useActions } from "@/state/actions"
import { Waiting } from "./Waiting"

const desk = "hy-btn hy-btn--sm min-h-12 md:min-h-8"

/** A snooze offers three ways: 3 hours, tomorrow morning, or the owner's own words on one line.
 * Escape closes the choices and gives focus back to Snooze. */
function SnoozeMenu({ id, disabled, describedBy }: { id: string; disabled: boolean; describedBy?: string }) {
  const { t } = useI18n()
  const phone = useLayout() === "phone"
  const button = phone ? `${kit.secondary} w-full` : desk
  const chip = phone ? kit.chip : "hy-chip min-h-12 md:min-h-8"
  const actions = useActions()
  const [open, setOpen] = useState(false)
  const [other, setOther] = useState(false)
  const [words, setWords] = useState("")
  const menuId = useId()
  const wordsId = useId()
  const root = useRef<HTMLSpanElement>(null)

  const close = () => {
    setOpen(false)
    setOther(false)
    setWords("")
  }
  const pick = (text: string) => {
    close()
    void actions.run(text)
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (words.trim() !== "") pick(command.snoozeWords(id, words))
  }
  // The popover covers the rows below, so a press anywhere else puts it away.
  useEffect(() => {
    if (!open) return
    const away = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) close()
    }
    document.addEventListener("pointerdown", away)
    return () => document.removeEventListener("pointerdown", away)
  }, [open])
  const onKey = (event: KeyboardEvent<HTMLSpanElement>) => {
    if (event.key === "Escape" && open) {
      event.stopPropagation()
      close()
      document.getElementById(`${menuId}-toggle`)?.focus()
    }
  }

  return (
    <span ref={root} className={`relative ${phone ? "flex" : "inline-flex"}`} onKeyDown={onKey}>
      <button
        type="button"
        id={`${menuId}-toggle`}
        className={button}
        disabled={disabled}
        aria-describedby={describedBy}
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => (open ? close() : setOpen(true))}
      >
        {t("snooze")}
      </button>
      {/* A popover over the rows below, so opening it never pushes the list around. */}
      {open ? (
        <span className="jc-popover hy-stack gap-2">
          <span id={menuId} role="group" aria-label={t("snoozeFor")} className="hy-row gap-2">
            <button type="button" className={chip} onClick={() => pick(command.snooze(id, "3h"))}>
              {t("snooze3h")}
            </button>
            <button type="button" className={chip} onClick={() => pick(command.snooze(id, "tomorrow"))}>
              {t("snoozeTomorrow")}
            </button>
            <button type="button" className={chip} aria-pressed={other} onClick={() => setOther(!other)}>
              {t("snoozeOther")}
            </button>
          </span>
        {other ? (
          <form className="hy-stack gap-1" onSubmit={submit}>
            <label className="hy-meta" htmlFor={wordsId}>
              {t("snoozeWords")}
            </label>
            <span className="hy-row flex-nowrap gap-2">
              <input
                id={wordsId}
                className="hy-input h-12 min-w-0 md:h-10"
                placeholder={t("snoozeWordsHint")}
                maxLength={120}
                autoComplete="off"
                value={words}
                onChange={(event) => setWords(event.target.value)}
              />
              <button type="submit" className={button} disabled={words.trim() === ""}>
                {t("snooze")}
              </button>
            </span>
          </form>
        ) : null}
        </span>
      ) : null}
    </span>
  )
}

/**
 * The buttons that follow a task's state: a suggestion gets Yes and Not needed (accept, dismiss),
 * every other open state Done and Later (done, snooze). They send the router's command through the harness. While the
 * commands route is waiting they are not drawn and the detail says so once; in a `lan`
 * session they are not drawn at all (the screen says "Do this on the computer." once).
 *
 * `variant="focus"` is the screen's one job (the focus card, the task detail): its first button is
 * the accent-filled primary. In a list every row's buttons stay quiet, so the accent keeps meaning
 * "the next thing to do".
 */
export function TaskActions(props: {
  task: Pick<Task, "id" | "handle" | "state">
  /** Show the commands line under the buttons (the detail does; a list shows it once). */
  hint?: boolean
  /** The id of a commands line that is on the screen already. */
  describedBy?: string
  variant?: "row" | "focus"
}) {
  const actions = useActions()
  const { t } = useI18n()
  const own = useId()
  const phone = useLayout() === "phone"
  if (actions.lan) return null
  // A dead control is not drawn: until the route answers, the detail says so once in words.
  if (actions.waiting) return props.hint ? <Waiting feature="commands" handle={props.task.handle} id={own} /> : null
  const hintId = props.describedBy ?? (props.hint ? own : undefined)
  const disabled = !actions.enabled || actions.busy
  const send = (text: string) => void actions.run(text)
  const id = props.task.id
  // A phone draws the kit's full-width pills (src/phone/ui); a computer keeps the console's buttons.
  const button = phone ? kit.secondary : desk
  const first = props.variant === "focus" ? (phone ? kit.primary : `${desk} hy-btn--primary`) : button
  return (
    <div className="hy-stack gap-2">
      <div className={phone ? "flex gap-2 [&>*]:flex-1" : "hy-row gap-2"}>
        {props.task.state === "proposed" ? (
          <>
            <button type="button" className={first} disabled={disabled} aria-describedby={hintId} onClick={() => send(command.accept(id))}>
              {t("accept")}
            </button>
            <button type="button" className={button} disabled={disabled} aria-describedby={hintId} onClick={() => send(command.dismiss(id))}>
              {t("dismiss")}
            </button>
          </>
        ) : (
          <>
            <button type="button" className={first} disabled={disabled} aria-describedby={hintId} onClick={() => send(command.done(id))}>
              {t("done")}
            </button>
            <SnoozeMenu id={id} disabled={disabled} describedBy={hintId} />
          </>
        )}
      </div>
    </div>
  )
}
