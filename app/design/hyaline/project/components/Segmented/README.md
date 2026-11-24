# Segmented

Two to five mutually exclusive options in a sunken track, with a glass thumb that slides to the selection. Used for view switches and filters.

## Use

- `hy-seg` is the track, `hy-seg__thumb` the moving pill, `hy-seg__item` each option. Call `Hyaline.segmented(root, onChange)` to wire selection, arrow keys and the thumb.
- Switching views: `role="tablist"` with `role="tab"` items and `aria-selected`.
- Filtering one list: `role="radiogroup"` with `role="radio"` items and `aria-checked`.
- Segments are equal width. Labels are one or two words; a count may follow the label.

## Motion

The thumb moves with `transform` over `dur-base` on `ease-out`. In React, give the thumb a shared `layoutId` and the `spring.settle` transition so it travels between items. No bounce.

## Don't

- Don't use more than five segments; use a menu.
- Don't use it for on/off. That is a Switch.
- Don't colour the thumb with the accent. Selection here is position and contrast.
