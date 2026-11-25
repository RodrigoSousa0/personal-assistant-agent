# Menu

A short list of actions or choices on one thing, opened from a button.

## Kinds

| Kind | Items | Notes |
| --- | --- | --- |
| Actions | `hy-menu__item` with `role="menuitem"`: icon, label, optional `hy-kbd` | Destructive items last, after a `hy-menu__sep`, as `hy-menu__item--danger` |
| Choices | `hy-option` with `role="menuitemradio"` or `menuitemcheckbox` and `aria-checked` | A `check` mark on the right shows the current choice; the menu stays open for checkboxes |
| Account | An identity row (avatar, name, plan), then actions | Opened from the Sidebar's account row |

Group related items under a `hy-menu__label` in `meta` type.

## Use

- `hy-glass hy-glass--3 hy-menu` with `role="menu"`. The trigger has `aria-haspopup="menu"`, `aria-expanded` and `aria-controls`. `Hyaline.disclose(trigger, menu)` opens and closes it and handles Escape.
- Position 8px below the trigger, left edges aligned; flip above when there is no room. `z-overlay`.
- Keyboard: arrows move, Enter or Space activates, Escape closes and returns focus, a letter jumps to the item.

## Motion

Materialise over `dur-base` from the trigger corner; dissolve over `dur-fast`.

## Don't

- Don't put more than seven items in a menu, or hide the only way to do something important in one.
- Don't use a menu for navigation between pages.
