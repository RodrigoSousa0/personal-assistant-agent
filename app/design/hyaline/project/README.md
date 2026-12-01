Hyaline is a glass design system for web and phone products: translucent surfaces over a neutral, finely patterned backdrop, hairline borders, one ink at several strengths, and motion that settles instead of bouncing. Its look follows KokonutUI, motion.dev and anime.js, and it includes real KokonutUI components. It is built to be reused across unrelated projects, so two things change per product and everything else stays fixed.

| Changes per product | Stays the same |
| --- | --- |
| The **backdrop** (`field-*` colours, or a photo under `field-veil`) | Glass fills, rim, blur and tiers |
| The **accent** (`accent`, `on-accent`, `accent-text`, `accent-soft`) | Type, spacing, radius, shadows, motion, components |

## Before you build

Ask the person these two questions before making a new product with this system, then build without further questions:

1. Which accent: Mono (default, the ink itself), or a hue: Ember, Citrine, Lagoon or Orchid?
2. Which backdrop: the gradient field, or a photograph of theirs?

## The five laws

1. **Glass needs something behind it.** Start every glass screen from a Backdrop. On a plain ground, use solid `surface` instead.
2. **Blur once per stack.** The outermost glass layer blurs; everything nested is fill and rim.
3. **Text never depends on the backdrop.** Readable copy sits on `glass-1`, `glass-2`, `glass-3` or a solid ground, inside the backdrop contract. Only display type may sit on the bare field.
4. **One accent, at most a tenth of the view.** It marks the action. Status has its own colours and always a word.
5. **Motion answers a person.** One orchestrated entrance per view, then things move only when someone acts.

## Colour

- Page ground: `hy-backdrop` (the `field-*` tokens) for glass screens, `canvas` for reading screens.
- Panels: `glass-1` on the field. Cards inside a panel: `glass-2`. Menus, dialogs, toasts: `glass-3`. Their solid twins are `surface`, `surface-raised`, `surface-overlay`.
- Text: `ink` for primary, `ink-muted` for secondary and placeholders. `ink-disabled` only for disabled controls.
- Controls: `glass-control` at rest, `glass-control-hover` on hover and for selection. Inputs and switches get a `line-strong` boundary.
- Dividers: `line`. Edges of glass: `glass-rim` plus `glass-edge`.
- Action: `accent` fill with `on-accent` text for the one primary button; `accent-text` for links; `accent-soft` behind a selected row.
- Focus: a solid 2px `focus` ring with a 2px offset, on every ground.
- Status: `positive`, `info`, `warning`, `danger`, always with a word and a mark shape. These four are the only hues in the default system, so each one means something.
- Charts: `accent` for the main series, `info` for the comparison, `positive` and `ink-muted` after that. Tell series apart by dash or label as well as hue.

By area, aim for 60% backdrop and panel glass, 30% cards and controls, 10% accent or less.

### Themes

`dusk` is the default: near-black with a faint line grid, and glass as a 4% white tint under a hairline. `day` is the same system on warm paper white with black hairlines. Every token has a value in both. Set `data-theme="dusk"` or `data-theme="day"` on `html`.

### Accent presets

Swap these four tokens together. Each preset holds 4.5:1 for `on-accent` on `accent` and for `accent-text` on every glass and solid ground.

| Preset | `accent` dusk / day | `on-accent` dusk / day | `accent-text` dusk / day | `accent-soft` dusk / day |
| --- | --- | --- | --- | --- |
| Mono (default) | `#f4f4f5` / `#0a0a0a` | `#0a0a0a` / `#ffffff` | `#f4f4f5` / `#0a0a0a` | `rgba(255,255,255,0.1)` / `rgba(0,0,0,0.07)` |
| Ember | `#ff9a4d` / `#b84a0b` | `#2a1203` / `#ffffff` | `#ffbe8f` / `#9c3d06` | `rgba(255,154,77,0.16)` / `rgba(184,74,11,0.12)` |
| Citrine | `#ffd84d` / `#765800` | `#241a00` / `#ffffff` | `#ffe27a` / `#6a4f00` | `rgba(255,216,77,0.16)` / `rgba(118,88,0,0.12)` |
| Lagoon | `#5fe0d0` / `#0b6b63` | `#03211e` / `#ffffff` | `#8cebdf` / `#095c55` | `rgba(95,224,208,0.16)` / `rgba(11,107,99,0.12)` |
| Orchid | `#e3a6ff` / `#8a2fb5` | `#2a0a3a` / `#ffffff` | `#ecc2ff` / `#7a26a3` | `rgba(227,166,255,0.16)` / `rgba(138,47,181,0.12)` |

Mono is the default because it is how the reference systems work: the primary button is the ink inverted, and colour is kept for status and data. A hue preset is a per-product decision. Citrine sits close to `warning` and Lagoon close to `positive`; with those, keep status badges away from primary actions.

## Type

- Display, headings, text and UI: Geist, weights 400, 500 and 600, with tight tracking on large sizes. Counts, keys, timestamps, table headers and code: Geist Mono (`hy-mono`). Sentences, even small ones, stay in Geist.
- Three weights in the whole product: 400, 500, 600. Emphasis comes from size and colour, never from 700.
- Page title on the field: `display-sm`. Section heading in a panel: `heading`. Card title: `title`. Numbers in stat cards: `stat`.
- Reading text: `body` (16px). Dense cells and descriptions: `secondary` (14px). Buttons, nav, field labels: `label`. Timestamps, helper text, badges: `meta` (12px), and nothing smaller.
- Table cells, list rows and form values are `body` or `secondary`. `meta` is never the main content of a view.
- Numbers that line up or change use tabular figures (`hy-num`).
- Lines of reading text stay under 70 characters.
- Labels and headings are sentence case. No capitals for emphasis, no tracked-out small labels.

