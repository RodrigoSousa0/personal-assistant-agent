# Skeleton

A placeholder with the shape of content that is still loading.

## Choosing a loader

| Wait | Show |
| --- | --- |
| Under 100ms | Nothing |
| 100ms to 1s | The busy state of the control that was pressed (`aria-busy` on the Button) |
| Over 1s | Skeletons in the layout the content will take |
| Over 10s | Skeleton plus a line of text saying what is happening |

## Use

- `hy-skel` blocks inside the real container (the same glass card, the same table rows) at the real sizes, so nothing moves when content lands.
- Set `aria-busy="true"` and an `aria-label` on the container. The blocks themselves are decorative.
- When data arrives, swap in the content and run one materialise on the container. Do not animate each block out.

## Motion

A `glass-control-hover` band sweeps across every 1.4s. It is a functional loop and the only looping animation in the system. Under reduced motion the band stops and the blocks stay still.

## Don't

- Don't show skeletons for content that is already cached.
- Don't use a spinner in the middle of an empty panel.
