# John AI command line, v2: identity, interactive session and menus

| | |
|---|---|
| Status | Design for D11.9 (owner request, Rodrigo, 8 Nov 2026: "the cli app could use a more detailed design, on the UX/UI part, like hermes, more colours, art, menus, etc."). Nothing is built yet: this is what Rodrigo sees first. The mock-ups are drawn as styled terminal windows in [`john-cli-design-v2-gallery.html`](archive/john-cli-design-v2-gallery.html). |
| Extends | [`john-cli-design.md`](john-cli-design.md) ("v1") and [`../slices/D11.7-setup-and-tools.md`](../slices/D11.7-setup-and-tools.md) ("D11.7"). **Everything in v1 and D11.7 still holds unless a section below says it replaces it.** Section 0 lists every replacement. |
| Scope | Presentation only: banner art, colour skins, glyphs, the interactive `john` session (prompt, completion, history, toolbar, replies, thinking feedback), keyboard menus and pickers, and the restyled screens `status`, `onboard`, `doctor`, `update`, `tools`, the error screen and the help screen. No new behaviour except the small seams of section 8.3. |
| Stack | Python 3.12, Rich 15.0.0 (already in `uv.lock`) for every screen; **prompt_toolkit 3.0.53 proposed** (section 8.1) for the interactive prompt and the menus. Windows Terminal and the classic console on Windows 11 first, Linux second. |
| Example values | All synthetic, the same as v1 and D11.7: owner `owner_demo`, bot `@john_example_bot`, Telegram account `•••••4821`, events "Dinner with Mark" and "Dentist", tasks "Book flights for Christmas", "Renew library card", "Return the borrowed drill". Fixture clock: Wednesday 28 October 2026, 14:32 Europe/Brussels. |

**How to read the mock-ups.** As in v1: `[role]text[/]` draws `text` in a style role, `[typed]` is
what the owner types. The tags are documentation only; the code never builds markup from data
(v1 7.2). Roles new in v2 are listed in 1.2; `[bar]`, `[menu]` and `[sel]` mark a line on the
toolbar, menu or selected-row fill, and the spaces inside them are that fill (the one place a
trailing space is drawn). A block is drawn at the width named above it, and
no line, with the tags removed, is longer than that width (checked by a script over this file).
Unless a block says "plain", removing the tags gives the `NO_COLOR` rendering of the same screen.

---

## 0. What v2 replaces, and what it adds

| v1 / D11.7 rule | v2 | Section |
|---|---|---|
| v1 2.1: only the 16 ANSI colour names; never hex or 256 colours | **Named skins** with exact hex values, explicit 256-colour values and a dark and a light variant. The v1 palette survives unchanged as the `ansi` skin, which every terminal without 256 colours, and every terminal whose background is unknown, gets automatically | 1.2 |
| v1 2.4: "No rules, banners or art. The title line is the banner." | A **banner** in block letters at the start of the session, `john onboard`, `john --help` and the first-run card. Screens get a **title strip** with a rule under it. Pipes, `--json` and the screen-reader profile keep the v1 title line | 1.1, 4.0 |
| v1 2.2: "no emoji anywhere" | Emoji are allowed in **one place**: as the first symbol of a code-written result line (✅ ❌ ⚠️ 👉 ⏳ ⏰ 🆕), the same markers Telegram shows (D11.8), on terminals that draw them. Everywhere else the one-cell glyphs of v1 stay | 1.3, 2.7 |
| v1 2.1: no reverse video, no background colour | Background fills are allowed for three surfaces only: the toolbar, the menu rows and the selected row of a menu. In the `ansi` and `mono` skins they are reverse video, so the selection is visible without colour | 1.2, 3.1 |
| v1 2.4: panels for two things only (pairing card, approval card) | Also the confirmation card (calendar, guests, skills, sources, forget), the error card and the choice bars under a card. Panels stay `min(W - 2, 64)` wide and never nest | 2.7, 3.6, 4.6 |
| v1 5.5: completion and history with the standard library only; none on Windows | **prompt_toolkit**: a completion menu, ghost text, history and reverse search on Windows too, plus a toolbar. The v1 standard-library path stays as the fallback | 2.4 to 2.6, 8.1 |
| v1 5.1: numbered pick (1 to 9, Enter cancels) | **Keyboard menus** (arrows, Enter, Esc, numbers, type to filter). The numbered pick stays as the fallback, word for word | 3 |
| v1 7.4: no new dependency | One proposed dependency: prompt_toolkit (BSD-3-Clause) and its one dependency, wcwidth (MIT) | 8.1 |
| v1 5.4: spinner shows elapsed time after 10 s | Unchanged, plus **activity lines** above the spinner while John AI answers (seam 8.3 b), and Esc cancels | 2.7 |
| D11.7 3.2 style roles: step numbers muted | Step numbers in `accent2`, bold | 4.2 |

**New principles** (P1 to P8 of v1 and P9 to P11 of D11.7 stay):

| # | Principle | How it is tested |
|---|---|---|
| P12 | **Decoration is optional.** Art, colour, rules, boxes, backgrounds and animation carry no meaning of their own. Remove them all and every screen still says the same thing in the same order. | The screen-reader snapshot of every screen equals its plain-pipe snapshot except for the prompts. `test_strip_decoration`: the text of the `color` render, with art, rules and box lines removed, equals the `plain` render. |
| P13 | **Provenance is drawn by code.** Only code draws a marker, a record bar, a panel, a menu, the toolbar or the reply label. Text that came from the model is drawn in a muted gutter, never styled, with box-drawing and block characters removed; nothing the model writes can produce a record bar. | `test_model_text_cannot_draw_a_record`: a reply whose text contains `▌ ✅ Added: ...`, box characters, ANSI escapes and Rich markup renders inside the gutter, unstyled, with no record bar; the record bar appears only for `RecordLine` objects. |
| P14 | **Keyboard first, typing always works.** Every menu works with ↑ ↓ Enter Esc, with the numbers 1 to 9, and by typing the command it stands for. After a choice the typed equivalent is echoed (`→ /done obl_81c0de`) and the same dispatcher runs it, so a menu adds no behaviour. | `test_menu_parity`: for each menu action the channel receives exactly the line the typed command sends. |
| P15 | **A skin changes colours only.** Words, markers, order, spacing and widths are identical in every skin and both polarities. | `test_skins_identical_text`: the `harbor`, `ember`, `ansi` and `mono` renders of every screen, with styles removed, are byte-identical. |

---

## 1. Identity

### 1.1 Banner art

The banner is the product's face. It is original to this project (no Hermes art is used) and is
drawn from code constants in a new `src/pa/cli/art.py`. It appears only where a person has just
arrived: the session start (`john`), the `john onboard` welcome, `john --help` on a terminal and
the first-run card. It never appears in `status`, `doctor`, `tools`, `logs`, `update` or any verb's
output, in a pipe, in `--json` or in the screen-reader profile.

| Profile and width | Banner |
|---|---|
| Unicode, `W >= 72` | **Wide**: "JOHN AI" in 6-row block letters (49 columns), info column on the right (27 columns) |
| Unicode, `56 <= W < 72` | **Small**: "JOHN AI" in 3-row line letters (24 columns), info on the right |
| Unicode, `W < 56` | **Small**, info under the letters |
| ASCII glyph set, live terminal (legacy console, `--ascii`) | **ASCII**: "JOHN AI" in 5-row ASCII letters (50 columns), info under it |
| Pipe, `TERM=dumb`, `--json`, screen reader | **None**: the v1 title line (`John AI · personal mode · owner_demo`) |

Colours: the rows of "JOHN" run from `brand1` (top) to `brand4` (bottom); "AI" is `accent2` on every
row; the info column is `bold` for the product name, `muted` for the tagline and the clock, and the
mode in `warn` when it is demo mode. Box-drawing characters are East Asian "ambiguous" width; the
layout assumes one cell, as Rich and Windows Terminal do. A CJK-locale terminal that draws them
two cells wide should use `--ascii` (the ASCII banner then appears).

Wide banner, session start (80 columns; tags name the style role):

```text
[brand1]     ██╗ ██████╗ ██╗  ██╗███╗   ██╗[/]   [accent2] █████╗ ██╗[/]
[brand1]     ██║██╔═══██╗██║  ██║████╗  ██║[/]   [accent2]██╔══██╗██║[/]   [bold]John AI[/] [muted]0.1.0[/]
[brand2]     ██║██║   ██║███████║██╔██╗ ██║[/]   [accent2]███████║██║[/]   [muted]your local assistant[/]
[brand3]██   ██║██║   ██║██╔══██║██║╚██╗██║[/]   [accent2]██╔══██║██║[/]
[brand4]╚█████╔╝╚██████╔╝██║  ██║██║ ╚████║[/]   [accent2]██║  ██║██║[/]   personal mode [muted]·[/] owner_demo
[brand4] ╚════╝  ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝[/]   [accent2]╚═╝  ╚═╝╚═╝[/]   [muted]Wed 28 Oct · 14:32[/]
```

Small banner (60 columns):

```text
[brand1]  ╻ ┏━┓ ╻ ╻ ┏┓╻[/]    [accent2]┏━┓ ╻[/]   [bold]John AI[/] [muted]0.1.0[/]
[brand2]  ┃ ┃ ┃ ┣━┫ ┃┗┫[/]    [accent2]┣━┫ ┃[/]   personal mode [muted]·[/] owner_demo
[brand4]┗━┛ ┗━┛ ╹ ╹ ╹ ╹[/]    [accent2]╹ ╹ ╹[/]   [muted]Wed 28 Oct · 14:32[/]
```

ASCII banner, legacy console (79 columns; Win32 colours of the `ansi` skin):

```text
[accent]     _    ___    _   _   _   _[/]         [bold]_      ___[/]
[accent]    | |  / _ \  | | | | | \ | |[/]       [bold]/ \    |_ _|[/]
[accent] _  | | | | | | | |_| | |  \| |[/]      [bold]/ _ \    | |[/]
[accent]| |_| | | |_| | |  _  | | |\  |[/]     [bold]/ ___ \   | |[/]
[accent] \___/   \___/  |_| |_| |_| \_|[/]    [bold]/_/   \_\ |___|[/]
John AI 0.1.0 | personal mode | owner_demo | Wed 28 Oct 14:32
```

Rules:

- The info column holds facts only: version, mode, owner, local date and time. Never a tagline
  that changes, never a joke, never a count that needs the network.
- An owner name longer than the column is shortened with `…` (`shorten()`); the full name is in
  the toolbar and `john status`.
- The art is drawn once per session start. `/clear` redraws the small banner, not the wide one.
- In demo mode the mode fact is `[warn]demo mode[/]`, and the v1 `! Demo mode.` block follows the
  banner as it follows the title today.

### 1.2 Skins

A skin is a table from style role to colour. It changes nothing but colour (P15). Four skins ship;
the owner picks one with `john skin <name>` or `/skin <name>`, and the background polarity with
`john theme dark|light|auto` or `/theme ...`. Both are saved in `<data dir>\cli.json` (only these
two keys) and can be overridden for one run with `JOHN_SKIN` and `JOHN_THEME`.

| Skin | Character | When it is used |
|---|---|---|
| `harbor` (default) | Teal and sea-green with a coral highlight. Calm, readable, distinct from the gold of Hermes | Default on a terminal with 256 colours or true colour and a known background |
| `ember` | Gold and amber with a rose highlight, for owners who want the warm Hermes feel without its glare | By choice |
| `ansi` | The v1 palette, unchanged: the 16 ANSI names, mapped by the terminal's own theme | Automatically on a 16-colour terminal, the legacy console, and whenever the background polarity is unknown; also by choice |
| `mono` | No hue at all: bold, dim, underline and reverse only | By choice (for owners who find colour distracting); what `NO_COLOR` gives |

