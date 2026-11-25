# Glass

The surface material: a translucent fill, a blur of what is behind it, a 1px lit rim and a soft shadow. One class, `hy-glass`, with three fills.

## Variants

| Class | Fill | Blur | Solid fallback | Use for |
| --- | --- | --- | --- | --- |
| `hy-glass` | `glass-1` | `blur-lg` | `surface` | Panels, sidebar, nav bar, dock, cards placed on the backdrop |
| `hy-glass hy-glass--2` | `glass-2` | none | `surface-raised` | Cards nested inside a `glass-1` panel |
| `hy-glass hy-glass--3` | `glass-3` | `blur-xl` | `surface-overlay` | Menu, dialog, toast, tooltip |

Add `hy-glass--card` for `radius-lg` on a `glass-1` surface. Padding comes from `hy-pad` (`space-6`) or `hy-pad--sm` (`space-4`).

## Rules

- **Blur once per stack.** Only the outermost glass layer blurs. Nested glass is fill and rim. A second blur costs a full repaint and shows nothing new.
- **`glass-2` never touches the field.** It is a lift, so it needs a panel under it. Cards directly on the backdrop use `glass-1`.
- **Every surface has a rim and an edge.** `glass-rim` as the border, `shadow-rim` as the top highlight, `glass-edge` as the outer hairline. Never remove them: on a busy backdrop they are the only boundary.
- **At most three glass layers deep**: panel, card, overlay.
- **Concentric corners.** A child's radius is the parent's radius minus the padding between them: `radius-xl` panel, `space-2` gap, `radius-lg` card.

## Tiers

Every glass surface works at three levels. Design at tier 1, check tier 0.

| Tier | When | What renders |
| --- | --- | --- |
| 0, solid | No `backdrop-filter`, `prefers-reduced-transparency`, forced colours, print, or `data-glass="solid"` | The solid fallback colour. Same rim, same layout. |
| 1, frost | Everywhere else | Fill, blur, saturation lift |
| 2, refract | Chromium only, after `Hyaline.refract()`, on elements with `hy-glass--refract` | Frost plus SVG displacement of the backdrop |

Tier 2 is for one or two hero pieces per view (a now-playing card, a hero stat). Never on panels, never on anything that scrolls.

## Don't

- Don't put paragraphs of body text on glass over a photo. Long reading goes on `surface` or `canvas`.
- Don't animate `backdrop-filter`. Fade or move the surface; the blur stays constant.
- Don't tint glass with the accent. Colour comes through from the backdrop.
