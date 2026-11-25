# Backdrop

The field behind the glass. Glass with nothing behind it is a grey box, so every glass screen starts by choosing a backdrop, and each product gets its own.

## Kinds

| Class | What it is | Use for |
| --- | --- | --- |
| `hy-backdrop` | `field-base` to `field-deep` with two cool `field-glow` blooms and one warm `field-warm` bloom | The default |
| `+ hy-backdrop--grain` | Fine noise over the gradient | Large viewports; hides banding and gives blur texture |
| `+ hy-backdrop--dots` | A 24px dot field in `ink`, faded towards the edges | Tools, canvases, chat |
| `+ hy-backdrop--grid` | A 48px line grid, fainter than the dots | Technical and data products |
| `+ hy-backdrop--photo` | An image in `--hy-photo` under `field-veil` | Products with a place or a subject worth showing |
| plain `canvas` | No backdrop | Reading pages and long forms. No glass. |

Six ready-made fields are in the Backdrops asset group, and three tileable patterns in Patterns. Set a field as the page's `background-image` with `background-size: cover`.

## The backdrop contract

| Theme | Rule |
| --- | --- |
| Dusk | Nothing behind glass brighter than `field-warm`. Photos always take `field-veil`. |
| Day | Nothing behind glass darker than `field-deep`. Photos always take `field-veil`. |
| Both | One warm bloom per view. Detail under glass stays low-frequency: no text, no sharp edges, no faces. Patterns stay under 16% strength. |

## Don't

- Don't animate the backdrop. Movement behind blur repaints every glass surface each frame.
- Don't combine dots and grid, stack two backdrops, or put a backdrop inside a panel.
- Don't use the field colours for UI fills. They are scenery.