**Roles.** v1's roles keep their meaning; v2 adds the rest.

| Role | Used for | v1 role |
|---|---|---|
| `accent` | Product name, headings, the prompt, the spinner, focus in menus | yes |
| `accent2` | "AI" in the banner, step numbers, the active step on the plan rail | new |
| `brand1` to `brand4` | Banner gradient, the progress bar fill | new |
| `ok`, `warn`, `error` | Markers and short state words (v1 rules: never a sentence) | yes |
| `muted` | Secondary text: labels, hints, times, the reply gutter, ghost text, menu meta | yes |
| `id` | IDs, codes, handles, skill and server names | yes |
| `cmd` | Commands and keys the owner types (bold, no colour) | yes |
| `link` | URLs (underlined) | yes |
| `border` | Panel borders, the title-strip rule, the input rule | new (v1 used `muted`) |
| `toolbar_bg`, `toolbar_fg`, `toolbar_key` | The bottom toolbar: fill, text, the owner name | new |
| `menu_bg`, `menu_fg`, `menu_sel_bg`, `menu_sel_fg`, `menu_meta` | Completion menu and pickers: row fill, text, selected row, the second column | new |

**Exact values.** Each cell is the true-colour hex and the 256-colour index used when the terminal
has 256 colours (an explicit choice per role, not the nearest match, so contrast holds in both).

| Role | harbor dark | harbor light | ember dark | ember light |
|---|---|---|---|---|
| `brand1` | `#7FF0E0` 122 | `#0D9488` 30 | `#FFE29A` 222 | `#B7791F` 136 |
| `brand2` | `#3FD9C8` 80 | `#0F766E` 23 | `#F9C74F` 221 | `#975A16` 94 |
| `brand3` | `#22B8CF` 38 | `#0E7490` 24 | `#F8961E` 208 | `#B45309` 130 |
| `brand4` | `#4C9AFF` 69 | `#1D4ED8` 25 | `#F3722C` 202 | `#C2410C` 166 |
| `accent` | `#3FD9C8` 80 | `#0F766E` 23 | `#F9C74F` 221 | `#8A5A00` 94 |
| `accent2` | `#FF9E7A` 216 | `#C2410C` 130 | `#FF8FA3` 211 | `#BE185D` 125 |
| `ok` | `#5BD98A` 78 | `#15803D` 22 | `#7EE2A8` 115 | `#1A7F37` 22 |
| `warn` | `#F7C04A` 221 | `#A15C07` 94 | `#FF9F5A` 215 | `#B4400A` 130 |
| `error` | `#FF6B6B` 203 | `#B91C1C` 124 | `#FF6B6B` 203 | `#B42318` 124 |
| `muted` | `#8D99A6` 247 | `#5B6670` 241 | `#A39E93` 247 | `#6B6459` 241 |
| `id` | `#8CCBFF` 117 | `#0B5FA5` 25 | `#9CCBFF` 153 | `#0B5FA5` 25 |
| `link` | `#8CCBFF` 117 | `#0B5FA5` 25 | `#9CCBFF` 153 | `#0B5FA5` 25 |
| `border` | `#3E5563` 239 | `#A7B6C0` 249 | `#5A4A3A` 239 | `#C9B79C` 181 |
| `toolbar_bg` | `#0F2E33` 235 | `#DDF2EF` 255 | `#2B2118` 235 | `#F6EBD9` 230 |
| `toolbar_fg` | `#C9E8E4` 253 | `#0B3B38` 235 | `#F2E6D3` 230 | `#3A2A12` 235 |
| `toolbar_key` | `#7FF0E0` 122 | `#0F766E` 23 | `#F9C74F` 221 | `#8A5A00` 94 |
| `menu_bg` | `#132A30` 235 | `#EEF6F5` 255 | `#2A221B` 235 | `#FBF4E8` 255 |
| `menu_fg` | `#D8E6E8` 254 | `#1F2A2E` 235 | `#F2E6D3` 230 | `#2B2118` 235 |
| `menu_sel_bg` | `#1F5A63` 23 | `#C6EAE5` 152 | `#5C4321` 94 | `#EBD7B0` 223 |
| `menu_sel_fg` | `#FFFFFF` 231 | `#0B3B38` 235 | `#FFFFFF` 231 | `#3A2A12` 235 |
| `menu_meta` | `#8D99A6` 247 | `#5B6670` 241 | `#A39E93` 247 | `#6B6459` 241 |

`ansi` keeps v1 2.1 exactly (`accent` bold cyan, `ok` green, `warn` yellow, `error` bold red, `muted`
dim, `id` cyan, `cmd` bold, `link` underline cyan); its new roles are `brand1..4` and `accent2` =
`accent`, `border` = `dim`, toolbar and menu = the terminal's own colours with the selected row in
`reverse`. `mono` is `ansi` with every hue removed (what `NO_COLOR` already does in v1).

**Contrast rule** (WCAG 2.1 ratios against Windows Terminal's default dark background `#0C0C0C` and
white `#FFFFFF`; `test_skin_contrast` recomputes them from `theme.py`):

- text roles (`accent`, `ok`, `warn`, `error`, `muted`, `id`, `link`): at least 4.5:1, in hex and
  in the 256 value (lowest today: ember light `warn` at 4.7:1);
- text on a surface (toolbar and menu text on their fill, the selected row): at least 4.5:1
  (lowest: harbor light `toolbar_key` at 4.7:1);
- art (`brand1..4`, `accent2`): at least 3:1 (lowest: ember light `brand1` at 3.3:1);
- `border` is decoration: no minimum, and no meaning depends on it (P12).

**Choosing the colour system and the polarity** (once per run, in `detect_profile`, after the v1
rules of 6.1 decide `color`):

| Property | Rule (first match wins) |
|---|---|
| colour system | `truecolor` if `COLORTERM` is `truecolor` or `24bit`, or `WT_SESSION` is set (Windows Terminal), or `TERM_PROGRAM` is `vscode`, `iTerm.app` or `WezTerm`; `256` if `TERM` ends in `256color`; else `standard` (16 colours) |
| polarity | `JOHN_THEME` or `cli.json` `dark`/`light`; else `COLORFGBG` (last field 7 or 15 means light, 0 to 6 or 8 means dark); else `dark` under Windows Terminal (its default schemes are dark); else unknown |
| skin used | The chosen skin when the colour system is `256` or `truecolor` and the polarity is known; otherwise `ansi`. `mono` when `NO_COLOR` is set |

No escape sequence is sent to ask the terminal for its background (Hermes queries OSC 11; that
reply can leak into the input on a slow terminal and needs `termios`, which Windows lacks). When
the polarity was assumed, `john doctor` says so and names `john theme light` (4.3).

**One table, two renderers.** `theme.py` holds one role table per skin and polarity. From it
come the Rich `Theme` (screens) and the prompt_toolkit `Style` (prompt, toolbar, menus), as the
Hermes skin engine derives its prompt_toolkit classes from one palette (section 7). A screen names
a role, never a colour (v1 P7 stays, and its literal-grep test now also forbids `#` hex literals
outside `theme.py`).

### 1.3 Glyphs

v1 2.2 stays; these are added. Every glyph is one cell in Cascadia Mono and Consolas.

| Name | Unicode | ASCII | Role | Meaning |
|---|---|---|---|---|
| brand | `◆` | `*` | `brand2` | In the title strip and the toolbar, before "John AI" |
| rule | `─` | `-` | `border` | Under the title strip; the input rule above the prompt |
| step rule | `━` | `=` | `accent` | Around a step header in `onboard` |
| progress | `━` and `╌` | `#` and `.` | `ok` and `muted` | The setup progress bar |
| reply gutter | `│` | `\|` | `muted` | Left of every line of the model's text |
| record bar | `▌` | `#` | the marker's role | Left of every code-written result line |
| activity | `┊` | `:` | `muted` | Left of an activity line while John AI answers |
| pointer | `❯` | `>` | `accent` | The focused row of a menu or choice bar |
| radio | `●` and `○` | `*` and `o` | `accent` and `muted` | One-of choice; also "on" and "off" in `/skills` |
| checkbox | `[x]` and `[ ]` | the same | `accent` and `muted` | Many-of choice (3 cells in both sets) |
| more | `↓ 19 more` | `v 19 more` | `muted` | A menu with rows below the visible ones |
| toolbar separator | `│` | `\|` | `toolbar_fg` | Between toolbar segments |
| running | `●` and `○` | `*` and `o` | `ok` and `warn` | John AI running or not, in the toolbar |

**Result-line markers** (the D11.8 table, now with three tiers). The tier is chosen by the profile:
emoji where the terminal draws them, one-cell glyphs where it draws Unicode only, ASCII otherwise.

| Meaning | Emoji tier | Unicode tier | ASCII tier | Role of the record bar |
|---|---|---|---|---|
| done | ✅ | `✓` | `+` | `ok` |
| not done | ❌ | `✗` | `x` | `error` |
| unknown, check yourself | ⚠️ | `!` | `!` | `warn` |
| waiting for you | 👉 | `○` | `o` | `accent` |
| in progress | ⏳ | `…` | `...` | `muted` |
| reminder | ⏰ | `!` | `!` | `accent` |
| new task | 🆕 | `○` | `*` | `accent` |

The emoji tier needs a live Unicode profile on a terminal known to draw colour emoji at two cells:
Windows Terminal (`WT_SESSION`), VS Code, iTerm2, WezTerm, or a Linux terminal with a UTF-8 locale.
The classic console, a pipe and the screen-reader profile never get emoji. Emoji never sit in a
column that other rows align to, so their width cannot break a layout.

---

## 2. The interactive session (`john` with no arguments)

### 2.1 Layout

