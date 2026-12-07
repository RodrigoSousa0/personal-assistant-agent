import { KeyRound, RefreshCw } from "lucide-react"
import { useEffect, useId, useRef } from "react"
import { displayCode } from "@/api/harness"
import type { CodeAnswer } from "@/api/types"
import { useI18n } from "@/i18n"
import { useCountdown } from "@/lib/useNow"
import { useLayout } from "@/lib/layout"
import * as kit from "@/phone/ui"

const LENGTH = 6

/** One large field for the app code. It accepts letters and digits in any case, a pasted code and
 * the hyphen it is shown with; the server ignores case, spaces and hyphens. It is never disabled:
 * a missing or short code is said in words under the buttons. */
export function CodeInput(props: {
  value: string
  onChange: (value: string) => void
  label: string
  /** Changes when a new code is shown: focus moves to the field, because the button that asked for
   * the code is gone and focus would otherwise fall back to the page. */
  focusKey?: string
  describedBy?: string
  invalid?: boolean
}) {
  const id = useId()
  const ref = useRef<HTMLInputElement | null>(null)
  useEffect(() => {
    if (props.focusKey) ref.current?.focus()
  }, [props.focusKey])
  return (
    <div className="hy-stack gap-2">
      <label className="hy-label" htmlFor={id}>
        {props.label}
      </label>
      <input
        ref={ref}
        id={id}
        value={props.value}
        inputMode="text"
        autoComplete="off"
        autoCapitalize="characters"
        autoCorrect="off"
        spellCheck={false}
        aria-describedby={props.describedBy}
        aria-invalid={props.invalid || undefined}
        className="jc-code-field jc-code"
        onChange={(event) => props.onChange(event.target.value.replace(/[^A-Za-z0-9]/g, "").toUpperCase().slice(0, LENGTH))}
      />
    </div>
  )
}

function Issued({ issued, onGet, disabled }: { issued: CodeAnswer; onGet: () => void; disabled: boolean }) {
  const phone = useLayout() === "phone"
  const { t } = useI18n()
  const left = useCountdown(issued.expires_at)
  return (
    <div className="hy-stack gap-1">
      <p className="hy-secondary">{t("codeShown")}</p>
      <p
        className="jc-code text-[32px] leading-tight font-semibold tracking-[0.18em] text-ink select-all md:text-[40px]"
        data-testid="app-code"
        translate="no"
      >
        {/* aria-label on a <p> is not read out; screen readers get the code letter by letter instead. */}
        <span aria-hidden="true">{displayCode(issued.code)}</span>
        <span className="sr-only">{t("codeIs", { code: displayCode(issued.code).split("").join(" ") })}</span>
      </p>
      <div className="flex flex-wrap items-center gap-x-2">
        <p className={`hy-meta ${left.expired ? "text-warning" : ""}`} role="status">
          {left.expired ? t("codeExpired") : t("codeTwoMinutes")}
        </p>
        <button type="button" className={phone ? kit.btn.secondary : "hy-btn hy-btn--ghost hy-btn--sm min-h-12 lg:min-h-8"} disabled={disabled} onClick={onGet}>
          <RefreshCw aria-hidden="true" />
          {t("getNewCode")}
        </button>
      </div>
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
  describedBy?: string
  invalid?: boolean
}) {
  const phone = useLayout() === "phone"
  const { t } = useI18n()
  return (
    <div className="hy-stack gap-3">
      {props.issued === null ? (
        <button type="button" className={phone ? kit.btn.secondary : "hy-btn min-h-12 w-fit lg:min-h-10"} disabled={props.disabled || props.busy} onClick={props.onGet}>
          <KeyRound aria-hidden="true" />
          {t("getCode")}
        </button>
      ) : (
        <>
          <Issued issued={props.issued} onGet={props.onGet} disabled={props.disabled || props.busy} />
          <CodeInput
            value={props.typed}
            onChange={props.onTyped}
            label={t("codeTypeIt")}
            describedBy={props.describedBy}
            invalid={props.invalid}
            focusKey={`${props.issued.code}|${props.issued.expires_at}`}
          />
        </>
      )}
      <p className="hy-meta">{t("codeWhy")}</p>
    </div>
  )
}
