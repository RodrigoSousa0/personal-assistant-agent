import { Fingerprint } from "lucide-react"
import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react"

/** Tests shorten these; the shipped values are AD-41's: a 1.5 s hold, a second press within 5 s,
 * and at least 0.6 s between the arming press and the confirming one (no double-tap by accident). */
export const holdTiming = { holdMs: 1500, armMs: 5000, minGapMs: 600 }

/** A click within this long of a pointer press or release on the button belongs to that gesture. */
const POINTER_CLICK_MS = 1000

/**
 * Press and hold to confirm (AD-41, Hyaline HoldButton). Holding for `holdMs` calls `onConfirm`;
 * letting go early, or sliding off, does nothing. A click that no pointer gesture on this button
 * explains (the keyboard, a screen reader) is the other path: the first press arms the button and
 * says so, a separate second press within `armMs` confirms. Key auto-repeat and a double tap
 * cannot confirm: repeats are ignored and the second press must wait `minGapMs`. Mount it with a
 * `key` that changes when what it confirms changes: that voids a hold or an armed press.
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
  const armedAt = useRef(0)
  const pointerAt = useRef(Number.NEGATIVE_INFINITY)
  const confirm = useRef(props.onConfirm)
  confirm.current = props.onConfirm

  const stop = () => {
    pointerAt.current = performance.now()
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

  const press = (event: PointerEvent<HTMLButtonElement>) => {
    pointerAt.current = performance.now()
    // The primary button or a touch only: a right-click never starts a hold.
    if (props.disabled || hold.current !== null || event.button !== 0) return
    // A touch is captured by the button, so sliding off would never fire pointerleave.
    try {
      event.currentTarget.releasePointerCapture?.(event.pointerId)
    } catch {
      // no capture to release
    }
    setHolding(true)
    hold.current = window.setTimeout(() => {
      hold.current = null
      setHolding(false)
      confirm.current()
    }, holdTiming.holdMs)
  }
  const click = () => {
    if (props.disabled || performance.now() - pointerAt.current < POINTER_CLICK_MS) return
    const now = performance.now()
    if (armed) {
      if (now - armedAt.current < holdTiming.minGapMs) return
      if (arm.current !== null) window.clearTimeout(arm.current)
      arm.current = null
      setArmed(false)
      confirm.current()
      return
    }
    armedAt.current = now
    setArmed(true)
    arm.current = window.setTimeout(() => {
      arm.current = null
      setArmed(false)
    }, holdTiming.armMs)
  }
  // Holding Enter repeats keydown and so repeats clicks: only the first press counts.
  const key = (event: KeyboardEvent) => {
    if (event.repeat) event.preventDefault()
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
        onKeyDown={key}
        onClick={click}
      >
        <svg className="jc-hold__ring" viewBox="0 0 24 24" aria-hidden="true">
          <circle className="jc-hold__track" cx="12" cy="12" r="10" />
          <circle className="jc-hold__fill" cx="12" cy="12" r="10" pathLength="100" />
        </svg>
        <Fingerprint aria-hidden="true" />
        <span>{armed ? props.again : props.label}</span>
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
