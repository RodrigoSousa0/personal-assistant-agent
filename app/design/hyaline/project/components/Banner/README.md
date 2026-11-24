# Banner

A message that stays in the page, next to what it is about, until it stops being true.

## Use

- `div.hy-banner`: a tone icon, a `hy-banner__body` with a bold first sentence and one more sentence, then at most one action and an optional dismiss button.
- Tones: default `info`, `hy-banner--positive`, `hy-banner--warning`, `hy-banner--danger`. Each has its own icon shape (info circle, check circle, triangle, alert circle) as well as its colour.
- Fill is the tone at 12% with a border at 34%; text stays `ink`.
- `role="status"` for information, `role="alert"` for errors that need attention now.
- Place it at the top of the panel or section it concerns. A banner about the whole product goes above the page content, full width.

## Banner, Toast or Dialog

| | Stays | Blocks | Use for |
| --- | --- | --- | --- |
| Banner | Until resolved | No | A condition of the page: limits, maintenance, validation summary |
| Toast | Seconds | No | The result of an action just taken |
| Dialog | Until answered | Yes | A decision that must be made first |

## Don't

- Don't stack more than two banners. Merge them or link to a list.
- Don't use a banner for marketing.
- Don't make the only copy of an error a banner that can be dismissed.
