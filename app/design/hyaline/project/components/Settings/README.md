# Settings

The same system with no glass: a reading and form page on solid surfaces.

## Structure

- `canvas` page ground, one column up to 720px wide, left-aligned in the content area.
- Breadcrumb, a `display-sm` title, one sentence saying what the page controls and when changes take effect.
- Each group is a `section.hy-section`: solid `surface`, a `line` border, `radius-lg`, `space-6` padding. A `title` and one line of description, then rows separated by hairlines.
- Settings that apply at once are Switch rows (`hy-section__row`). Settings saved together are fields followed by one right-aligned primary button for that section.
- Sections are `space-6` apart. Dangerous actions (delete workspace) go in a last section, each behind a Dialog.

## Why no glass

Forms and long text need a steady ground. Law 1 says glass needs a backdrop, and a settings page has none worth looking through. The tokens, type, radius and spacing are unchanged, so the page still reads as the same product.

## Don't

- Don't mix instant switches and a Save button in one section. People cannot tell what is saved.
- Don't put settings in a dialog when they have their own page.
- Don't disable Save until something changes without also saying "No changes to save".
