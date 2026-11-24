/** Hyaline runtime helpers, exposed as window.Hyaline by components/bundle.js. */

export interface SpringPreset { type: 'spring'; visualDuration: number; bounce: number }

export interface HyalineRuntime {
  version: string;
  /** Durations in seconds, matching the dur-* tokens. */
  dur: { instant: number; fast: number; base: number; slow: number; scene: number; stagger: number };
  /** Cubic beziers matching the ease-* tokens. */
  ease: { out: number[]; in: number[]; inOut: number[] };
  /** Motion transitions: snap and settle for chrome, carry for dragged objects. */
  spring: { snap: SpringPreset; settle: SpringPreset; carry: SpringPreset };
  /** The same preset as an anime.js ease. */
  animeSpring(name: 'snap' | 'settle' | 'carry'): unknown;
  /** True when the person prefers reduced motion. */
  reduced(): boolean;
  /** Detects and writes html[data-glass-tier]. */
  tier(): 'solid' | 'frost' | 'refract';
  /** Opts in to tier 2 refraction. Chromium only; returns false elsewhere. */
  refract(scale?: number): boolean;
  /** The entrance: opacity, 8px rise, 2% scale. */
  materialise(target: string | Element | Element[], opts?: { duration?: number; delay?: number; stagger?: boolean }): unknown;
  /** The exit: opacity and scale, no travel. */
  dissolve(target: string | Element | Element[], opts?: { duration?: number }): unknown;
  /** Wires a .hy-seg: thumb position, aria state, arrow keys. */
  segmented(root: Element, onChange?: (index: number, item: Element) => void): { select(index: number, focus?: boolean): void };
  /** Wires a button[role=switch]. */
  toggle(el: Element, onChange?: (on: boolean) => void): void;
  /** Pointer-following highlight on every .hy-spot inside root (default: document). */
  spotlight(root?: ParentNode): void;
  /** Keeps a range input's fill in step with its value. */
  slider(el: HTMLInputElement, onInput?: (value: number) => void): void;
  /** Wires a .hy-tabs tablist: selection, underline, arrow keys. */
  tabs(root: Element, onChange?: (index: number, tab: Element) => void): void;
  /** Wires a .hy-ind nav: the pill slides to the current item. */
  indicator(root: Element): void;
  /** Wires a .hy-cmd palette: filtering and arrow-key selection. */
  command(root: Element): void;
  /** Hold to confirm: fills while pressed, drains on early release. */
  hold(el: Element, ms?: number, onDone?: () => void): { reset(): void };
  /** Slide to confirm: drag the thumb to the end. */
  slide(root: Element, onDone?: () => void): void;
  /** Wires a .hy-stepper (minus, input, plus). */
  stepper(root: Element): void;
  /** Wires a .hy-pin code input: auto-advance, backspace, paste. */
  pin(root: Element, onDone?: (code: string) => void): void;
  /** Wires a .hy-tags input: Enter or comma adds, Backspace removes. */
  tags(root: Element): void;
  /** Opens and closes a panel from a trigger with materialise and dissolve; Escape closes. */
  disclose(trigger: Element, panel: HTMLElement): { set(open: boolean): void };
  /** Bottom sheet: drag the handle between detents (visible heights in px, ascending). */
  bottomSheet(sheet: HTMLElement, detents: number[]): { go(index: number): void };
  /** Swipe row: drag left to reveal the actions behind it. */
  swipe(root: Element): { open(): void; close(): void };
  /** Tilt: the element leans up to `max` degrees (default 9) towards the pointer and settles on leave. Sets --hy-rx, --hy-ry, --hy-gx, --hy-gy, --hy-glare. */
  tilt(el: HTMLElement, max?: number): void;
  /** Magnetic: within `radius` px (default 90) the element is pulled `pull` (default 0.35) of the way to the pointer. */
  magnetic(el: HTMLElement, radius?: number, pull?: number): void;
  /** Number ticker: builds one rolling column per digit of `value` (for example "1,840"); call again to roll to a new value. */
  ticker(el: HTMLElement, value: string | number): void;
  /** Scramble: settles `text` into the element left to right over `ms` (default 700). */
  scramble(el: HTMLElement, text: string, ms?: number): void;
  /** Split-flap board: flips each cell of a .hy-flap to spell `text`. */
  flap(root: HTMLElement, text: string): void;
  /** Runs cb once Motion and anime.js are available. */
  ready(cb: () => void): void;
}

declare global { interface Window { Hyaline: HyalineRuntime } }
