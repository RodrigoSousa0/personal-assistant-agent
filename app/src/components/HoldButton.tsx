import { Fingerprint } from "lucide-react"
import { useEffect, useRef, useState, type CSSProperties, type MouseEvent, type PointerEvent } from "react"

/** Tests shorten these; the shipped values are AD-41's: a 1.5 s hold, a second press within 5 s. */
export const holdTiming = { holdMs: 1500, armMs: 5000 }

/**
 * Press and hold to confirm (AD-41, Hyaline HoldButton). Holding for `holdMs` calls `onConfirm`;
 * letting go early does nothing. A click with no pointer behind it (`detail` 0: the keyboard, a
 * screen reader) is the other path: the first press arms the button and says so, a second press
 * within `armMs` confirms, so nobody needs a long press. Mount it with a `key` that changes when
 * what it confirms changes: that voids a hold or an armed press in progress.
 */
export function HoldButton(props: {
  label: string
  /** Replaces the label, and is announced, while one more press confirms. */
  again: string
  hint: string
  hintId: string
  disabled: boolean
  onConfirm: () => void
}) {
  const [holding, setHolding] = useState(false)
  const [armed, setArmed] = useState(false)
  const hold = useRef<number | null>(null)
  const arm = useRef<number | null>(null)
  const confirm = useRef(props.onConfirm)
  confirm.current = props.onConfirm

  const stop = () => {
    if (hold.current !== null) window.clearTimeout(hold.current)
    hold.current = null
    setHolding(false)
  }
  useEffect(
    () => () => {
      if (hold.current !== null) window.clearTimeout(hold.current)
      if (arm.current !== null) window.clearTimeout(arm.current)
    },
    [],
  )

  const press = (event: PointerEvent) => {
    // The primary button or a touch only: a right-click never starts a hold.
    if (props.disabled || hold.current !== null || event.button !== 0) return
    setHolding(true)
    hold.current = window.setTimeout(() => {
      hold.current = null
      setHolding(false)
      confirm.current()
    }, holdTiming.holdMs)
  }
  const click = (event: MouseEvent) => {
    // A click that follows a pointer press (detail 1+) is the end of a hold or of an early release.
    if (event.detail !== 0 || props.disabled) return
    if (arm.current !== null) window.clearTimeout(arm.current)
    if (armed) {
      arm.current = null
      setArmed(false)
      confirm.current()
      return
    }
    setArmed(true)
    arm.current = window.setTimeout(() => {
      arm.current = null
      setArmed(false)
    }, holdTiming.armMs)
  }

  const style = { "--jc-hold-ms": `${holdTiming.holdMs}ms` } as CSSProperties
  return (
    <>
      <button
        type="button"
        className="hy-btn hy-btn--primary jc-hold min-h-12 md:min-h-9"
        style={style}
        data-holding={holding}
        disabled={props.disabled}
        aria-describedby={props.hintId}
        onPointerDown={press}
        onPointerUp={stop}
        onPointerLeave={stop}
        onPointerCancel={stop}
        onContextMenu={(event) => event.preventDefault()}
        onClick={click}
      >
        <svg className="jc-hold__ring" viewBox="0 0 24 24" aria-hidden="true">
          <circle className="jc-hold__track" cx="12" cy="12" r="10" />
          <circle className="jc-hold__fill" cx="12" cy="12" r="10" pathLength="100" />
        </svg>
        <Fingerprint aria-hidden="true" />
        {armed ? props.again : props.label}
      </button>
      <p className="hy-meta" id={props.hintId}>
        {props.hint}
      </p>
      {armed ? (
        <span className="sr-only" role="status">
          {props.again}
        </span>
      ) : null}
    </>
  )
}
