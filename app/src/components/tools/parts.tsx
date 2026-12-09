import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react"
import type { ChatAnswer } from "@/api/types"
import { tryLine } from "@/api/toolLines"
import { ConfirmationCard } from "@/components/ConfirmationCard"
import { Waiting } from "@/components/Waiting"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { useActions } from "@/state/actions"
import { useLayout } from "@/lib/layout"
import * as kit from "@/phone/ui"

/**
 * One command line at a time, through the chat route like every other control (AD-40 rule 1). The
 * reply the router gave stays on screen as text, and a `held` or proposed answer shows the existing
 * confirmation card for its item, so a change that needs the owner's code is never decided here.
 */
export function useToolLine() {
  const actions = useActions()
  const [reply, setReply] = useState<string | null>(null)
  const [heldId, setHeldId] = useState<string | null>(null)
  const send = async (line: string): Promise<ChatAnswer | null> => {
    const answer = await actions.run(line, undefined, { quiet: true })
    if (answer === null) return null
    setReply(answer.kind === "command" ? answer.reply : null)
    setHeldId(answer.kind === "held" ? answer.confirmation_id : null)
    return answer
  }
  return { ...actions, send, reply, heldId, off: !actions.enabled || actions.busy }
}

/** The router's answer to a list or detail command: its own words, kept as written. */
export function ReplyText({ text }: { text: string | null }) {
  const { t } = useI18n()
  const phone = useLayout() === "phone"
  // The answer is drawn under the whole section, often below the button's fold: bring it into view
  // when it arrives, so the button visibly did something.
  const box = useRef<HTMLElement>(null)
  useEffect(() => {
    if (text) box.current?.scrollIntoView?.({ block: "nearest" })
  }, [text])
  if (text === null || text === "") return null
  return (
    <figure ref={box} className="hy-stack gap-1">
      <figcaption className={phone ? kit.label : "hy-meta"}>{t("tcReply")}</figcaption>
      <pre className={phone ? "whitespace-pre-wrap break-words rounded-kit-md bg-kit-muted p-3 text-[14px] text-kit-fg" : "hy-secondary whitespace-pre-wrap break-words border border-line p-3 text-ink"} role="status">
        {text}
      </pre>
    </figure>
  )
}

/** The confirmation a held or proposed command made, as the same card Today and Chat show. */
export function HeldCard({ id }: { id: string | null }) {
  const { confirmations } = useApp()
  const item = id === null ? undefined : confirmations.data?.items.find((i) => i.id === id)
  return item ? <ConfirmationCard item={item} /> : null
}

/** What stands in for the controls when the route is waiting or the session is a `lan` one. */
export function Unavailable({ lan, waiting }: { lan: boolean; waiting: boolean }) {
  if (lan) return <Waiting feature="lan" />
  return waiting ? <Waiting feature="commands" command="/tools" /> : null
}

export const btn = "hy-btn hy-btn--sm min-h-12 min-w-12 lg:min-h-8 md:min-w-0"

/** The tool buttons' class: the console's small button, or the kit's pill on a phone. */
export function useToolBtn(): string {
  return useLayout() === "phone" ? kit.btn.secondary : btn
}

export interface ToolField {
  label: string
  hint?: string
  optional?: boolean
}

export interface ToolButton {
  label: string
  /** Builds the line from the field values; throws (an `ApiError`) for a value the router refuses. */
  build: (values: string[]) => string
  /** Asked once before sending, for a change that cannot be undone. */
  confirm?: string
  confirmLabel?: string
}

/**
 * Fields that name the thing (the router's list is text, so the owner types the name as the list
 * shows it) and one button per verb. A button stays off until its line is one the router accepts.
 */
