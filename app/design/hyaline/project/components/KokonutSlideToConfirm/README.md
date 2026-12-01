# SlideToConfirm (KokonutUI)

A handle dragged across a track to confirm. This is KokonutUI's `slide-to-confirm`, not a Hyaline lookalike: the card shows its real markup and Tailwind classes, captured from the running component.

## Install

```bash
npx shadcn@latest add @kokonutui/slide-to-confirm
```

This needs the `@kokonutui` registry in `components.json` (see `06-kokonutui.md`). Without it: `npx shadcn@latest add kokonut-labs/kokonutui/slide-to-confirm`. The component lands in your codebase as `components/kokonutui/slide-to-confirm.tsx` and is yours to edit.

## What to know

`data-phase` on the root tracks the state, starting at `idle`. The handle is a real button whose label says Enter also confirms; it swaps its arrow for a spinner and then a check.

## In Hyaline

Use it where SlideToConfirm is specified: payments, deploys, anything with an effect outside the screen.

The card here is static: it shows the resting state. Hover, drag, timing and sound come with the installed React component, which uses Motion.

## Licence

MIT, (c) 2025 kokonutUI. Captured from `kokonut-labs/kokonutui` at commit `7e4bd77`.
