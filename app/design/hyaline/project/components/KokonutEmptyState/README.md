# EmptyState (KokonutUI)

A panel with nothing in it yet, and the action that fills it. This is KokonutUI's `empty-state`, not a Hyaline lookalike: the card shows its real markup and Tailwind classes, captured from the running component.

## Install

```bash
npx shadcn@latest add @kokonutui/empty-state
```

This needs the `@kokonutui` registry in `components.json` (see `06-kokonutui.md`). Without it: `npx shadcn@latest add kokonut-labs/kokonutui/empty-state`. The component lands in your codebase as `components/kokonutui/empty-state.tsx` and is yours to edit.

## What to know

A header with a live count, a small stacked-card illustration built from divs, a title, one sentence and two buttons.

## In Hyaline

Use it where EmptyState is specified. The illustration is abstract shapes, never a character.

The card here is static: it shows the resting state. Hover, drag, timing and sound come with the installed React component, which uses Motion.

## Licence

MIT, (c) 2025 kokonutUI. Captured from `kokonut-labs/kokonutui` at commit `7e4bd77`.
