# KokonutUI in Hyaline

Hyaline's look since version 3 is taken from three sources the system was asked to follow: KokonutUI, motion.dev and anime.js. KokonutUI is also used directly: its components are open source under the MIT licence, so the KokonutUI group in this system holds the real ones.

## What comes from where

| Source | What Hyaline takes |
| --- | --- |
| KokonutUI | Real components (the KokonutUI group). The neutral palette built from one ink at several strengths, the 13% hairline, 8px control radius, Geist and Geist Mono. |
| motion.dev | The Motion library for component motion. Near-black field, glass as a 4% white tint under a hairline with a 20px blur, the 32px line grid, diagonal hairline stripes, mono for small labels. |
| anime.js | The anime.js library for timelines, stagger, SVG drawing and text splitting. Status colours used as a code: one hue per meaning. |

Hyaline's own components (every group except KokonutUI) are plain HTML and CSS on these tokens, so they work without React.

## Using a KokonutUI component

Add the registry once, in `components.json`:

```json
{ "registries": { "@kokonutui": "https://kokonutui.com/r/{name}.json" } }
```

Then install by name:

```bash
npx shadcn@latest add @kokonutui/hold-button
```

The form without a registry entry is `npx shadcn@latest add kokonut-labs/kokonutui/hold-button`.

They need React 19, Tailwind CSS 4, `motion` and `lucide-react`. They style themselves with Tailwind's zinc scale and a `dark` variant, which sits naturally on Hyaline's neutral tokens. In a Hyaline project, bind the variant to the theme attribute:

```css
@custom-variant dark (&:where(:root:not([data-theme="day"]) *));
```

## Which one to use

| Need | Without React | With React |
| --- | --- | --- |
| Hold to confirm | HoldButton | KokonutHoldButton |
| Slide to confirm | SlideToConfirm | KokonutSlideToConfirm |
| Background tasks | StatusIsland | KokonutStatusIsland |
| Agent approval | ApprovalCard | KokonutToolApproval |
| Empty view | EmptyState | KokonutEmptyState |
| Upload | Dropzone | KokonutFileUpload |
| Theme toggle | ThemeSwitch | KokonutSwitchButton |
| Progress toast | Toast | KokonutPromiseToast |
| Two-sided card | FlipCard | KokonutCardFlip |
| Values that change while you watch | NumberTicker, SplitFlap | KokonutBoardingPass |
| A pile of notifications | CardStack, Toast | KokonutNotificationStack |
| One metric with its chart | StatCard, LineChart | KokonutMetricCard |
| A small count of people | NumberStepper | KokonutTeamSelector |
| One bounded value on a dial | Gauge, Slider | KokonutDetentDial |
| Picking a meeting time | Calendar | KokonutSlotPicker |

Two captures are edited, and say so in their source comment: in the boarding pass the copies of digits that were half-way through leaving were removed so the resting state shows, and in the notification stack one real business name in the demo copy was replaced with a generic one.

KokonutUI has over a hundred components; the group here is a selection. Any other can be added the same way, and should be checked in both themes on a Hyaline backdrop first.

## Licence

KokonutUI is MIT licensed, (c) 2025 kokonutUI. The notice that must travel with copies:

> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

Lucide icons are ISC licensed. Geist and Geist Mono are under the SIL Open Font License.
