import { KeyRound } from "lucide-react"
import { useRef, type ClipboardEvent, type KeyboardEvent } from "react"
import { displayCode } from "@/api/harness"
import type { CodeAnswer } from "@/api/types"
import { useI18n } from "@/i18n"
import { useCountdown } from "@/lib/useNow"

const LENGTH = 6

/** Six boxes for the app code (Hyaline PinInput). It accepts letters and digits, in any case, and
 * a pasted code; the server ignores case, spaces and hyphens. */
export function CodeInput(props: { value: string; onChange: (value: string) => void; label: string; disabled?: boolean }) {
  const { t } = useI18n()
  const refs = useRef<(HTMLInputElement | null)[]>([])
  const chars = Array.from({ length: LENGTH }, (_, i) => props.value[i] ?? "")

  const set = (index: number, text: string) => {
    const next = chars.slice()
    next[index] = text
    props.onChange(next.join("").slice(0, LENGTH))
  }
  const clean = (text: string) => text.replace(/[^A-Za-z0-9]/g, "").toUpperCase()

  const onInput = (index: number, raw: string) => {
    const typed = clean(raw)
    if (typed === "") return set(index, "")
    if (typed.length === 2 && chars[index] !== "") {
      // Typing over a filled box replaces its character.
      set(index, typed.slice(-1))
      refs.current[index + 1]?.focus()
      return
    }
    if (typed.length > 1) {
      // A paste or an autofill into one box fills the boxes from here.
      const merged = (props.value.slice(0, index) + typed).slice(0, LENGTH)
      props.onChange(merged)
      refs.current[Math.min(merged.length, LENGTH - 1)]?.focus()
      return
    }
    set(index, typed)
    refs.current[index + 1]?.focus()
  }
  const onKey = (index: number, event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Backspace" && chars[index] === "" && index > 0) {
      set(index - 1, "")
      refs.current[index - 1]?.focus()
    }
  }
  const onPaste = (event: ClipboardEvent<HTMLInputElement>) => {
    const typed = clean(event.clipboardData.getData("text"))
    if (typed === "") return
    event.preventDefault()
    props.onChange(typed.slice(0, LENGTH))
    refs.current[Math.min(typed.length, LENGTH - 1)]?.focus()
  }

  return (
    <div className="hy-pin" role="group" aria-label={props.label}>
      {chars.map((char, index) => (
        <span key={index} className="contents">
          {index === 3 ? <span className="hy-pin__gap" aria-hidden="true" /> : null}
          <input
            ref={(node) => {
              refs.current[index] = node
            }}
            value={char}
            disabled={props.disabled}
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            maxLength={LENGTH}
            aria-label={t("codeChar", { n: index + 1 })}
            className="min-w-0"
            onChange={(event) => onInput(index, event.target.value)}
            onKeyDown={(event) => onKey(index, event)}
            onPaste={onPaste}
          />
        </span>
      ))}
    </div>
  )
}

function Issued({ issued }: { issued: CodeAnswer }) {
  const { t } = useI18n()
  const left = useCountdown(issued.expires_at)
  return (
    <div className="hy-stack gap-1">
      <p className="hy-meta">{t("codeShown")}</p>
      <p
        className="hy-display-sm font-mono tracking-[0.2em] select-all"
        data-testid="app-code"
        aria-label={t("codeIs", { code: displayCode(issued.code).split("").join(" ") })}
      >
        {displayCode(issued.code)}
      </p>
      <p className="hy-meta" role="status">
        {left.expired ? t("codeExpired") : t("codeTwoMinutes")}
      </p>
    </div>
  )
}

/**
 * The deliberate act every approval and every widening change needs: ask for a code on the card,
 * read it there, type it back. `issued` and `typed` are the card's, so a decision can reset them.
 */
export function CodeStep(props: {
  issued: CodeAnswer | null
  typed: string
  onTyped: (value: string) => void
  onGet: () => void
  disabled: boolean
  busy: boolean
}) {
  const { t } = useI18n()
  if (props.issued === null) {
    return (
      <button type="button" className="hy-btn min-h-12 w-fit md:min-h-0" disabled={props.disabled || props.busy} onClick={props.onGet}>
        <KeyRound aria-hidden="true" />
        {t("getCode")}
      </button>
    )
  }
  return (
    <div className="hy-stack gap-3">
      <Issued issued={props.issued} />
      <CodeInput value={props.typed} onChange={props.onTyped} label={t("codeTypeIt")} disabled={props.disabled} />
      <button type="button" className="hy-btn hy-btn--ghost hy-btn--sm w-fit" disabled={props.disabled || props.busy} onClick={props.onGet}>
        {t("getNewCode")}
      </button>
    </div>
  )
}