From top to bottom: the banner (once), the transcript (everything printed so far, kept in the
terminal's scrollback as ordinary lines), the input rule, the prompt line, and the toolbar under
it. The completion menu and the pickers open between the prompt and the toolbar. Nothing redraws
the whole screen: the session is a normal scrolling terminal, so copy, scroll and search work as
the owner expects.

```text
banner (1.1)                         printed once
status rows and hint (v1 4a)         printed once
transcript                           replies, screens, result lines
──────────────────────────────────   input rule        (border)
john › ▏                             prompt            (accent)
  completion menu / picker           only while open   (menu_*)
 toolbar                             always under the prompt (toolbar_*)
```

### 2.2 Session start

The v1 banner rows (run state, tasks, approvals) stay; the art comes first and the hint line
names the keys.

Colour (80 columns; tags name the style role):

```text
[brand1]     ██╗ ██████╗ ██╗  ██╗███╗   ██╗[/]   [accent2] █████╗ ██╗[/]
[brand1]     ██║██╔═══██╗██║  ██║████╗  ██║[/]   [accent2]██╔══██╗██║[/]   [bold]John AI[/] [muted]0.1.0[/]
[brand2]     ██║██║   ██║███████║██╔██╗ ██║[/]   [accent2]███████║██║[/]   [muted]your local assistant[/]
[brand3]██   ██║██║   ██║██╔══██║██║╚██╗██║[/]   [accent2]██╔══██║██║[/]
[brand4]╚█████╔╝╚██████╔╝██║  ██║██║ ╚████║[/]   [accent2]██║  ██║██║[/]   personal mode [muted]·[/] owner_demo
[brand4] ╚════╝  ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝[/]   [accent2]╚═╝  ╚═╝╚═╝[/]   [muted]Wed 28 Oct · 14:32[/]

  [ok]✓[/] John AI is running    [muted]last tick 12 s ago[/]
  [ok]✓[/] 2 open tasks          [muted]1 proposed task to review[/]
  [warn]![/] 1 approval waiting    [muted]→[/] [cmd]/inbox[/]

[muted]Ask anything, or type[/] [cmd]/[/] [muted]for commands.[/] [cmd]Tab[/] [muted]completes,[/] [cmd]↑[/] [muted]recalls,[/] [cmd]Esc[/] [muted]closes.[/]
[border]────────────────────────────────────────────────────────────────────────────────[/]
[accent]john ›[/] [muted]Ask John AI, or type / for commands[/]
[bar] [key]owner_demo[/] │ [ok]●[/] running │ model [ok]✓[/] │ [muted]○[/] WhatsApp not connected │ quiet from 22:00 [/]
```

- The muted text after the prompt is a placeholder: it disappears at the first key and is never
  part of the line.
- The hint names the keys only when prompt_toolkit runs; the fallback hint is v1's.
- The input rule is drawn once above each prompt, not between transcript blocks.

### 2.3 The prompt line

`john › ` in `accent` (`john > ` in ASCII), as v1. One line; Enter sends. A pasted text with line
breaks becomes one line (breaks become spaces) and bracketed-paste markers are removed, as
`strip_paste_markers` does today. The prompt never shows the owner's name or anything from a
source. While a menu is open the prompt line stays visible with what was typed.

### 2.4 Slash-command completion

Typing `/` opens the completion menu under the prompt. It lists the commands of `voice.COMMANDS`
in `/help` order, filtered by prefix as the owner types, with the short summary
(`CommandSpec.short`, else `summary`) as a second column in `menu_meta`. At most 8 rows show; a
longer list scrolls and shows `↓ N more`.

Colour (80 columns; tags name the style role):

```text
[accent]john ›[/] [typed]/s[/][muted]tatus[/]
       [menu] /status    Run state, model, sources    [/]
       [menu] /snooze    Move a task's reminder       [/]
       [menu] /sources   What John AI reads           [/]
       [menu] /skills    The skills John AI has       [/]
       [menu] /sites     Web sites John AI may read   [/]
[bar] [key]owner_demo[/] │ [ok]●[/] running │ model [ok]✓[/] │ [muted]○[/] WhatsApp not connected │ quiet from 22:00 [/]
```

After Tab (or ↓) the first row is selected; → or End accepts the ghost text:

```text
[accent]john ›[/] [typed]/status[/]
       [sel]❯/status    Run state, model, sources    [/]
       [menu] /snooze    Move a task's reminder       [/]
       [menu] /sources   What John AI reads           [/]
       [menu] /skills    The skills John AI has       [/]
       [menu] /sites     Web sites John AI may read   [/]
```

After a command that takes an argument, the menu lists the candidates the v1 completer already
computes (`Session._candidates`: short IDs of tasks and approvals, source names), with code-written
meta: state, due date and, unless `PA_TELEGRAM_MINIMAL_REPLIES` is on, the clipped title (the owner's
own terminal, v1 decision 6).

```text
[accent]john ›[/] [typed]/why ▏[/]
            [menu] obl_3f2a9c  needs you  Thu 24 Dec  Book flights for Chr… [/]
            [menu] obl_81c0de  open       Fri 6 Nov   Renew library card    [/]
            [menu] obl_a41b77  proposed   Sat 7 Nov   Return the borrowed … [/]
```

Rules:

- **Ghost text** (`[muted]` after the cursor) is the first row of the menu, so Tab, → and the
  menu always agree. It is shown only for commands and IDs, never from free-text history.
- **Enter on a highlighted completion inserts it and does not send.** A second Enter sends. A
  mutating command is never run by accepting a completion.
- The menu is computed from one database read cached for 2 s (v1 5.5); it never calls the
  network or Ollama, and it runs in a background thread so typing never waits.
- An ambiguous or unknown command still gets v1's `Did you mean` line after Enter.

### 2.5 History

prompt_toolkit's history with a filter: only lines that `history_allowed()` accepts today are
stored (known slash commands without a code; never `/approve`, `/correct`, `/reissue`, free text or
a line with a pairing or confirmation code). File `<data dir>\cli_history`, at most 200 lines,
written with owner-only permissions. ↑ and ↓ walk it, Ctrl-R searches it. This now works on Windows
too, which closes the v1 5.5 gap. A history file that cannot be read is ignored silently, as now.

### 2.6 The toolbar

One line under the prompt, on `toolbar_bg`, visible while the prompt waits. It answers "who, is it
running, can it think, what can it see, will it disturb me". Every value is read from the database
and the run-status file, cached for 5 s and refreshed in the background; it never calls the
network, Ollama or Telegram.

| Segment | Values (code-written, glossary words) | Source |
|---|---|---|
| owner | `owner_demo`, in `toolbar_key` | the trusted local configuration (`PA_RUN_OWNER`), never typed input |
| running | `● running` (`ok`) or `○ not running` (`warn`) | run-status file, as the banner |
| model | `model ✓` ready or loads when needed, `model !` wrong context, `model ✗` not reachable, `model –` unknown | the last state `john run` recorded; never a live probe |
| sources | `3 sources ✓` when every account in personal mode is connected and healthy; otherwise the first problem by name: `○ WhatsApp not connected`, `! Gmail limited`, `✗ Calendar sign-in`, with `+1` when there are more | the status row catalogue of v1 4d and D11.7 4.3 (P9) |
| quiet hours | `quiet from 22:00` outside the window; `quiet until 08:00` inside it, in `accent`; left out when quiet hours are off | `PA_QUIET_START`, `PA_QUIET_END` |

Width tiers (the bar spans the terminal; its content is fitted to the width):

```text
[bar] [key]owner_demo[/] │ [ok]●[/] running │ model [ok]✓[/] │ [muted]○[/] WhatsApp not connected │ quiet from 22:00 [/]
```

Compact, 52 to 75 columns (60 shown):

```text
[bar] [ok]●[/] running │ model [ok]✓[/] │ [muted]○[/] WhatsApp │ quiet until 08:00 [/]
```

Minimal, under 52 columns (44 shown):

```text
[bar] [ok]●[/] running · [muted]○[/] 1 not connected · /help [/]
```

Rules: when segments do not fit, the owner is dropped first, then quiet hours, then model; running
and sources always stay. The markers keep their role colours on the bar. Plain and `mono`: the bar
is drawn in reverse video with the same text. The screen-reader profile has no toolbar (`/status`
says the same).

### 2.7 A turn: thinking, reply, result lines, confirmation

**Thinking.** Free text goes to the ask path as today. After 300 ms a spinner line appears
(`accent`); after 10 s the elapsed time is added in `muted`, and at 15 s, once per session, the
code-written hint `the first answer can take about 20 s` (the model loads, `docs/probes/results.md`).
Esc or Ctrl-C stops waiting: `– Stopped. John AI did not finish this answer.` A stop never hides a
result line: an effect that happened before the stop is printed from the store.

**Activity lines** (seam 8.3 b). While the chat agent works, code prints one muted line per tool
call above the spinner: the tool family (catalogued name), what kind of thing and how many, never
a title, a body or an argument. They stay in the transcript, so the owner can see what John AI
looked at. Without the seam the spinner alone is shown.

**The reply.** A code-written label `John AI` (`accent`, bold), then the model's text in the reply
gutter: every line starts with a muted `│`, the text itself is unstyled, wrapped at `W - 4`, with
control characters, box-drawing (U+2500 to U+257F) and block characters (U+2580 to U+259F) removed.
Then one blank line and the **result lines**, each behind a record bar in its marker's role. The
model cannot draw a record bar (P13): the bar is drawn only for `RecordLine` objects (seam 8.3 a).

Colour (80 columns; tags name the style role):

```text
[accent]john ›[/] [typed]can dinner with Mark move to Saturday?[/]
  [muted]┊ Calendar   looked at Sat 31 Oct: 2 events[/]
  [muted]┊ Calendar   looked at Fri 30 Oct: 3 events[/]
  [accent]⠼[/] Thinking[muted]…[/]

[accent][bold]John AI[/]
  [muted]│[/] Saturday evening is free from 18:00. Dinner with Mark is on Friday at
  [muted]│[/] 19:00 and has guests, so I need your OK before I move it.

  [border]╭─[/] [bold]Confirm this change?[/] [border]───────────────────────────────────────╮[/]
  [border]│[/] Move: Dinner with Mark                                       [border]│[/]
  [border]│[/] 2026-10-30 19:00–21:00 → 2026-10-31 19:00–21:00              [border]│[/]
  [border]│[/] [muted]It has guests. One-use, valid for 10 minutes.[/]                [border]│[/]
  [border]╰──────────────────────────────────────────────────────────────╯[/]
  [sel]❯ No [/]   [menu] Yes [/]                                      [muted]← → choose · Enter · y or n[/]
```

After `Yes`:

```text
  [ok]▌[/] ✅ Moved: [bold]Dinner with Mark[/] · 2026-10-31 19:00–21:00
```

Plain, Unicode tier (80 columns; `NO_COLOR` on a console without emoji):

```text
john › can dinner with Mark move to Saturday?
  ┊ Calendar   looked at Sat 31 Oct: 2 events
  ┊ Calendar   looked at Fri 30 Oct: 3 events

John AI
  │ Saturday evening is free from 18:00. Dinner with Mark is on Friday at
  │ 19:00 and has guests, so I need your OK before I move it.

  ╭─ Confirm this change? ───────────────────────────────────────╮
  │ Move: Dinner with Mark                                       │
  │ 2026-10-30 19:00–21:00 → 2026-10-31 19:00–21:00              │
  │ It has guests. One-use, valid for 10 minutes.                │
  ╰──────────────────────────────────────────────────────────────╯
  ❯ No     Yes                                       ← → choose · Enter · y or n
  ▌ ✓ Moved: Dinner with Mark · 2026-10-31 19:00–21:00
```

Rules:

- The card's title and the button words come from the catalogue (`owner_text.label`, AD-30 11.7):
  English or Portuguese by the transport language, as Telegram's buttons. The body is the stored
  action's preview (`CliConfirmations._waiting_preview`), cleaned; the card adds nothing the
  preview does not say. The yes letter is the language's (`yes_answers()`), so a Portuguese owner
  types `s`.
- **No is focused.** Enter on the default declines; only the yes letter or moving to `Yes` and
  pressing Enter confirms. An empty line, Esc and Ctrl-C decline (as `CliConfirmations` today).
- Without prompt_toolkit the card is printed and the v1 prompt follows, word for word:
  `Confirm? [y/N] `. Without a terminal nothing is asked (`Not done: needs confirmation` and the
  `john` command), as today.
- A reply in minimal mode (`PA_TELEGRAM_MINIMAL_REPLIES`) shows the same structure with the titles
  hidden, as the result lines already do.

**Command replies** (code-written, v1 3.4) keep their v1 copy and gain only colour: the marker in
its role, IDs in `id`, commands in `cmd`. They have no label and no gutter, because they are not
model text.

```text
[accent]john ›[/] [typed]/accept obl_a41b77[/]
[ok]✓[/] Accepted [id]obl_a41b77[/]. It is now one of your tasks.
```

### 2.8 Keys in the session

| Key | At the prompt | In a menu | While John AI answers |
|---|---|---|---|
| Enter | Send the line | Choose the focused row | (nothing) |
| Tab, Shift-Tab | Open the completion menu, next or previous row | Next or previous row | (nothing) |
| ↑ ↓ | Earlier or later history line | Move the focus | (nothing) |
| ← → | Move the cursor; → at the end accepts the ghost text | In a choice bar: move the focus | (nothing) |
| 1 to 9 | Typed as text | Choose that row | (nothing) |
| letters | Typed as text | Filter the rows (pickers with more than 9 rows) | (nothing) |
| Esc | Close the completion menu | Close the menu; nothing is done | Stop waiting |
| Ctrl-R | Search history | (nothing) | (nothing) |
| Ctrl-C | Clear the line; a second Ctrl-C at an empty prompt leaves (v1 5.8) | Close the menu | Stop waiting |
| Ctrl-D (Ctrl-Z Enter on Windows) | Leave at an empty prompt | (nothing) | (nothing) |

---

## 3. Menus and pickers

### 3.1 One picker, four shapes

One widget in a new `src/pa/cli/picker.py`, drawn with prompt_toolkit inline under the prompt
(never full screen, so the transcript stays). Four shapes:

| Shape | Looks like | Used for |
|---|---|---|
| list | rows with a pointer, numbers 1 to 9 | `/tasks`, `/sources`, `/skills`, a command without its argument |
| choice bar | words side by side on one line | actions on a row; the `/tools` hub; `Start?` in onboarding |
| confirm | a card, then a choice bar with **No** focused | calendar, guests, skills, sources, forget |
| checklist | rows with `[x]` / `[ ]` | WhatsApp chats to leave out |

Common rules:

- **Header** in `accent` (bold) with the key hints right-aligned in `muted`: `↑↓ move · Enter
  choose · Esc close`. The focused row has the pointer `❯` and, in a skin, `menu_sel_bg`. In `ansi`
  and `mono` it is reverse video. The pointer is always drawn, so focus never depends on colour.
- **Numbers.** Rows 1 to 9 carry their number in `muted`. Pressing it chooses that row at once.
- **Parity (P14).** A choice becomes the command line it stands for, which is echoed in `muted`
  (`→ /done obl_81c0de`) and run by `Session._dispatch`. Menus never call a service directly.
- **Collapse.** When a list closes, it is replaced in the transcript by the static screen the typed
  command prints (the v1 table). The scrollback reads the same whether the owner used the menu or
  not.
- **Fallback.** Without prompt_toolkit, a terminal or with the screen-reader profile, every list is
  the v1 numbered pick (`Which one? [1, Enter to cancel]: `) and every choice bar a numbered pick of
  its words; confirm is `[y/N]`. Shell verbs (`john tasks`) never open a menu.
- Menus open only in the session and in `john onboard`, and only on a live terminal.
  `JOHN_MENUS=off` turns them off for owners who prefer typing.

### 3.2 `/tasks`

On a live terminal `/tasks` opens as a list; when it closes, the v1 table is left in the
transcript. Choosing a task opens its action bar.

Colour (80 columns; tags name the style role):

```text
[accent]john ›[/] [typed]/tasks[/]
[accent][bold]Your tasks[/] (2) · proposed (1)                 [muted]↑↓ move · Enter choose · Esc close[/]
  [sel]❯ 1  obl_3f2a9c  needs you  Thu 24 Dec        Book flights for Christmas [/]
  [menu]  2  obl_81c0de  open       Fri 6 Nov 09:00   Renew library card         [/]
  [menu]  3  obl_a41b77  proposed   Sat 7 Nov         Return the borrowed drill  [/]
```

After Enter on row 1:

```text
[id]obl_3f2a9c[/]  [warn]needs you[/]  Book flights for Christmas
  [sel]❯ Why [/]  [menu] Done [/]  [menu] Snooze [/]  [menu] Back [/]                      [muted]← → choose · Enter · Esc[/]
```

After Enter on `Why`, the transcript keeps the table and the echoed command, then the v1 `/why`
screen:

```text
[accent][bold]Your tasks[/] (2)
  [muted]ID[/]          [muted]State[/]      [muted]Due[/]              [muted]Task[/]
  [id]obl_3f2a9c[/]  [warn]needs you[/]  Thu 24 Dec       Book flights for Christmas
  [id]obl_81c0de[/]  open       Fri 6 Nov 09:00  Renew library card
[accent][bold]Proposed by John AI[/] (1)
  [id]obl_a41b77[/]  Sat 7 Nov        Return the borrowed drill
[muted]→ /why obl_3f2a9c[/]
[accent]Task[/] [id]obl_3f2a9c[/]  [warn]needs you[/]
  [muted]Title      [/] Book flights for Christmas
  [muted]Due        [/] Thu 24 Dec
  [muted]Next step  [/] Choose one of the 3 flight options
```

The action bar of a proposed task is `Accept · Dismiss · Why · Back`; of an approval
(`/inbox`) `Look at it · Deny · Back` (`Look at it` runs `/approve <id>`, which shows the v1
approval card and asks with No focused).

### 3.3 `/tools`

The D11.7 overview prints unchanged, then a choice bar opens the pages.

```text
[muted]Open a page:[/]  [sel]❯ Sources [/]  [menu] Skills [/]  [menu] MCP servers [/]  [menu] Web sites [/]               [muted]Esc[/]
```

### 3.4 `/sources`

```text
[accent]john ›[/] [typed]/sources[/]
[accent][bold]Sources[/] · what John AI can read               [muted]↑↓ move · Enter choose · Esc close[/]
  [sel]❯ 1  [ok]✓[/] Gmail              connected, read 6 min ago                 [/]
  [menu]  2  [ok]✓[/] Google Calendar    connected, read 6 min ago                 [/]
  [menu]  3  [muted]○[/] WhatsApp           not connected                             [/]
  [menu]  4  [ok]✓[/] Web sites          1 site: docs.example.org                  [/]
  [menu]  5  [muted]–[/] Web search         off                                       [/]
```

After Enter on Gmail, the action bar: `Details · Test · Pause · Disconnect · Back`. `Test` runs
`/sources test gmail` (counts only, stores nothing); `Pause` runs `/pause gmail`; `Disconnect`
shows the D11.7 preview in a confirm card (3.6). On a source that is not connected the bar is
`Connect · Back`, and `Connect` runs the onboarding step in the session (D11.7 4.1).

### 3.5 `/skills`

```text
[accent]john ›[/] [typed]/skills[/]
[accent][bold]Skills[/] · 8 on                                 [muted]↑↓ move · Enter choose · Esc close[/]
  [sel]❯ 1  [accent]●[/] [id]agenda-lookup[/]          reads    built in              [/]
  [menu]  2  [accent]●[/] [id]task-list[/]              reads    built in              [/]
  [menu]  3  [muted]○[/] [id]web-search[/]             reads    built in, needs a key [/]
  [menu]  4  [accent]●[/] [id]calendar-create-event[/]  changes  built in              [/]
  [menu]  5  [accent]●[/] [id]reply-style[/]            text     by John AI, 310 tokens [/]
  [muted]↓ 4 more[/]
```

Actions: `Details · Turn off` (or `Turn on`) `· Back`; a skill John AI wrote adds `Delete`. Turning a
skill off or on asks nothing (D11.7 4.4); `Delete` asks (3.6). `web-search` shows
`Turn on with john web-search enable` instead of `Turn on`, because the key is what permits it.

### 3.6 Confirmations

Every yes that changes something outside the session's view uses the confirm shape: a card that
names the real thing (v1 5.2), then `No` focused. The card text is code-written and fixed, or the
stored preview. The yes letter is the transport language's.

| Confirmation | Card title | Body | Typed fallback (exact, v1 and D11.7) |
|---|---|---|---|
| Calendar change after a turn that read third-party text | `Confirm this change?` | the stored preview | `Confirm? [y/N]` |
| Delete of an event with guests | `Confirm this change?` | the stored preview, which names the guests count | `Confirm? [y/N]` |
| Delete a skill John AI wrote | `Delete reply-style?` | `Its history stays.` | `Delete reply-style? Its history stays. [y/N]` |
| Disconnect a source | `Disconnect Google Calendar?` | the D11.7 4.3 preview | `Disconnect Google Calendar? [y/N]` |
| Forget the chat | `Erase it?` | the `/forget chat` reply | `Erase it? [y/N]` |
| Add or remove a web site | `Add this site?` / `Remove it and erase its pages?` | the `/sites` proposal | the same question with `[y/N]` |

Colour (80 columns; tags name the style role):

```text
  [border]╭─[/] [bold]Disconnect Google Calendar?[/] [border]────────────────────────────────╮[/]
  [border]│[/] John AI stops reading Google Calendar and stops using what   [border]│[/]
  [border]│[/] it read. What it already read stays on this computer,        [border]│[/]
  [border]│[/] unused. These skills stop working: [id]agenda-lookup[/],            [border]│[/]
  [border]│[/] [id]calendar-create-event[/], [id]calendar-move-event[/].                  [border]│[/]
  [border]╰──────────────────────────────────────────────────────────────╯[/]
  [sel]❯ No [/]   [menu] Yes, disconnect [/]                          [muted]← → choose · Enter · y or n[/]
```

### 3.7 Onboarding

The D11.7 flow, step order and every pinned question text stay exactly; a menu is only another way
to answer. The question text is the menu's header, so the pinned-question test still finds it.

| Step | Pinned question (unchanged) | Menu |
|---|---|---|
| Welcome | `Start? [Y/n]` | choice bar `❯ Start  Not now`, Start focused (it is the reason the command ran, v1 5.2) |
| Settings (advanced) | `Use your real accounts (personal) or a safe demo (fixture)?` | list with two rows: `● personal  your real accounts` and `○ fixture  a safe demo with synthetic data` |
| Model | `Test it now? The first answer takes about 20 s. [Y/n]` | choice bar, Yes focused |
| Telegram test | `Did the message from @john_example_bot arrive? [Y/n]` | choice bar, Yes focused |
| Sources: Google | `Connect Gmail and Google Calendar now? [Y/n]` | choice bar, Yes focused |
| Sources: WhatsApp | `Connect WhatsApp now? [y/N]` | confirm shape, No focused (D11.7 decision D9) |
| WhatsApp exclusions | `Chats to leave out, for example 1 3 [Enter for none]:` | checklist |
| Start with Windows | `Start John AI when you sign in to Windows? [Y/n]` | choice bar, Yes focused |

The WhatsApp checklist (80 columns; tags name the style role):

```text
    [accent][bold]Is there a chat John AI should never read?[/] [muted]Busiest first.[/]
    [muted]Space marks a chat · Enter confirms · Esc leaves every chat in[/]
    [sel]❯ [ ] 1  chat   wa_a41b77  612 messages  active today        [/]
    [menu]  [accent][x][/] 2  group  wa_3f2a9c  410 messages  active yesterday    [/]
    [menu]  [ ] 3  chat   wa_81c0de   95 messages  active Mon 26 Oct   [/]
    [menu]  [ ] 4  group  wa_9a1c33   40 messages  active Fri 2 Oct    [/]
    [muted]↓ 19 more · type r to move a chat you just used to the top[/]
```

---

## 4. Screens

### 4.0 The title strip

Every screen that v1 opens with a title line now opens with a **title strip**: the brand glyph and
the screen name on the left, the v1 facts right-aligned, and a rule under it. In a pipe, `--json`
and the screen-reader profile it stays the v1 title line, so scripts and existing plain snapshots
of piped output do not change.

```text
[brand2]◆[/] [accent][bold]John AI[/] [bold]status[/]                                      [muted]personal mode · owner_demo[/]
[border]────────────────────────────────────────────────────────────────────────────────[/]
```

At 60 columns the facts move under the name when both do not fit. Demo mode shows
`[warn]demo mode[/]` in the facts. Section headings keep v1's `accent`, now bold.

### 4.1 `john status`

The v1 4d blocks and row catalogue, with the D11.7 4.9 rows for accounts that are not connected.
Healthy, with WhatsApp not connected.

Colour (80 columns; tags name the style role):

```text
[brand2]◆[/] [accent][bold]John AI[/] [bold]status[/]                                      [muted]personal mode · owner_demo[/]
[border]────────────────────────────────────────────────────────────────────────────────[/]
[ok]✓[/] [bold]Healthy.[/] 1 thing is waiting for you.

[accent][bold]Runtime[/]
  [ok]✓[/] John AI            [ok]running[/], last tick 12 s ago
[accent][bold]Model[/]
  [ok]✓[/] pa-qwen3.5-4b:8k   [ok]loaded[/], context 8192
  [ok]✓[/] Search             exact words and meaning
[accent][bold]Sources[/]
  [ok]✓[/] Gmail              last read 6 min ago
  [ok]✓[/] Google Calendar    last read 6 min ago
  [muted]○[/] WhatsApp           not connected: John AI cannot see your chats
      [muted]→[/] [cmd]john onboard whatsapp[/]
[accent][bold]Telegram[/]
  [ok]✓[/] [id]@john_example_bot[/]  paired with [id]•••••4821[/], last poll 3 s ago
[accent][bold]Tasks[/]
  [ok]✓[/] Open               2
  [warn]![/] Proposed           1 waiting for your decision
      [muted]→[/] [cmd]john tasks[/]
  [ok]✓[/] Approvals          none waiting
```

With problems the verdict is `[warn]![/] [bold]3 things need attention.[/] Start with: [cmd]john run[/]`
and the rows are v1's; only the strip, the bold headings and the coloured state words change.
`--json` is unchanged.

### 4.2 `john onboard`

**Welcome** (a fresh full run at a terminal). The wide banner with `setup` in the info column,
then the D11.7 3.2 text with v2 roles, then the `Start?` choice bar.

Colour (80 columns; tags name the style role):

```text
[brand1]     ██╗ ██████╗ ██╗  ██╗███╗   ██╗[/]   [accent2] █████╗ ██╗[/]
[brand1]     ██║██╔═══██╗██║  ██║████╗  ██║[/]   [accent2]██╔══██╗██║[/]   [bold]John AI setup[/]
[brand2]     ██║██║   ██║███████║██╔██╗ ██║[/]   [accent2]███████║██║[/]   [muted]8 steps, about 5 minutes[/]
[brand3]██   ██║██║   ██║██╔══██║██║╚██╗██║[/]   [accent2]██╔══██║██║[/]
[brand4]╚█████╔╝╚██████╔╝██║  ██║██║ ╚████║[/]   [accent2]██║  ██║██║[/]   [muted]plus about 10 for Google[/]
[brand4] ╚════╝  ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝[/]   [accent2]╚═╝  ╚═╝╚═╝[/]

John AI is an assistant that runs on this computer. It reads the sources
you connect, notices what you need to do and prepares the next step. It
changes your calendar when you ask, and asks you first before it contacts
anyone or acts on something it only read.

[accent][bold]What stays on this computer[/]
  [muted]Your data [/]   what John AI learned from your messages, mail, events, tasks
  [muted]The model [/]   runs here through Ollama, never in an online AI service
  [muted]Sign-ins  [/]   bot token and Google sign-in, in Windows Credential Manager
[accent][bold]What leaves it, only once you set it up[/]
  [muted]Telegram  [/]   the messages between you and your own bot
  [muted]Google    [/]   requests to read Gmail, and to read and change Calendar
  [muted]Web sites [/]   page reads for the sites you add
  [muted]Web search[/]   your search words, without personal details, to Tavily

[accent][bold]The plan[/]
  [accent2][bold]1[/]  [bold]Settings[/]            your name for John AI
  [accent2][bold]2[/]  [bold]This computer[/]       storage, secrets and time zone checks
  [accent2][bold]3[/]  [bold]Model[/]               the local model that reads for John AI
  [accent2][bold]4[/]  [bold]Your data[/]           the database on this computer
  [accent2][bold]5[/]  [bold]Telegram[/]            the chat you use to talk to John AI
  [accent2][bold]6[/]  [bold]Sources[/]             Gmail, Google Calendar, WhatsApp: you choose
  [accent2][bold]7[/]  [bold]Skills[/]              the notes that tell John AI which tool to use
  [accent2][bold]8[/]  [bold]Start with Windows[/]  keep John AI running after a restart

[muted]Stop any time with[/] [cmd]Ctrl-C[/][muted].[/] [cmd]john onboard[/] [muted]continues where you stopped.[/]

[bold]Start?[/] [muted][Y/n][/]  [sel]❯ Start [/]  [menu] Not now [/]
```

The D11.7 time line ("The plan: 8 steps, about 5 minutes, plus about 10 for Google") moves into
the banner's info column on a wide terminal; at 60 columns and in a pipe it stays as the D11.7
heading text.

**Plan rail on a resumed run**, with a progress bar (`ok` for done, `muted` for the rest; ASCII
`#` and `.`). The bar is decoration (P12): the sentence above it says the same.

```text
[brand2]◆[/] [accent][bold]John AI[/] [bold]setup[/]                                       [muted]personal mode · owner_demo[/]
[border]────────────────────────────────────────────────────────────────────────────────[/]
Picking up where you left off: 5 of 8 steps are done.
[ok]━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━[/][muted]╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌[/]  [bold]5/8[/]

  [ok]✓[/] [accent2]1[/]  Settings            personal mode, owner_demo
  [ok]✓[/] [accent2]2[/]  This computer       checked now
  [ok]✓[/] [accent2]3[/]  Model               pa-qwen3.5-4b:8k is installed
  [ok]✓[/] [accent2]4[/]  Your data           pa.db for owner_demo
  [ok]✓[/] [accent2]5[/]  Telegram            [id]@john_example_bot[/], paired with [id]•••••4821[/]
  [muted]○[/] [accent2][bold]6[/]  [bold]Sources[/]             [bold]next[/]
  [muted]○[/] [accent2]7[/]  Skills
  [muted]○[/] [accent2]8[/]  Start with Windows
```

**A step.** The header is the D11.7 text (`Step 6 of 8: Sources`) between step rules in `accent`;
in a pipe it is the bare D11.7 header. The intro rows and the step body are D11.7 3.4 and 3.5.

```text
[accent]━━[/] [accent][bold]Step 6 of 8: Sources[/] [accent]━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━[/]
  [muted]Why         [/]  John AI can only see what you connect. Without Google it
                cannot see your calendar or mail. Without WhatsApp it cannot
                see your chats.
  [muted]What it sees[/]  only the accounts you choose below
  [muted]Never       [/]  sends mail or writes in a chat; changes your calendar only
                when you ask

  [bold]Gmail and Google Calendar[/]
    John AI reads your mail from the last 90 days (not Promotions or
    Social) and your main calendar, and adds, moves or deletes events in
    it when you ask. It needs a client file from your own Google Cloud
    project: about 10 minutes, docs/setup.md section 5.1.
    [bold]Connect Gmail and Google Calendar now?[/] [muted][Y/n][/]  [sel]❯ Yes [/]  [menu] No [/]
```

**Summary** (D11.7 3.6, partly connected). The verdict sentence is bold and its marker coloured;
the block headings are bold `accent`; "Next" is a heading with numbered commands in `cmd`.

```text
[ok]✓[/] [bold]John AI is set up. It sees your mail and calendar, not your chats.[/]

[accent][bold]What John AI can see[/]
  [ok]✓[/] Gmail              mail from the last 90 days; 41 in the last 7 days
  [ok]✓[/] Google Calendar    your main calendar; 3 events in the next 7 days
  [muted]○[/] WhatsApp           not connected: John AI cannot see your chats
      [muted]→[/] [cmd]john onboard whatsapp[/]
  [muted]–[/] Web sites          none added: [cmd]john sites add <address>[/] adds one
[accent][bold]How you talk to it[/]
  [ok]✓[/] Telegram           [id]@john_example_bot[/], paired with [id]•••••4821[/]
  [ok]✓[/] This terminal      [cmd]john[/] opens a session that works like the chat
[accent][bold]What it may do[/]
  [ok]✓[/] Skills             [id]agenda-lookup[/], [id]task-list[/], [id]flight-search[/]
  [ok]✓[/] Calendar changes   when you ask; its own ideas wait for your Yes
[accent][bold]How it runs[/]
  [ok]✓[/] This computer      storage, secrets and time zones are fine
  [ok]✓[/] Model              pa-qwen3.5-4b:8k answered in 18 s
  [ok]✓[/] Autostart          starts when you sign in; running now

[accent][bold]Next[/]
  [accent2]1[/]  Send [cmd]/status[/] to [id]@john_example_bot[/] in Telegram.
  [accent2]2[/]  Ask it: what do I have this week?
  [accent2]3[/]  See and change everything John AI uses: [cmd]john tools[/]
```

### 4.3 `john doctor`

v1 4e unchanged, plus a group **This terminal** at the end. It is informational: its rows can be
`✓` or `!`, never `✗`, so it never changes the exit code. It tells the owner which skin and tier
they got and how to change it.

Colour (80 columns; tags name the style role):

```text
[brand2]◆[/] [accent][bold]John AI[/] [bold]health check[/]                                             [muted]personal mode[/]
[border]────────────────────────────────────────────────────────────────────────────────[/]
[accent][bold]This computer[/]
  [ok]✓[/] Python           3.12.13
  [ok]✓[/] Time zones       Europe/Brussels, 25 Oct clock change handled
  [ok]✓[/] SQLite           3.53.1 (search, WAL, foreign keys)
[accent][bold]Storage and secrets[/]
  [ok]✓[/] Data folder      C:\Users\demo\AppData\Local\personal-assistant-agent
  [ok]✓[/] Secret store     Windows Credential Manager works
  [error]✗[/] Disk encryption  [error]Not verified[/] for the data folder
      [muted]→[/] Turn on BitLocker or Windows device encryption, or set PA_DATA_DIR
        to a folder on an encrypted drive. Then run [cmd]john doctor[/].
[accent][bold]Local model[/]
  [ok]✓[/] Ollama           0.40.6 at http://127.0.0.1:11434 (this computer only)
  [ok]✓[/] Model            pa-qwen3.5-4b:8k, context 8192, tool calling
[accent][bold]This terminal[/]
  [ok]✓[/] Colours          true colour, harbor skin
  [warn]![/] Background       assumed dark (Windows Terminal)
      [muted]→[/] If your background is light: [cmd]john theme light[/]
  [ok]✓[/] Symbols          Unicode and emoji
  [ok]✓[/] Keyboard         menus, completion and history (prompt_toolkit 3.0.53)

[error]✗[/] [bold]1 problem.[/] Fix it, then run [cmd]john doctor[/] again.
```

Other rows of the group: `Colours  16 colours: the ansi skin follows your terminal's theme`,
`Symbols  ASCII only (classic console): Windows Terminal draws more`, `Keyboard  typed commands
only (no prompt_toolkit)`, `Screen reader  on: no art, no animation, numbered menus`.

### 4.4 `john update`

v1 copy (`lifecycle.run_update`) with the title strip and the spinner. The facts on the strip are
the recorded branch.

Colour (80 columns; tags name the style role):

```text
[brand2]◆[/] [accent][bold]John AI[/] [bold]update[/]                                                    [muted]follows main[/]
[border]────────────────────────────────────────────────────────────────────────────────[/]
[accent]⠴[/] Updating John AI [muted]· 12 s[/]
```

replaced in place by:

```text
[ok]✓[/] John AI is updated [muted](3 new changes, 4f2a9c1 → 8c1f2a7)[/].
  [muted]→[/] [cmd]john doctor[/] checks that everything works.
[warn]![/] John AI is running, and keeps running the old version until you restart it.
```

`john update --check`: `[warn]![/] A newer version of John AI is available (3 new changes).` then
`→ john update`, or `[ok]✓[/] John AI is up to date. [muted](8c1f2a7)[/]`. A refusal uses the error
card (4.6) with the v1 copy of `_update_copy`. The last `!` row has no fix line today (P1); a
restart verb is a decision for the integration owner (section 10).

### 4.5 `john tools` and `/tools`

D11.7 4.2 with the strip and the v2 roles; in the session the choice bar of 3.3 follows.

Colour (80 columns; tags name the style role):

```text
[brand2]◆[/] [accent][bold]John AI[/] [bold]tools[/]                                       [muted]personal mode · owner_demo[/]
[border]────────────────────────────────────────────────────────────────────────────────[/]
[warn]![/] [bold]1 thing needs attention.[/] Start with: [cmd]john mcp review weather[/]

[accent][bold]Sources[/]
  [ok]✓[/] Gmail              last read 6 min ago
  [ok]✓[/] Google Calendar    last read 6 min ago
  [muted]○[/] WhatsApp           not connected: John AI cannot see your chats
      [muted]→[/] [cmd]john onboard whatsapp[/]
[accent][bold]The web[/]
  [ok]✓[/] Web sites          1 site, 14 pages, read 2 h ago
  [muted]–[/] Web search         off
[accent][bold]Control chat[/]
  [ok]✓[/] Telegram           [id]@john_example_bot[/], paired with [id]•••••4821[/]
[accent][bold]Skills[/]
  [ok]✓[/] On                 [id]agenda-lookup[/], [id]task-list[/], [id]flight-search[/], +3 more
  [ok]✓[/] By John AI         2 text skills it wrote
  [muted]–[/] Off                [id]web-search[/] (no Tavily key yet)
[accent][bold]MCP servers[/]
  [ok]✓[/] John AI context    built in: 3 tools that only read
  [warn]![/] [id]weather[/]            1 tool on, 1 changed since you turned it on
      [muted]→[/] [cmd]john mcp review weather[/]

[muted]Details:[/] [cmd]john sources[/], [cmd]john skills[/], [cmd]john mcp[/], [cmd]john sites[/]
```

### 4.6 The error screen

Two kinds. **Inline errors** (a refused command, a typed error category) keep v1 3.3 exactly: three
lines, marker first, no box. **Stopping errors**, after which the command ends (an unexpected
exception, a refused update, John AI not set up, a required onboarding step that failed), get the
**error card**: a panel whose border is `error`, the `✗` marker and the "what happened" sentence as
its title, the "why" and the fix inside. The marker and the words carry the meaning; the border
colour only repeats it (P3). In a pipe and the screen-reader profile the card is the v1 three
lines.

Colour (80 columns; tags name the style role):

```text
[error]╭─[/] [error]✗[/] [bold]Something unexpected went wrong.[/] [error]─────────────────────────╮[/]
[error]│[/] No details are printed, to keep your data private.           [error]│[/]
[error]│[/] [muted]→[/] Run it again with [cmd]--verbose[/] for the error type and place.  [error]│[/]
[error]╰──────────────────────────────────────────────────────────────╯[/]
```

The first-run card (v1 4h) becomes the small banner plus the same two paragraphs and the command,
with `Run` in `cmd`:

```text
[brand1]  ╻ ┏━┓ ╻ ╻ ┏┓╻[/]    [accent2]┏━┓ ╻[/]   [bold]John AI[/] [muted]0.1.0[/]
[brand2]  ┃ ┃ ┃ ┣━┫ ┃┗┫[/]    [accent2]┣━┫ ┃[/]   [warn]not set up yet[/]
[brand4]┗━┛ ┗━┛ ╹ ╹ ╹ ╹[/]    [accent2]╹ ╹ ╹[/]

  John AI needs an owner name, a Telegram bot and a quick check of this
  computer. Setup takes about 3 minutes, and you can stop and continue.

  Run  [cmd]john onboard[/]
```

### 4.7 The help screen

**`/help` in the session.** v1's grouped list (the five `voice.GROUPS`) with the strip, bold
`accent` group headings and a **Keys** block at the end.

Colour (80 columns; tags name the style role):

```text
[brand2]◆[/] [accent][bold]John AI[/] [bold]help[/]                                            [muted]type a command, or ask[/]
[border]────────────────────────────────────────────────────────────────────────────────[/]
[accent][bold]What is happening[/]
  [cmd]/status[/]               How John AI is doing: run state, model, sources
  [cmd]/tasks[/]                Your open tasks and the ones John AI proposes
  [cmd]/why[/] [muted]<task>[/]           Why a task exists: evidence and next step
  [cmd]/inbox[/]                Approvals waiting for you
[accent][bold]Decide[/]
  [cmd]/accept[/] [muted]<task>[/]        Keep a proposed task
  [cmd]/done[/] [muted]<task>[/]          Mark one of your tasks as finished
  [cmd]/snooze[/] [muted]<task> <when>[/] Move the reminder of one of your tasks
  [cmd]/approve[/] [muted]<approval>[/]   Approve an action, after you have seen it
  [muted]...[/]
[accent][bold]Keys[/]
  [cmd]Tab[/]                   complete a command, a task or a source
  [cmd]↑ ↓[/]                   earlier commands (questions are never kept)
  [cmd]Ctrl-R[/]                search earlier commands
  [cmd]Esc[/]                   close a menu, or stop an answer
  [cmd]Ctrl-C[/]                clear the line; twice leaves, as /quit and Ctrl-D do
```

The `...` stands for the rest of v1's list, unchanged. `/help <command>` keeps v1's heading and
paragraphs. **`john --help`** on a live terminal draws the small banner and the same groups as
shell verbs in colour; piped, it prints today's `john_help()` text byte for byte (tests pin it).

---

## 5. Degradation

### 5.1 Profiles

`detect_profile` (v1 6.1) gains four properties: `color_system` and `polarity` (1.2), `emoji` (1.3),
`interactive_ui` (prompt_toolkit can run: stdin and stdout are terminals, not `TERM=dumb`, not the
screen-reader profile, prompt_toolkit imports, `JOHN_MENUS` is not `off`) and `screen_reader`
(`JOHN_SCREEN_READER=1` or `--screen-reader`; there is no reliable way to detect a screen reader,
so it is asked once in `onboard` advanced and saved in `cli.json`).

| | Windows Terminal, true colour | 16-colour terminal or unknown background | Classic console (no VT, cp437 or cp1252) | `NO_COLOR` | Pipe, `TERM=dumb` | Narrow (`W < 60`) | Screen reader | `--json` |
|---|---|---|---|---|---|---|---|---|
| Skin | chosen (`harbor`) | `ansi` | `ansi` through Win32, no dim | `mono` | none | as the terminal | `mono` | none |
| Banner | wide | wide | ASCII | wide, no colour | v1 title line | small | v1 title line | none |
| Title strip | strip and rule | strip and rule | ASCII strip and `-` rule | strip, no colour | v1 title line | facts under the name | v1 title line | none |
| Result markers | emoji | Unicode | ASCII | as the terminal | ASCII | as the terminal | words only (marker dropped; the label says it) | fields |
| Record bar, gutter | `▌` `│` in colour | `▌` `│` | `#` `\|` | `▌` `│` | `#` `\|` | same | none: a blank line separates reply and results | none |
| Prompt | prompt_toolkit | prompt_toolkit | prompt_toolkit (Win32 console) | prompt_toolkit, no colour | `input()` | prompt_toolkit | `input()` | none |
| Completion menu, ghost text, history | yes | yes | yes | yes | no | yes, meta column dropped | no (history still kept) | none |
| Toolbar | skin fill | terminal colours, reverse | reverse | reverse | none | compact or minimal | none | none |
| Menus | yes | yes | yes, ASCII pointer | yes, reverse selection | numbered pick | yes | numbered pick | none |
| Spinner, activity lines | animated | animated | result line only | animated | result line only | animated | one `Working on it...` line, then the result | none |
| Panels | rounded | rounded | ASCII box | rounded | ASCII box | rounded, `W - 2` | none: heading and indented lines | none |

The classic console runs prompt_toolkit through the Win32 console API, which it supports; the
ASCII glyph set is kept there because the raster fonts lack the Unicode glyphs.

### 5.2 Narrow terminal (60 columns)

Colour (60 columns; tags name the style role):

```text
[brand1]  ╻ ┏━┓ ╻ ╻ ┏┓╻[/]    [accent2]┏━┓ ╻[/]   [bold]John AI[/] [muted]0.1.0[/]
[brand2]  ┃ ┃ ┃ ┣━┫ ┃┗┫[/]    [accent2]┣━┫ ┃[/]   personal mode [muted]·[/] owner_demo
[brand4]┗━┛ ┗━┛ ╹ ╹ ╹ ╹[/]    [accent2]╹ ╹ ╹[/]   [muted]Wed 28 Oct · 14:32[/]

  [ok]✓[/] John AI is running    [muted]last tick 12 s ago[/]
  [ok]✓[/] 2 open tasks
      [muted]1 proposed task to review[/]
  [warn]![/] 1 approval waiting    [muted]→[/] [cmd]/inbox[/]

[muted]Ask anything, or type[/] [cmd]/[/] [muted]for commands.[/]
[border]────────────────────────────────────────────────────────────[/]
[accent]john ›[/]
[bar] [ok]●[/] running │ model [ok]✓[/] │ [muted]○[/] WhatsApp │ quiet from 22:00 [/]
```

### 5.3 Classic console (ASCII, 79 columns)

Plain, ASCII profile (79 columns):

```text
     _    ___    _   _   _   _         _      ___
    | |  / _ \  | | | | | \ | |       / \    |_ _|
 _  | | | | | | | |_| | |  \| |      / _ \    | |
| |_| | | |_| | |  _  | | |\  |     / ___ \   | |
 \___/   \___/  |_| |_| |_| \_|    /_/   \_\ |___|
John AI 0.1.0 | personal mode | owner_demo | Wed 28 Oct 14:32

  + John AI is running    last tick 12 s ago
  + 2 open tasks          1 proposed task to review
  ! 1 approval waiting    -> /inbox

Ask anything, or type / for commands. Tab completes.
-------------------------------------------------------------------------------
john > /tasks
Your tasks (2) | proposed (1)                ^v move | Enter choose | Esc close
> 1  obl_3f2a9c  needs you  Thu 24 Dec        Book flights for Christmas
  2  obl_81c0de  open       Fri 6 Nov 09:00   Renew library card
  3  obl_a41b77  proposed   Sat 7 Nov         Return the borrowed drill
 owner_demo | * running | model + | o WhatsApp not connected | quiet from 22:00
```

### 5.4 Screen reader

No art, no animation, no boxes, no toolbar, no emoji; numbered menus; every screen is its plain
text. A turn reads in order: the question, one `Working on it...` line, the label, the reply, a
blank line, the result lines by their words.

Plain, screen-reader profile (80 columns):

```text
John AI · personal mode · owner_demo

  ✓ John AI is running    last tick 12 s ago
  ✓ 2 open tasks          1 proposed task to review
  ! 1 approval waiting    → /inbox

Type /help for commands, /quit to leave.

john › can dinner with Mark move to Saturday?
Working on it...
John AI
Saturday evening is free from 18:00. Dinner with Mark is on Friday at
19:00 and has guests, so I need your OK before I move it.

Confirm this change?
  Move: Dinner with Mark
  2026-10-30 19:00–21:00 → 2026-10-31 19:00–21:00
  It has guests. One-use, valid for 10 minutes.
Confirm? [y/N] y

Moved: Dinner with Mark · 2026-10-31 19:00–21:00
```

### 5.5 `NO_COLOR` and `--json`

`NO_COLOR` is the `mono` skin: bold, underline and reverse stay, every hue goes; art, strip,
toolbar and menus stay. `--json` is unchanged from v1 5.7: one document, `"schema": 1`, no art,
no styles, the same exit code.

---

## 6. Rules that stay

- **Code-written text is language-neutral or catalogued (AD-30).** Screens stay English (D11.7).
  Every line that sits beside model text in a turn (the `John AI` label, result lines, the
  confirmation card title, the button words, activity lines) comes from the catalogue or is a
  symbol, an ISO date or a count. No regex, keyword or phrase list reads the owner's or the model's
  words to decide what to draw.
- **No model text is styled as a system line.** Model text is unstyled, inside the gutter, with
  box and block characters removed; markers, record bars, panels, menus and the toolbar are drawn
  only by code from typed objects (P13). A third party writing "approved" in a message is source
  content; it never becomes a button, a card or a record.
- **No secrets on screen.** v1 P5 and 5.3 stand: tokens, OAuth values, nonces and approval codes
  never reach a screen, the toolbar, the history file, a menu, a snapshot or a log. Telegram IDs
  are masked. The toolbar and the menus show counts, states, short IDs and, in the session only,
  the owner's own task titles.
- **Owner identity only from the transport.** The toolbar's owner and every command's owner come
  from the trusted local configuration (`LocalOwnerChannel`), never from typed text, a menu row or
  a source.
- **One system** (v1 P7): every colour, glyph, art line and box lives in `theme.py`, `art.py` and
  `render.py`; the literal-grep test extends to hex colours and the new glyphs.
- **Nothing on screen needs the network.** The banner, toolbar, completion and menus read the
  database and the run-status file only (v1 4a: under 300 ms).
- **Exit codes, `--json`, `--verbose`, `--no-color`, `--ascii`** behave as v1 5.6 and 5.7.

---

## 7. What to reuse from Hermes

Hermes Agent (NousResearch/hermes-agent), MIT, Copyright (c) 2025 Nous Research, read at the pinned
commit `40804ce4074c561220c4a766e116e07b4873b1c3` (named in `docs/upstream-reuse.md` for D4.17b). The
licence allows copying and adapting with the notice kept. As with every earlier reuse: nothing is
vendored, each adapted function carries a comment naming the upstream file and commit, and the
slice that adapts code adds its rows to `docs/upstream-reuse.md`, `docs/upstream-provenance.toml`
and `THIRD_PARTY_NOTICES.md` in the same commit. Hermes is already listed there with its licence
file `licenses/Hermes-MIT.txt`.

| Hermes file and lines (at 40804ce) | What it does | How John AI adapts it | Not taken |
|---|---|---|---|
| `hermes_cli/skin_engine.py` 13 to 41 (`SkinConfig`: `colors`, `light_colors`, `dark_colors`, `spinner`, `branding`) | One dataclass per skin, with paired palettes for light and dark backgrounds | `theme.Skin`: name, a role table per polarity, the 256 values; frozen | YAML user skins, `custom_css`, per-tool emoji, branding phrases ("Goodbye! ☤"), banner art strings inside the skin |
| `hermes_cli/skin_engine.py` 500 to 558 (`_STYLE_PALETTE`, `_STYLE_TEMPLATES`, `get_prompt_toolkit_style_overrides`) | Derives every prompt_toolkit style class (status bar, completion menu, selected row) from one palette | `theme.prompt_style(skin)` builds the prompt_toolkit `Style` from the same role table that builds the Rich `Theme` (1.2) | The `@name` fallback chain; the approval, sudo, voice and clarify classes |
| `hermes_cli/banner.py` 724 to 763 (`build_welcome_banner`: art on the left, info on the right in a `Table.grid`; the logo printed only when the terminal is 95 columns or wider) | Wide art only where it fits, an info column beside it | `art.banner(profile, facts)`: wide, small or ASCII by width and glyph set (1.1), info column of facts | The PyPI and git update check, tool and skill lists, MCP probing, release links, the caduceus and logo art |
| `agent/display.py` 921 to 944 (`KawaiiSpinner._animate`: one line in a non-terminal, animated frames and elapsed time on a terminal) and 959 to 962 (`print_above`) | A spinner that prints once when piped and lets lines appear above it | `Ui.spinner` keeps v1's 300 ms threshold and gains `above(line)` for activity lines (2.7) | Kawaii faces, thinking verbs, emoji spinner sets, the wings |
| `agent/display.py` 1111 to 1114 (`_cute_row`: `┊ {emoji} {verb:9} {detail}`) | One aligned row per tool call | The activity line `┊ Calendar   looked at Sat 31 Oct: 2 events`, with a fixed label column and counts only | Emoji per tool, argument previews (they would show content) |
| `hermes_cli/commands_completion.py` 259 to 476 (`SlashCommandCompleter`) and 479 to 524 (`SlashCommandAutoSuggest`) | prompt_toolkit completer for `/commands` with a meta column; ghost text for the rest of a command | `prompt.py` `CommandCompleter` over `voice.COMMANDS` and `Session._candidates`; ghost text from the first completion (2.4) | Skill, plugin and file (`@`) completions, fuzzy file search, the "shortest match" ghost rule |
| `hermes_cli/cli_tui_mixin.py` 2187 to 2215 (`TextArea` with `FileHistory`, `ThreadedCompleter`, `complete_while_typing`, `AutoSuggestFromHistory`) | Input with history and a completer that never blocks typing | `PromptSession` (not a full-screen `Application`) with a filtered `FileHistory` subclass and `ThreadedCompleter` | The full-screen layout, multi-line input, image and voice bars, the subagent dock |
| `hermes_cli/cli_status_bar_mixin.py` 1017 to 1106 (`_status_bar_segments`: width tiers under 52, under 76, wide; one segment list for the plain and styled renderers) and 1180 to 1184 (trim on overflow) | A status bar that fits any width and can be printed as plain text too | The toolbar (2.6): the same three tiers, one segment builder for the styled bar and the plain text used in tests | Token, cache, latency, battery, git branch and session-title segments |
| `hermes_cli/curses_ui.py` 653 to 661 (`_simple_header`: title and key hints) and 876 to 908 (numbered fallbacks) | Menu header with key hints; a numbered text fallback when curses is missing | The picker header (3.1); the fallback is v1's numbered pick, which already exists | curses itself (Windows CPython has no `curses`), fuzzy search scoring, the radiolist with headings |
| `hermes_cli/cli_panel.py` 1 to 28 (`_Panel`: title inlined in the top rule `╭─ Title ───╮`) | Bordered overlay panels | Idea only: Rich's `Panel` already draws this (v1 2.4) | The fragment accumulator |
| `hermes_cli/cli_render.py` 122 to 133 (Rec. 709 luminance) and 240 to 279 (light-mode ladder: explicit setting, `COLORFGBG`, OSC 11 query, terminal defaults) | Decides whether the background is light | The polarity rule of 1.2: setting, `COLORFGBG`, Windows Terminal default; luminance for `test_skin_contrast` | The OSC 11 query (stray input on slow terminals; needs `termios`), the hex remap table |
| `hermes_cli/colors.py` (already reused in D11.2) | `NO_COLOR` / `TERM=dumb` / not a terminal | Unchanged | |

Nothing of the Hermes art, kawaii faces, skins' names, branding text or emoji choices is used.

---

## 8. New code and the dependency proposal

### 8.1 prompt_toolkit

**Proposal: add `prompt_toolkit==3.0.53`** (the version Hermes pins and the newest on PyPI on
8 Nov 2026; BSD-3-Clause; one dependency, `wcwidth`, MIT). The integration owner runs `uv add
"prompt_toolkit>=3.0.53,<4"` and adds the two licence rows to `THIRD_PARTY_NOTICES.md` in the same
commit (AGENTS.md).

Why it is needed:

- Windows has no `readline`, so today's session has no completion, no persistent history and no
  menus there (v1 5.5). Windows is the primary target.
- Python on Windows has no `curses`, so arrow-key menus need a library that speaks the Windows
  console. prompt_toolkit does, on Windows Terminal (VT) and on the classic console (Win32 API).
- The toolbar, the completion menu with a meta column, ghost text, reverse search and inline
  pickers are all first-class prompt_toolkit features; Rich has none of them (it renders output,
  it does not read keys).

| Alternative | Why not |
|---|---|
| Textual | Full-screen application: replaces the scrolling transcript, larger dependency tree, harder to keep pipes and screen readers plain |
| questionary, InquirerPy | Built on prompt_toolkit anyway; adds a layer and its own look on top |
| pyreadline3 | Line editing only (no menus, no toolbar); v1 already declined it |
| windows-curses | Menus only, no completion or toolbar, and a compiled wheel |
| Hand-written key reading (`msvcrt`, `termios`) | Two platform code paths for what prompt_toolkit already tests |

Containment: prompt_toolkit is imported only inside `prompt.py` and `picker.py`, and only when the
profile is `interactive_ui`. `john status`, pipes, tests of screens and `--json` never import it.
If the import fails the session falls back to today's `input()` path and says nothing.

Rich and prompt_toolkit share the terminal without conflict because they never draw at the same
time: prompt_toolkit owns the screen while the prompt or a menu waits, Rich prints between prompts
(the spinner runs while no prompt is shown). Notices that arrive while the prompt waits are out of
scope; they would need `patch_stdout`.

### 8.2 Module changes

| Module | Change |
|---|---|
| `theme.py` | `Skin` and the four skins with their role tables; `Profile` gains `color_system`, `polarity`, `emoji`, `interactive_ui`, `screen_reader`; the new glyphs; `rich_theme(skin, polarity)` and `prompt_style(skin, polarity)` from one table |
| `art.py` (new) | The three banners as constants and `banner(profile, facts) -> list[Text]` |
| `render.py` | `Ui.strip(name, facts)` (title strip), `Ui.reply(model_text)` (label and gutter), `Ui.records(lines)` (record bars), `Ui.card(...)` (confirm and error cards), `spinner.above(line)` |
| `prompt.py` (new) | `build_prompt_session(profile, services)`: completer, auto-suggest, filtered history, key bindings, toolbar segments |
| `picker.py` (new) | `pick_one`, `choose`, `confirm`, `check_many`, each with the numbered fallback |
| `session.py` | Uses `prompt.py` when `interactive_ui`; menus for bare `/tasks`, `/sources`, `/skills`, `/tools` and for commands typed without their argument; replies through `Ui.reply` and `Ui.records` |
| `console.py` | Welcome banner, plan rail progress bar, step rules, choice bars for the pinned questions |
| `screens.py` | Title strip on every screen; error card for stopping errors; doctor's "This terminal" group |
| `program.py`, `parser.py` | `john skin`, `john theme`; `--screen-reader`; coloured `john --help` on a terminal |

### 8.3 Seams (outside the presentation layer; each is backwards compatible)

| # | Seam | Why | Where |
|---|---|---|---|
| a | **A structured reply.** `CliAsk.answer` and `LocalOwnerChannel.run` return the model's text and the result lines separately (`model: str`, `records: tuple[RecordLine, ...]`, `private: str`) instead of one joined string. `str(result)` keeps today's text for callers that want it | P13: the terminal must know which lines code wrote, as Telegram does with its `RECORD` span (`owner_text.compose_blocks`) | `src/pa/cli/ask.py`, `src/pa/cli/local_channel.py` (CLI-owned) |
| b | **Activity events** (optional). The chat agent's tool runner calls an optional `on_activity(family, kind, count, day)` after each tool call, content-free | The activity lines of 2.7 | `src/pa/agents/` (integration owner); the session works without it |
| c | **Model state in the run-status file.** `john run` already probes Ollama; it records `model: ready / loading / unreachable` with the time | The toolbar must not call Ollama | `src/pa/ops/run_status.py` (integration owner) |
| d | **`cli.json`** in the data folder holding only `skin`, `theme`, `screen_reader`, `menus` | Owner preferences that survive a restart, separate from `.env` settings | `src/pa/cli/` only |

---

## 9. Implementation slices

Four slices, in order. Each adds snapshot tests in the profiles of v1 6.3 plus the new ones:
`color256` and `truecolor` (ANSI kept, harbor dark), `light` (harbor light), `ember`, `mono`,
`sr80` (screen reader) and `ascii79` (classic console). Snapshot clock and data as v1.

### D11.9a: identity: skins, glyphs, banner art (M; no dependency)

- `theme.py` skins and role tables, profile detection of colour system, polarity, emoji and screen
  reader; `art.py`; title strip; `john skin`, `john theme`, `/skin`, `/theme`; `cli.json`; doctor's
  "This terminal" group.
- Acceptance:
  - snapshots of the session banner and the `status` strip in `truecolor`, `color256`, `light`,
    `ember`, `ansi` (`color80`), `mono`, `plain80`, `plain60`, `ascii79`, `sr80`;
  - `test_skin_contrast` (1.2 thresholds, recomputed from `theme.py`);
  - `test_skins_identical_text` (P15) over every existing screen builder;
  - `test_profile_matrix` extended with `COLORTERM`, `WT_SESSION`, `COLORFGBG`, `JOHN_THEME`,
    `JOHN_SKIN`, `JOHN_SCREEN_READER`;
  - `test_width_budget` (v1) over the three banners at 80, 60, 40, with a 40-character owner name;
  - `test_no_style_literals` extended to hex colours, the new glyphs and the art characters
    outside `theme.py` and `art.py`;
  - every v1 plain-pipe snapshot unchanged (P8).

### D11.9b: screens and replies (M)

- Title strip on `status`, `doctor`, `tools`, `update`, help; the error card; `onboard` welcome
  banner, plan rail progress bar and step rules; the reply label, gutter and record bars; seam a.
- Acceptance:
  - snapshots of every screen of section 4 in `truecolor`, `plain80`, `plain60`, `ascii79`, `sr80`;
  - `test_model_text_cannot_draw_a_record` (P13) with `▌`, `✅`, box characters, `\x1b[32m`,
    `[green]x[/green]` and a bidi override in the model text;
  - `test_strip_decoration` (P12): `color` render minus art, rules and boxes equals `plain`;
  - `test_record_markers_by_tier`: emoji, Unicode and ASCII tiers for all seven markers;
  - the pinned onboarding question list (D3.18, D11.7 3.8) unchanged;
  - P1 test (every problem row has a fix) still passes, including doctor's new group.

### D11.9c: the prompt_toolkit session (M/L; the dependency lands first, by the integration owner)

- `prompt.py`: `PromptSession`, completer, ghost text, filtered history, toolbar, key bindings;
  thinking spinner with `above()`; seam c (and seam b if the integration owner takes it).
- Acceptance (prompt_toolkit's `create_pipe_input` and `DummyOutput`, no real terminal):
  - typing `/s` lists the five `s` commands in `/help` order; Tab selects the first; Enter
    inserts and does not send; a second Enter sends;
  - `/why ` lists the short IDs with state and due; titles absent under minimal replies;
  - history: `/tasks` is kept; `/approve act_5d19e0 ...`, free text and a line with a code are not
    (the v1 rule, now on every platform);
  - toolbar text at widths 100, 80, 60 and 44 equals the 2.6 tiers; running, sources and quiet
    hours inside and outside the window (fixture clock 21:59 and 22:01, and the 25 Oct night);
  - the toolbar's owner is the configured owner even when the typed line names another;
  - Ctrl-C twice leaves with exit 0; Esc during a fake slow answer prints the stop line; a result
    line produced before the stop is still printed;
  - with prompt_toolkit made unimportable, the session runs on `input()` and the v1 snapshots pass.

### D11.9d: menus and pickers (M)

- `picker.py` and its use in `/tasks`, `/inbox`, `/sources`, `/skills`, `/tools`, commands typed
  without their argument, every confirmation of 3.6 and the onboarding answers of 3.7.
- Acceptance:
  - `test_menu_parity` (P14): each menu action sends exactly the typed line through the channel;
  - default No: Enter on a fresh confirm declines; `y` confirms in English, `s` in Portuguese
    (`yes_answers`); Esc and Ctrl-C decline; nothing is asked without a terminal;
  - collapse: after a menu closes, the transcript equals the typed command's output;
  - numbered fallback snapshots (no prompt_toolkit, screen reader) equal v1's numbered pick;
  - the WhatsApp checklist writes the same exclude list as the typed `1 3` answer;
  - `JOHN_MENUS=off` gives the typed behaviour everywhere;
  - key-sequence tests for every shape: ↑ ↓ wrap, numbers, letters filter, Esc.

Optional afterwards, by Rodrigo's choice: notices while the prompt waits (`patch_stdout`), a third
skin, a restart verb for `john update`.

---

## 10. Decisions for Rodrigo

Decided by Rodrigo on 8 November 2026 (the proposal column is what this design first suggested).

| # | Question | Proposal | Decision |
|---|---|---|---|
| 1 | Default skin | `harbor` (teal and coral). `ember` is the warmer, Hermes-like alternative | **`ember`.** `harbor` and `ansi` stay available, and `mono` comes from `NO_COLOR` (or by choice). The rule of 1.2 that picks `ansi` on a 16-colour terminal or an unknown background is unchanged |
| 2 | Add prompt_toolkit | Yes (8.1); without it Windows gets no completion, history or menus | **Yes.** It lands in D11.9c; D11.9a and D11.9b need no new dependency |
| 3 | Emoji in the terminal | Only as the first symbol of result lines, on terminals that draw them (1.3) | **Whatever looks and works best:** the emoji markers where the terminal draws emoji, and the v1 one-cell and ASCII glyphs otherwise. Detection is the one of 1.3 (`Profile.emoji`) |
| 4 | Menus on by default | Yes, with `JOHN_MENUS=off` for typing only | **Yes** (D11.9d) |
| 5 | Activity lines while John AI answers (seam b) | Yes, content-free; the session works without them | **Yes** (D11.9c) |
| 6 | Restart after `john update` | A `john service restart` verb would give the `!` row its fix line; out of D11.9 | Still open: out of D11.9 |

### Built so far

- **D11.9a** (identity): `theme.py` (skins, role tables, 256 values, glyphs, result-marker tiers,
  profile detection of colour system, polarity, emoji and screen reader), `art.py`, `prefs.py`
  (`cli.json`), `john skin [name]`, `john theme [dark|light|auto]`, the "This terminal" group of
  `john doctor`, and the small banner on `john --help` at a terminal. `/skin` and `/theme` inside
  the session are not built: changing the skin mid-session needs the prompt to be rebuilt, which is
  D11.9c.
- **D11.9b** (screens and replies): the title strip on every screen that had a title line and on
  `help` and `update`, the error card (an unexpected error, a refused update, an error category,
  a failed required setup step), the welcome banner, progress bar and step rules of `onboard`, the
  first-run card with the small banner, and the reply label, gutter and record bars of the
  session, fed by the structured reply of seam a (`pa.cli.reply.Reply`).
- **D11.9c** (the session): `prompt.py` (`PtPrompt`: the `john` prompt, the `/` completion menu
  from `voice.COMMANDS` with a one-line meta, ghost text, `OwnerHistory` filtered by
  `history_allowed` and capped at 200 lines, the bracketed-paste rule, the toolbar with a 5 s cache
  and a background refresh, `KeyWatcher` for Esc and Ctrl-C while the model answers), `toolbar.py`
  (the segments and the three width tiers, pure data), `activity.py` (the catalogued activity
  lines), `keyboard.py` (when the layer may run: `interactive_ui`, `menus_enabled`,
  `default_keyboard`), `uiports.py` (the protocols the session talks to, so `session.py` never
  imports prompt_toolkit), `/skin` and `/theme` inside the session (`SessionServices.appearance`),
  the input rule, the first-answer hint at 15 s once per session, and the seams: the activity
  callback (`TurnState.on_activity`, `ChatAgent.run`, `answer_chat`, `LocalOwnerChannel.run`,
  `CliAsk.answer`) and the model state in the run-status file (`RuntimeHealth.set_model`,
  `RuntimeView.model`, read by the toolbar and never probed).
- **D11.9d** (menus): `picker.py` (`PtMenus`: list, choice bar, confirmation with No focused,
  checklist), the menus of `/tasks`, `/inbox`, `/sources`, `/skills`, `/tools` and of a command
  typed without its argument (each choice echoed as `→ /command` and run by `Session._dispatch`),
  the confirmation cards (the session's own questions and, through `PromptRelay`, the calendar
  confirmation of the chat agent), the onboarding answers and the WhatsApp checklist
  (`RichConsole(menus=...)`), `--no-menus`, `JOHN_MENUS=off` and `cli.json` `menus`.
- Not built: Delete of a skill John AI wrote from the skills menu (`/skills delete` is not a
  session command, only `john skills delete`), `Connect` of a source runs `/sources connect <key>`
  (the chat's reply naming `john onboard`, not an in-session sign-in), the stop key does not cancel
  the model call itself (it stops waiting; effects are recorded as usual), the `Keys` block of
  `/help`, the plan rail list and the pinned `Start?` choice bar of the welcome (they belong to the
  D11.7 flow, which is not built on this branch), and notices while the prompt waits
  (`patch_stdout`).

- **D11.9e** (polish, 9 Nov 2026, Rodrigo: "more detail, but still clean"): decoration only, so
  P12 holds (a pipe, `--json` and the screen reader are byte-identical). On a terminal: a past due
  date reads `overdue 2d` in the warning colour in `/tasks` (the words carry the meaning); the reply
  label carries the turn time (`John AI  14:32`, code's clock); `/help` ends with a three-line
  `Try` block; the error card ends with `More detail: john logs`; a numbered onboarding step shows
  its place on a thin bar and `You can change this later with john onboard <step>`; the headings
  of `/tools` and `/sources` carry counts. The gallery of the real screens is
  `docs/delivery/john-cli-v2-screens.html` (`scripts/render_cli_gallery.py`; the pre-polish copy is
  `archive/john-cli-v2-screens-before.html`). Not built, because each needs data the screens do not read
  today (no new reads were added): the `john status` Today and Learning sections and per-source
  counts, the toolbar's next-event countdown, skill provenance dates, citation lines under a
  reply (`Reply` carries none), and the regrouped `/help` (the groups are shared with Telegram).
