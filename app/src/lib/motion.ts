// Hyaline motion presets (02-motion.md, 04-implementation.md). The only durations, curves and
// springs the app uses; components import these instead of writing numbers.
export const dur = { instant: 0.1, fast: 0.15, base: 0.2, slow: 0.3, scene: 0.6, stagger: 0.04 } as const

export const ease = {
  out: [0.16, 1, 0.3, 1],
  in: [0.7, 0, 0.84, 0],
  inOut: [0.65, 0, 0.35, 1],
} as const

export const spring = {
  snap: { type: "spring", visualDuration: 0.15, bounce: 0 },
  settle: { type: "spring", visualDuration: 0.2, bounce: 0 },
  carry: { type: "spring", visualDuration: 0.3, bounce: 0.18 },
} as const

export const materialise = {
  initial: { opacity: 0, y: 8, scale: 0.98 },
  animate: { opacity: 1, y: 0, scale: 1, transition: { duration: dur.slow, ease: ease.out } },
  exit: { opacity: 0, scale: 0.98, transition: { duration: dur.fast, ease: ease.in } },
} as const