export function ToolForm(props: { legend: string; fields: ToolField[]; buttons: ToolButton[]; send: (line: string) => void; disabled: boolean }) {
  const { t } = useI18n()
  const base = useId()
  const phone = useLayout() === "phone"
  const [values, setValues] = useState<string[]>(() => props.fields.map(() => ""))
  const [armed, setArmed] = useState<number | null>(null)
  const lineOf = (button: ToolButton) => tryLine(() => button.build(values))
  const press = (index: number) => {
    const button = props.buttons[index]
    const line = button ? lineOf(button) : null
    if (!button || line === null) return
    if (button.confirm && armed !== index) return setArmed(index)
    setArmed(null)
    props.send(line)
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    press(0)
  }
  const anyHint = props.fields.some((f) => f.hint)
  const nothingToSend = !props.disabled && props.buttons.every((b) => lineOf(b) === null)
  const armedButton = armed === null ? undefined : props.buttons[armed]
  return (
    <form className="hy-stack gap-2" onSubmit={submit} aria-label={props.legend}>
      <div className="hy-row items-start gap-2">
        {props.fields.map((field, i) => (
          <span key={field.label} className="hy-stack min-w-0 flex-1 gap-1 basis-40">
            <label className={phone ? kit.label : "hy-meta"} htmlFor={`${base}-${i}`}>
              {field.label}
              {field.optional ? ` (${t("tcOptional")})` : ""}
            </label>
            <input
              id={`${base}-${i}`}
              className={phone ? kit.input : "hy-input h-12 min-w-0 md:h-10"}
              autoComplete="off"
              spellCheck={false}
              maxLength={2048}
              aria-describedby={field.hint ? `${base}-${i}-hint` : undefined}
              value={values[i] ?? ""}
              onChange={(event) => {
                setValues(values.map((v, j) => (j === i ? event.target.value : v)))
                setArmed(null)
              }}
            />
            {field.hint ? (
              <span id={`${base}-${i}-hint`} className={phone ? `text-[14px] ${kit.muted}` : "hy-meta"}>
                {field.hint}
              </span>
            ) : anyHint ? (
              // Reserves the hint row so fields side by side keep their inputs on one line.
              <span aria-hidden="true" className={phone ? `text-[14px] ${kit.muted}` : "hy-meta"}>
                &nbsp;
              </span>
            ) : null}
          </span>
        ))}
      </div>
      <div className="hy-row gap-2">
        {props.buttons.map((button, i) => (
          <button
            key={button.label}
            type={i === 0 ? "submit" : "button"}
            className={phone ? kit.btn.secondary : btn}
            disabled={props.disabled || lineOf(button) === null}
            onClick={i === 0 ? undefined : () => press(i)}
          >
            {button.label}
          </button>
        ))}
      </div>
      {nothingToSend ? <p className={phone ? `text-[14px] ${kit.muted}` : "hy-meta"}>{t("tcFillFirst")}</p> : null}
      {armedButton ? (
        <p className={phone ? `${kit.card} flex flex-wrap items-center gap-2 p-4 [&>button]:flex-1` : "hy-banner hy-banner--warning w-auto"} role="alert">
          <span className={phone ? `w-full text-[16px] leading-[22px] ${kit.strong}` : "hy-banner__body"}>{armedButton.confirm}</span>
          <button type="button" className={phone ? kit.btn.danger : `${btn} hy-btn--danger`} disabled={props.disabled} onClick={() => press(armed ?? 0)}>
            {armedButton.confirmLabel ?? armedButton.label}
          </button>
          <button type="button" className={phone ? kit.btn.secondary : btn} onClick={() => setArmed(null)}>
            {t("cancel")}
          </button>
        </p>
      ) : null}
    </form>
  )
}

/** A titled card; the id ties the heading to the region for screen readers. */
export function ToolSection(props: { id: string; title: string; hint?: string; children: ReactNode }) {
  const phone = useLayout() === "phone"
  return (
    <section className={phone ? `${kit.card} flex flex-col gap-3 p-4` : "hy-glass hy-glass--card hy-stack max-w-3xl gap-3 p-4 md:p-5"} aria-labelledby={props.id}>
      <div className="hy-stack gap-1">
        <h2 className={phone ? `text-[16px] font-semibold ${kit.strong}` : "hy-title"} id={props.id}>
          {props.title}
        </h2>
        {props.hint ? <p className={phone ? `text-[14px] ${kit.muted}` : "hy-meta"}>{props.hint}</p> : null}
      </div>
      {props.children}
    </section>
  )
}
