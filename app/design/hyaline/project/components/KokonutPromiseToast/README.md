# PromiseToast (KokonutUI)

A toast that follows one task from start to result. This is KokonutUI's `promise-toast`, not a Hyaline lookalike: the card shows its real markup and Tailwind classes, captured from the running component.

## Install

```bash
npx shadcn@latest add @kokonutui/promise-toast
```

This needs the `@kokonutui` registry in `components.json` (see `06-kokonutui.md`). Without it: `npx shadcn@latest add kokonut-labs/kokonutui/promise-toast`. The component lands in your codebase as `components/kokonutui/promise-toast.tsx` and is yours to edit.

## What to know

The demo lists three tasks; each lands a toast in the `Notifications` region below, which is a polite live region. One of them fails once so the error state can be seen.

## In Hyaline

Use it for the Progress kind of Toast.

The card here is static: it shows the resting state. Hover, drag, timing and sound come with the installed React component, which uses Motion.

## Licence

MIT, (c) 2025 kokonutUI. Captured from `kokonut-labs/kokonutui` at commit `7e4bd77`.
