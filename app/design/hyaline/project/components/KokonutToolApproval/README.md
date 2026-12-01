# ToolApproval (KokonutUI)

An agent asks before it runs a tool. This is KokonutUI's `ai-tool-approval`, not a Hyaline lookalike: the card shows its real markup and Tailwind classes, captured from the running component.

## Install

```bash
npx shadcn@latest add @kokonutui/ai-tool-approval
```

This needs the `@kokonutui` registry in `components.json` (see `06-kokonutui.md`). Without it: `npx shadcn@latest add kokonut-labs/kokonutui/ai-tool-approval`. The component lands in your codebase as `components/kokonutui/ai-tool-approval.tsx` and is yours to edit.

## What to know

A tray holding one card: the tool's name and kind, the exact command in a `pre`, the agent's reason, a "Don't ask again" checkbox, and Deny and Allow.

## In Hyaline

Use it where ApprovalCard is specified. Keep it inline in the thread, where the agent stopped.

The card here is static: it shows the resting state. Hover, drag, timing and sound come with the installed React component, which uses Motion.

## Licence

MIT, (c) 2025 kokonutUI. Captured from `kokonut-labs/kokonutui` at commit `7e4bd77`.
