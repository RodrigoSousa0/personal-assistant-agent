# Glass

Glass is one material with rules, the way paper or metal would be. These rules are what keep it from turning into decoration.

## Anatomy

Every glass surface is five layers, in this order from back to front:

1. **Backdrop blur** of whatever is behind: `blur-lg` for panels, `blur-xl` for overlays, with `glass-saturate`.
2. **Fill**: `glass-1`, `glass-2` or `glass-3`.
3. **Wash**: a top-down highlight, white at 5%, gone by 42% of the height, as if the pane were lit from above.
4. **Rim**: a `glass-stroke` border in `glass-rim`, plus `shadow-rim`, a faint highlight along the top inner edge. Over it sits a 1px bevel: `ink` at 30% in the top-left corner fading to nothing by a quarter of the way round, and back to 14% in the bottom-right. It reads as the thickness of the pane. No glow.
5. **Edge and shadow**: a 1px `glass-edge` ring, then `shadow-float` or `shadow-overlay`.

`hy-glass` in `bundle.css` is this recipe. Do not rebuild it by hand.

## Where glass goes

| Use glass for | Use a solid surface for |
| --- | --- |
| Navigation: nav bar, dock, sidebar | Long reading: articles, documentation, legal text |
| Panels and cards over a backdrop | Dense data entry and long forms |
| Overlays: menu, dialog, sheet, toast | Code editors and terminals |
| A hero element on a marketing page | Anything printed or exported |

When a screen has no backdrop, it has no glass. Use `surface` on `canvas` with the same rim, radius and spacing; the layout does not change.

## The three fills

| Fill | Sits on | Blurs | Looks like |
| --- | --- | --- | --- |
| `glass-1` | The field | Yes, `blur-lg` | Dusk: a 5.5% white tint. Day: 58% white. |
| `glass-2` | A `glass-1` panel or a solid surface | No | One step lighter than its parent |
| `glass-3` | Anything, as an overlay | Yes, `blur-xl` | Near-opaque |

Depth stops at three: panel, card, overlay.

## The backdrop contract

Contrast is calculated against the worst case: the fill over the brightest (dusk) or darkest (day) field colour, with a hovered control on top. It holds as long as the backdrop stays within the `field-*` range.

- Dusk: nothing behind glass brighter than `field-warm`.
- Day: nothing behind glass darker than `field-deep`.
- Photographs always sit under `field-veil`. Check the result at its brightest and darkest region.
- Keep detail behind glass soft. Text, faces and hard edges behind a panel compete with what is on it.

## Tiers

| Tier | Trigger | Result |
| --- | --- | --- |
| 0, solid | No `backdrop-filter` support, `prefers-reduced-transparency: reduce`, `forced-colors: active`, print, `data-glass="solid"`, or `data-glass-tier="solid"` on `html` | Solid twin colour. Same rim and layout. |
| 1, frost | Default | Fill, blur, hairline |
| 2, refract | After `Hyaline.refract()`, Chromium only, on `hy-glass--refract` | Frost plus SVG displacement |

`Hyaline.tier()` writes the active tier to `html[data-glass-tier]`. Build and review at tier 1, then set `data-glass-tier="solid"` and check that nothing is lost.

Tier 2 works by referencing an SVG filter inside `backdrop-filter`, which only Chromium renders, so it is detected by engine. Treat it as a flourish on one or two small hero elements. It must never carry meaning.

## How much glass

Enough to read as a material, never enough to compete with content. The limits:

- The wash stays at 5% and the bevel at 30%. Stronger than that and panels start to look lit from inside.
- The field has two soft lights (top-left, and a smaller one top-right) so a blurred panel shows a gradient, not a flat tint. No coloured blobs.
- Controls get one lit top edge (white at 7%); the primary button also gets a 1px drop. Inputs are slightly sunk.
- No blur on anything that turns in 3D. Faces of a FlipCard or Cube are opaque `surface-overlay`.

## Performance

- Blur is the expensive part. Count blurring surfaces on screen: aim for six or fewer, and keep them out of long scrolling lists.
- Never animate `backdrop-filter`, or the size of a blurred surface. Move it with `transform`, fade it with `opacity`.
- A static backdrop. Animated gradients or video behind glass repaint every blurred surface each frame.
- Do not blur the scrim. The dialog above it already blurs.
- On low-power devices, drop to tier 0 with `data-glass-tier="solid"`. The design survives it by construction.

## Checklist

- [ ] The screen starts from a Backdrop, or uses solid surfaces.
- [ ] Only the outermost layer of each stack blurs.
- [ ] No `glass-2` directly on the field.
- [ ] Rim, edge and shadow present on every surface.
- [ ] Inputs and switches have a `line-strong` boundary.
- [ ] Looks right at tier 0 and in both themes.
