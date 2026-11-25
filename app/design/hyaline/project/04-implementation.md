# Implementation

How to use Hyaline in a React project with Tailwind CSS v4, Motion, anime.js and shadcn-registry components such as KokonutUI.

## Plain HTML

Load `tokens.css`, `components/bundle.css`, the fonts, then the Motion and anime.js browser builds and `components/bundle.js`. Use the `hy-*` classes as the component previews do. Set `data-theme` on `html`.

## Tailwind v4

Keep the tokens as CSS variables and point Tailwind's theme at them with `@theme inline`, so utilities follow the active theme.

```css
@import "tailwindcss";
@import "./tokens.css";

@theme inline {
  --color-canvas: var(--canvas);
  --color-surface: var(--surface);
  --color-ink: var(--ink);
  --color-ink-muted: var(--ink-muted);
  --color-line: var(--line);
  --color-accent: var(--accent);
  --color-on-accent: var(--on-accent);
  --color-positive: var(--positive);
  --color-warning: var(--warning);
  --color-danger: var(--danger);
  --color-info: var(--info);
  --radius-xs: var(--radius-xs);
  --radius-sm: var(--radius-sm);
  --radius-md: var(--radius-md);
  --radius-lg: var(--radius-lg);
  --radius-xl: var(--radius-xl);
  --font-display: var(--font-display);
  --font-sans: var(--font-text);
  --font-mono: var(--font-mono);
  --ease-out: var(--ease-out);
  --ease-in: var(--ease-in);
}

@custom-variant day (&:where([data-theme="day"], [data-theme="day"] *));

@utility glass {
  position: relative;
  color: var(--ink);
  background: var(--surface);
  border: var(--glass-stroke) solid var(--glass-rim);
  box-shadow: var(--shadow-rim), 0 0 0 1px var(--glass-edge), var(--shadow-float);
  @supports (backdrop-filter: blur(1px)) {
    background: linear-gradient(180deg, rgba(255, 255, 255, 0.05), transparent 42%), var(--glass-1);
    backdrop-filter: blur(var(--blur-lg)) saturate(var(--glass-saturate));
  }
  @media (prefers-reduced-transparency: reduce) {
    background: var(--surface);
    backdrop-filter: none;
  }
}
```

Then `class="glass rounded-xl p-6"` is a panel. Prefer importing `bundle.css` and using `hy-glass` directly; write the utility only if the project is utilities-only.

Tailwind's spacing scale is already 4px-based, so `p-6` equals `space-6` and `gap-4` equals `space-4`. Use those rather than redefining spacing.

## shadcn and KokonutUI components

Components from a shadcn registry are styled through shadcn's own variables. Add them as usual, for example `npx shadcn@latest add @kokonutui/liquid-glass-card`, then map shadcn's variables to Hyaline so they inherit the system.

shadcn uses the name `--accent` for a hover surface, which collides with Hyaline's `accent`. In a shadcn project, load Hyaline's tokens under a `hy-` prefix and map like this:

```css
:root {
  --background: var(--hy-canvas);
  --foreground: var(--hy-ink);
  --card: var(--hy-surface);
  --card-foreground: var(--hy-ink);
  --popover: var(--hy-surface-overlay);
  --popover-foreground: var(--hy-ink);
  --primary: var(--hy-accent);
  --primary-foreground: var(--hy-on-accent);
  --secondary: var(--hy-glass-control);
  --secondary-foreground: var(--hy-ink);
  --muted: var(--hy-glass-control);
  --muted-foreground: var(--hy-ink-muted);
  --accent: var(--hy-glass-control-hover);
  --accent-foreground: var(--hy-ink);
  --destructive: var(--hy-danger);
  --border: var(--hy-line);
  --input: var(--hy-line-strong);
  --ring: var(--hy-focus);
  --radius: 14px;
}
```

After adding a registry component, check it against the laws: one blur per stack, rim and edge present, motion durations on the token steps, no bounce on chrome. KokonutUI's Liquid Glass Card has a `glassEffect` prop that adds SVG refraction in Chromium only; treat it as tier 2.

## Motion presets for React

```ts
// lib/motion.ts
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
}
```

```tsx
import { AnimatePresence, MotionConfig, motion } from "motion/react"
import { materialise, spring } from "@/lib/motion"

export function App({ children }) {
  return <MotionConfig reducedMotion="user">{children}</MotionConfig>
}

export function Panel({ open, children }) {
  return (
    <AnimatePresence>
      {open && <motion.section className="hy-glass hy-pad" {...materialise}>{children}</motion.section>}
    </AnimatePresence>
  )
}

export function NavItem({ active, children }) {
  return (
    <a className="hy-nav__item" aria-current={active ? "page" : undefined}>
      {active && <motion.span layoutId="nav-indicator" className="nav-indicator" transition={spring.settle} />}
      {children}
    </a>
  )
}
```

## anime.js in React

Create animations inside a scope tied to a ref, and revert the scope on unmount.

```tsx
import { animate, createScope, stagger } from "animejs"
import { useEffect, useRef } from "react"

export function TileGrid() {
  const root = useRef(null)
  useEffect(() => {
    const scope = createScope({ root, mediaQueries: { reduce: "(prefers-reduced-motion: reduce)" } }).add(self => {
      if (self.matches.reduce) return
      animate(".tile", {
        opacity: [0, 1], y: [8, 0], scale: [0.96, 1],
        duration: 300, ease: "out(4)",
        delay: stagger(40, { grid: [8, 3], from: "first" }),
      })
    })
    return () => scope.revert()
  }, [])
  return <div ref={root} className="grid grid-cols-8 gap-3">{/* tiles */}</div>
}
```

## Theme and tier switches

```ts
document.documentElement.dataset.theme = "day"        // or "dusk"
document.documentElement.dataset.glassTier = "solid"  // force tier 0, for low-power devices or a user setting
```

Follow the system colour scheme on first visit, then remember the person's choice.

## Review checklist

- [ ] Backdrop chosen; contract kept in both themes.
- [ ] One accent-filled action per view; accent under a tenth of the area.
- [ ] Three font weights, nothing under 12px, cells at 14px or 16px.
- [ ] Every transition on a token duration; transforms and opacity only.
- [ ] One entrance per view; nothing loops.
- [ ] Works at tier 0, with reduced motion, from the keyboard, at 375px wide.
