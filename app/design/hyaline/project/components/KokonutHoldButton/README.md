# HoldButton (KokonutUI)

A button that fires only after being held. This is KokonutUI's `hold-button`, not a Hyaline lookalike: the card shows its real markup and Tailwind classes, captured from the running component.

## Install

```bash
npx shadcn@latest add @kokonutui/hold-button
```

This needs the `@kokonutui` registry in `components.json` (see `06-kokonutui.md`). Without it: `npx shadcn@latest add kokonut-labs/kokonutui/hold-button`. The component lands in your codebase as `components/kokonutui/hold-button.tsx` and is yours to edit.

## What to know

A fill sweeps across while it is held and drains if released early. `data-complete` on the button marks the finished state, and a polite live region announces it.

## In Hyaline

Use it where HoldButton is specified. Hyaline's own HoldButton is the plain-HTML equivalent.

The card here is static: it shows the resting state. Hover, drag, timing and sound come with the installed React component, which uses Motion.

## Licence

MIT, (c) 2025 kokonutUI. Captured from `kokonut-labs/kokonutui` at commit `7e4bd77`.
