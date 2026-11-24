# MobileShell

The frame every phone screen is built in: status bar, app bar, scrolling content and a floating tab bar. Read `05-mobile.md` for the rules behind it.

## Parts

| Part | Class | Notes |
| --- | --- | --- |
| Frame | `hy-phone hy-backdrop` | Preview only. In an app this is the window; the backdrop fills it edge to edge, under the system bars. |
| Status bar | `hy-statusbar` | Preview only. Leave the system inset clear and never draw glass under it. |
| App bar | `hy-appbar` | 56px, sits on the field with no fill. A back or close button on the left, a `title`, up to two icon actions on the right. |
| Large app bar | `hy-appbar--large` | For top-level tabs: actions on the first row, a 32px title on the second. It collapses to the small bar on scroll. |
| Content | `hy-phone__body` | One column, `space-4` side margins and gaps. Add `hy-phone__body--tabs` so the last item clears the tab bar. |
| Tab bar | `hy-glass hy-tabbar` | A floating glass bar 12px from the edges, 68px tall. Three to five `hy-tabbar__item`s, each an icon over a 12px label. |
| Centre action | `hy-tabbar__action` | Optional 52px `accent` circle in the middle slot for the app's one verb. |
| Floating action | `hy-fab` | A 56px `accent` button above the tab bar, for screens whose main action is "add". Not together with a centre action. |

## Rules

- Touch targets are 48px at least, with 8px between them. Icon buttons in the app bar are 48px.
- The current tab has `aria-current="page"`: `ink` label, icon in `accent-text` on an `accent-soft` pill. Labels are always shown.
- Tabs are places, not actions. Tapping the current tab scrolls to top; tabs keep their own scroll position and history.
- Primary actions live in the bottom third of the screen. Destructive ones never sit where the thumb rests.
- One blurred surface on screen at rest (the tab bar). Cards on the field may blur; cards inside a sheet may not.

## Don't

- Don't use more than five tabs, a hamburger drawer, or tabs that scroll sideways.
- Don't put a glass bar at the top as well as the bottom. The top bar stays on the field.