## Spacing and shape

- Spacing is a 4px scale: `space-1` to `space-24`. Inside a control `space-2` to `space-3`; card padding `space-5`; panel padding `space-6`; between cards `space-4`; between page sections `space-12`.
- Radius follows hierarchy and stays small: `radius-xl` (16px) panels, `radius-lg` (12px) cards, `radius-md` (8px) buttons, inputs and menus, `radius-sm` (6px) rows, chips and small buttons, `radius-xs` (4px) badges and keys. Pills (`radius-full`) are for switches, search, avatars, sliders and status only.
- Corners are concentric: inner radius equals outer radius minus the gap between them.
- Elevation is rim first, shadow second: every glass surface has `glass-rim`, `shadow-rim` and `glass-edge`; panels and cards add `shadow-float`; overlays add `shadow-overlay`. Pressed controls and tracks use `shadow-press`.
- Layers: `z-base`, `z-raised`, `z-nav`, `z-overlay`, `z-toast`. Nothing else.

## Voice

- Plain, short, specific. Say what the thing is or does.
- Buttons start with a verb and say what happens: "Start run", "Export CSV", "Keep run". The message that follows uses the same word: "Run started".
- Sentence case everywhere. No exclamation marks, no emoji.
- Errors say what happened and what to do next: "Run stopped: out of memory. Lower the batch size to 16 or less and start it again." They do not apologise or blame.
- Empty screens say what will appear and offer the action that fills them.
- Numbers carry their unit in the label, not as decoration: "GPU hours" over `126.4`.

## Iconography

- Use Lucide icons: 24px grid, 1.75px stroke, round caps and joins, drawn in `currentColor`. 16px in nav and menus, 18px in buttons, 20px in the dock.
- Icons support a label; they replace it only in the Dock and in icon buttons, which then need `aria-label` and a tooltip.
- The Icons asset group holds the Lucide glyphs the components use. The previews inline the same paths. In a React project, import them from `lucide-react` instead.
- No icons inside coloured circles, no emoji as icons, no decorative icons in inputs.

## Groups

| Group | What it holds |
| --- | --- |
| Foundations, Actions, Inputs, Navigation, Data, Feedback, AI, Marketing | The plain-HTML components every product uses |
| Mobile | Phone shell, sheets, lists and the habit and focus pieces |
| 3D | Depth as a tool: TiltCard, FlipCard, CardStack, Coverflow, GlassLayers, Bars3D, Cube, Scene3D, CardWall |
| Motion | One pattern per card: reveals, tickers, split-flap, scramble, drawing, shared layout, scroll scenes, beams, orbits |
| Assistant | A proactive personal agent: what it noticed, what it remembers, what it asks, what it did. See Assistant |
| KokonutUI | Real KokonutUI components, captured at rest. See KokonutUI |
| Pages | Whole screens built only from the above |

## Assets

- **Logos**: the Hyaline mark (an H of two stems and a translucent crossbar), the wordmark set in Geist 600 and outlined, a lockup of both, and an app icon. Use the `ink` versions on light grounds and the `paper` versions on dark.
- **Backdrops**: six 1600 by 1000 SVG fields that keep the backdrop contract: `dusk-grid` and `day-grid` (the defaults), `dusk-dots`, `dusk-stripes`, `day-dots`, `day-stripes`. Neutral ground, one soft light, one fine pattern. Use one as `background-image` with `background-size: cover`.
- **Patterns**: three tileable SVG textures in `currentColor` (`dots`, `grid`, `diagonal`) for backdrops and empty areas. Keep them under 16% strength behind glass.
- **Icons**: Lucide, unchanged, ISC licence.

A product built with Hyaline keeps its own name and logo. The Hyaline mark is for the system itself and for placeholder use.

## Accessibility floor

- Text 4.5:1 on its ground in both themes; display type and marks 3:1. The tokens hold this on every glass and solid ground while the backdrop contract is kept.
- Every glass surface has a solid fallback and uses it under `prefers-reduced-transparency`, forced colours, print, and where `backdrop-filter` is missing.
- Under `prefers-reduced-motion`, movement becomes an opacity change or nothing. State is always carried by text, shape or position as well.
- Targets are at least 40px with a pointer, 44px on touch, and 48px in phone layouts. Focus is always visible. Everything works from the keyboard.

## What to load

1. `tokens.css` (generated from `tokens.json`), then `components/bundle.css`.
2. The fonts, from Google Fonts: Geist (400 to 600) and Geist Mono (400, 500).
3. For motion: Motion 14.9.1 and anime.js 4.5.0, then `components/bundle.js` (global `Hyaline`). In a bundled React app, install `motion` and `animejs` from npm and copy the presets from Implementation. On a plain page, load the browser builds the previews use: `https://cdn.jsdelivr.net/npm/motion@14.9.1/dist/motion.js` (global `Motion`) and `https://cdn.jsdelivr.net/npm/animejs@4.5.0/dist/bundles/anime.umd.min.js` (global `anime`).

Read Glass and Motion before building. Layout has the page patterns; Implementation has the Tailwind and React setup; Mobile has the rules for phone screens; Assistant has the pattern for a proactive agent.
