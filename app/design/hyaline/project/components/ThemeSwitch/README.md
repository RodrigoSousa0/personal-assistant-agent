# ThemeSwitch

Switches between Dusk and Day.

## Forms

| Form | Use for | Markup |
| --- | --- | --- |
| Switch | A top bar or a menu, where one tap flips the theme | `button.hy-theme` with `role="switch"`, a `moon` and a `sun` icon; `aria-checked="true"` means Day |
| Segmented | A settings page, where "follow the system" is a real choice | A Segmented with System, Dusk and Day |

## Behaviour

- Set `data-theme="dusk"` or `"day"` on `<html>`. Every token has a value for both, so nothing else changes.
- Default to the system setting (`prefers-color-scheme`), remember an explicit choice per device, and apply it before first paint so the page does not flash.
- The switch flips instantly. Do not cross-fade the whole page: blur surfaces repaint for the length of the fade.

## Don't

- Don't offer more than the two themes plus System. A product's variety comes from its backdrop and accent preset, chosen by the designer, not by a picker in the UI.
- Don't hide the switch behind an icon that only shows the current state with no label for assistive tech.
