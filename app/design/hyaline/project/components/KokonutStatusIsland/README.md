# StatusIsland (KokonutUI)

A pill that reports background work and opens into the task list. This is KokonutUI's `status-island`, not a Hyaline lookalike: the card shows its real markup and Tailwind classes, captured from the running component.

## Install

```bash
npx shadcn@latest add @kokonutui/status-island
```

This needs the `@kokonutui` registry in `components.json` (see `06-kokonutui.md`). Without it: `npx shadcn@latest add kokonut-labs/kokonutui/status-island`. The component lands in your codebase as `components/kokonutui/status-island.tsx` and is yours to edit.

## What to know

The demo starts empty: its four buttons each start a task, and the island appears at the bottom and is announced through an `output` live region.

## In Hyaline

Use it where StatusIsland is specified. One island per app, in the top bar or bottom centre.

The card here is static: it shows the resting state. Hover, drag, timing and sound come with the installed React component, which uses Motion.

## Licence

MIT, (c) 2025 kokonutUI. Captured from `kokonut-labs/kokonutui` at commit `7e4bd77`.
