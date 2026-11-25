# Motion

Motion is how the interface answers. It confirms a press, shows where something came from, and then stops.

## Two libraries, two jobs

| | Motion (`motion`) | anime.js (`animejs`) |
| --- | --- | --- |
| Use for | Component enter and exit, layout and shared-element moves, gestures, anything driven by React state | Authored sequences: timelines, grid stagger, SVG drawing and morphing, counting numbers, scroll-linked scenes |
| Entry points | `motion.*`, `AnimatePresence`, `layout`, `layoutId`, `whileHover`, `whileTap`, `drag`, `useScroll` | `animate`, `createTimeline`, `stagger`, `svg.createDrawable`, `onScroll`, `createScope`, `spring` |
| In this system | Materialise, Springs, the nav and segmented indicators | Stagger, Draw |

One element is animated by one library. If CSS can do it (hover, press, colour), CSS does it and neither library is involved.

## Tokens

| Token | Value | Use |
| --- | --- | --- |
| `dur-instant` | 100ms | Hover, press, colour |
| `dur-fast` | 150ms | Exits, small state changes |
| `dur-base` | 200ms | Enters of small things: menus, tooltips, toggles |
| `dur-slow` | 300ms | Dialogs, sheets, panels, routes |
| `dur-scene` | 600ms | The whole of a view's one entrance, stagger included |
| `stagger-step` | 40ms | Between siblings |
| `ease-out` | `cubic-bezier(0.16, 1, 0.3, 1)` | Entering, responding |
| `ease-in` | `cubic-bezier(0.7, 0, 0.84, 0)` | Leaving |
| `ease-in-out` | `cubic-bezier(0.65, 0, 0.35, 1)` | Moving between two on-screen places |

No other durations. If something feels slow at 300ms, it is travelling too far.

## Springs

| Preset | Perceived duration | Bounce | For |
| --- | --- | --- | --- |
| `snap` | 150ms | 0 | Press and hover feedback |
| `settle` | 200ms | 0 | Layout moves: indicators, reorder, expanding rows |
| `carry` | 300ms | 0.18 | Objects being dragged or just released; the switch thumb |

Use a spring when motion can be interrupted or follows a gesture; use a duration and curve for one-shot state changes. Bounce is 0 on all chrome. Define springs by `visualDuration` and `bounce` (Motion) or `duration` and `bounce` (anime.js); setting stiffness, damping or mass overrides both.

## The vocabulary

| Pattern | What moves | How |
| --- | --- | --- |
| Materialise | A surface appearing | opacity 0→1, y 8→0, scale 0.98→1, `dur-slow`, `ease-out` |
| Dissolve | A surface leaving | opacity 1→0, scale 1→0.98, `dur-fast`, `ease-in` |
| Press | A control under a pointer | scale 0.97, `snap` |
| Indicator | Selection moving between items | shared `layoutId`, `settle` |
| Stagger | Siblings on first load | Materialise per item, `stagger-step` apart, inside `dur-scene` |
| Draw | Data appearing | SVG stroke from 0 to its value, numbers counting, one timeline, `dur-scene` |
| Sheet | A side panel | x 16→0 with opacity, `dur-slow`; exit `dur-fast` |
| Spotlight | A highlight under the pointer on a hero surface | opacity over `dur-base`; position follows the pointer directly |
| Hold | A fill inside a button while it is pressed | scaleX follows the hold time directly; drains at once on release |
| Release | A dragged thing let go | Keeps its velocity; `carry` for objects, `settle` for sheets and rows |
| Reveal | The page headline, once | Words rise from a clip, `dur-scene` each, `stagger-step` apart, anime.js `splitText` |
| Count | A number that just changed because of the person | The value and its bar move together over `dur-scene` |
| Roll | A figure changing place by place | One column per digit slides to its value over 600ms (NumberTicker); a board flips cell by cell (SplitFlap); letters settle left to right (TextScramble) |
| Tilt | A hero card under the pointer | Up to 10 degrees towards the pointer with a glare moving against it; settles with `carry` on leave |
| Flip | One object with two sides | `rotateY` 180 degrees over 600ms, `ease-in-out`; faces hide when turned away |
| Depth | Things arranged front to back | `translateZ` steps: CardStack, Coverflow, GlassLayers, Scene3D. Transition 300 to 700ms, `ease-out` |
| Beam | Work in progress on a card | A light runs round the border every 2.4s while it runs, stops and turns `positive` when done |
| Draw-on | A flow explained in order | Connectors draw 460ms each, 520ms apart, lighting each step (DrawOn) |
| Shared layout | A card becoming its detail | First, Last, Invert, Play with `transform`, `dur-slow` (SharedLayout) |
| Scroll tilt | One marketing scene | `rotateX` 34 degrees to 0 tied to scroll position (ScrollTilt) |

That is the whole list. A new pattern needs a reason these twenty cannot cover.

## Rules

1. Animate `transform` and `opacity` only. Not `width`, `height`, `top`, `left`, `margin`, `padding` or `backdrop-filter`. For size changes use Motion's `layout`, which animates with transforms.
2. Enter with `ease-out`, leave with `ease-in`, and leave faster than you entered.
3. One orchestrated moment per view, on first load. After that, motion only in response to an action.
4. Nothing loops in product UI, except a loader or a BorderBeam showing real ongoing work. The two marketing pieces that loop (Orbit, CardWall) pause on hover and focus, carry a Pause button when they run longer than five seconds, and do not move under reduced motion.
5. Travel is short: 8px for surfaces, 16px for sheets. Nothing flies in from off-screen.
6. Hover effects are for pointers. Do not attach meaning to hover.
7. Every animated state also changes text, shape or position, so it reads with motion off.

## Depth

3D is for showing that things are layered or have another side. It is not a style.

- `hy-3d` on a wrapper gives the stage: perspective 1100px, origin 40% down. Scene3D uses 1400px.
- Tilt at most 10 degrees under the pointer. Text on a surface turned more than about 30 degrees stops being readable, so only short labels and figures go on tilted planes.
- Anything that turns has opaque faces and hidden backfaces. Translucent faces show mirrored text through them.
- One blurred layer per 3D stack, the rearmost.
- Nothing turns by itself. The pointer, a drag, a key or a button moves it, and it settles.
- Every value on a 3D object is also reachable flat: a segmented control beside the Cube, the Flatten button on Scene3D.
- One 3D piece per view.

## Reduced motion

Under `prefers-reduced-motion: reduce`:

- Materialise and Dissolve become opacity only.
- Indicators, switches and meters jump to their end state.
- Stagger, Draw, Draw-on and scroll-linked scenes do not run; the final state is shown.
- Tilt and Magnetic do nothing. Flip, Depth and Shared layout jump to their end state. Roll shows the new value at once.
- Skeleton shimmer stops.

In React, wrap the app once:

```tsx
import { MotionConfig } from "motion/react"

<MotionConfig reducedMotion="user">{children}</MotionConfig>
```

That turns off transform and layout animation for people who ask for it and keeps opacity. In anime.js, read the preference through `createScope({ mediaQueries: { reduce: "(prefers-reduced-motion: reduce)" } })` and skip the timeline when `self.matches.reduce` is true. `Hyaline.reduced()` gives the same answer in plain scripts.

## Scroll

Scroll-linked motion is for marketing pages, not product screens. The one exception in product UI is a reading-progress bar (see ScrollProgress), which uses Motion's `scroll()` with a `container`. Use Motion's `useScroll` for a progress value tied to React, or anime.js `onScroll` to drive a timeline. Keep it to one scene per page, tie it to scroll position (never hijack scrolling), and make the content complete without it.
