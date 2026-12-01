// Hyaline's `hy-ring`: a track and a fill that empties as the deadline nears. 100 units across.
// The time left sits inside the ring (the focus card's signature), and the fill turns warning in the
// last two minutes, as Hyaline's expiry does. The label is the svg's name; the inner text repeats it
// for the eye only.
const R = 40
const C = 2 * Math.PI * R
const LOW_MS = 120_000

export function Ring(props: { fraction: number; label: string; inner: string; remainingMs: number; size?: number }) {
  const fraction = Math.min(1, Math.max(0, props.fraction))
  const size = props.size ?? 88
  const low = props.remainingMs > 0 && props.remainingMs < LOW_MS
  return (
    <span className={`john-ring${low ? " is-low" : ""}`} style={{ width: size, height: size }}>
      <svg
        viewBox="0 0 100 100"
        role="img"
        aria-label={props.label}
        data-testid="focus-ring"
        data-fraction={fraction.toFixed(3)}
        className="hy-ring"
      >
        <circle className="hy-ring__track" cx="50" cy="50" r={R} />
        <circle
          className="hy-ring__fill"
          cx="50"
          cy="50"
          r={R}
          strokeDasharray={C}
          strokeDashoffset={C * (1 - fraction)}
        />
      </svg>
      <span className={`john-ring__label ${props.inner.length <= 5 ? "text-sm" : "text-[11px]"}`} aria-hidden="true">
        {props.inner}
      </span>
    </span>
  )
}
