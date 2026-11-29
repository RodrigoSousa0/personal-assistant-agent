// Hyaline's `hy-ring`: a track and a fill that empties as the deadline nears. 100 units across.
const R = 40
const C = 2 * Math.PI * R

export function Ring(props: { fraction: number; label: string; size?: number }) {
  const fraction = Math.min(1, Math.max(0, props.fraction))
  return (
    <svg
      viewBox="0 0 100 100"
      role="img"
      aria-label={props.label}
      data-testid="focus-ring"
      data-fraction={fraction.toFixed(3)}
      className="hy-ring shrink-0"
      width={props.size ?? 72}
      height={props.size ?? 72}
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
  )
}
