# Mobile

Hyaline on a phone is the same material with tighter rules: fewer blurred surfaces, bigger targets, one column, and the important things at the bottom.

## What changes from the web

| Web | Phone |
| --- | --- |
| Sidebar or Dock | A floating glass tab bar, three to five places |
| NavBar | An app bar on the field with no fill |
| Dialog, Sheet, Menu | BottomSheet |
| Toast, bottom-right | Snackbar above the tab bar |
| Hover, Tooltip | Nothing. Labels are always visible; long-press is never the only way |
| DataTable | CellList rows that open a detail screen |
| Targets 40px | Targets 48px, 8px apart |
| `space-6` page inset | `space-4` page inset |

Everything else is unchanged: tokens, type roles, radius, the five laws, the motion vocabulary.

## Layout

- One column. The only things side by side are a label and its value, or two to three equal small cards.
- Sizes are in CSS px on the web and map one to one to dp on Android and pt on iOS. Type sizes map to sp on Android and must scale with the system font setting; test at 200%.
- Body text is 16px, secondary 14px, meta 12px. The app-bar title is 18px; a large title is 32px.
- Respect the system insets. The backdrop runs edge to edge under the status and gesture bars; content and glass stay inside them.
- Thumb zone: primary actions in the bottom third, navigation at the bottom edge, rarely used and destructive actions at the top or behind a row.

## Glass budget

Blur costs more on a phone, and small screens leave less backdrop showing. So:

| Surface | Fill | Blurs |
| --- | --- | --- |
| Tab bar | `glass-1` | Yes. The one blurred bar at rest. |
| Cards on the field | `glass-1` | Yes, with `blur-md` instead of `blur-lg`; up to about six on screen |
| Bottom sheet, snackbar | `glass-3` | Yes |
| Anything inside a card or sheet | `glass-2` or `glass-control` | No |
| Rows that slide, code, images, timers' digits | solid `surface-raised` | No |

- If scrolling drops frames on a mid-range phone, drop to tier 0 (solid `surface` with the rim kept) for cards and keep blur only on the tab bar and sheets. The design must still look finished at tier 0.
- Never animate blur radius, and never move a blurred surface over a moving backdrop.
- In a native app the blur comes from the platform, not from CSS. The fills, rims, radii and shadows in the tokens carry over as they are; which native blur API to use is a per-project decision and is not specified here.

## Navigation

- Tabs are top-level places. Each keeps its own stack and scroll position.
- Going deeper pushes a screen with a back arrow; a short task opens a BottomSheet; a full-screen task with its own Close (a timer, a composer) covers the tab bar.
- The system back gesture always does what the visible back or close control does.

## Motion

- Screens push with the platform's own transition. Hyaline's patterns apply inside a screen.
- Sheets and swipe rows follow the finger 1:1 and settle with `settle`. Thrown objects use `carry`.
- One orchestrated moment per screen at most: a staggered materialise on first load, or a reward count-up. Never both.
- Haptics, where the platform has them, mark the same moments as motion: a light tick on a toggle, a firmer one when a hold completes. No haptic without a visible change.

## Components for phones

MobileShell, BottomSheet, CellList, SwipeRow, QuestCard, LevelBar, StatRadar, Streak, AppShield, FocusTimer, DayDial and OnboardingChat, with MobileHome as the reference screen. Web components that work unchanged at phone width: Button, Chip, Checkbox, Switch, Slider, Field, NumberStepper, PinInput, Badge, Meter, Banner, EmptyState, Skeleton, Composer, Thread, ApprovalCard, HoldButton, SlideToConfirm.

## Checklist

- [ ] Every target is 48px or more and nothing important is in the top corners only.
- [ ] One blurred bar at rest; nothing blurred inside a sheet or a card.
- [ ] The screen is complete and readable at tier 0, at 200% text size, and in both themes.
- [ ] Every gesture (swipe, drag, hold) has a visible, tappable equivalent.
- [ ] The back gesture, the scrim and the close button all dismiss the same way.
