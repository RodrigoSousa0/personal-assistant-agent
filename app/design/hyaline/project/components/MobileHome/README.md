# MobileHome

A reference home screen for a phone app that tracks habits, quests and focus. Copy its structure, not its content.

## Structure, top to bottom

- **App bar** on the field: the date in `meta`, a greeting in display type at 24px, one icon action.
- **Standing**: a compact LevelBar and the Streak count in one `glass-1` row. Glanceable, not tappable in parts: the whole row opens the profile.
- **The one thing**: the daily QuestCard, the largest object on the screen, placed where the thumb reaches it without stretching.
- **Context**: a CellList of what is true right now (what is shielded, what is next).
- **Extras**: side quests as SwipeRows under a `meta` title.
- **Tab bar**: floating glass with four places and a centre action that starts a focus session.

## What makes it work on a phone

- One column, `space-4` margins, nothing side by side except label and value.
- The accent appears four times: the level tile, the Meter fills, the reward chips, the centre action.
- One blurred bar (the tab bar) and `glass-1` cards on the field. The swipe row is solid.
- One staggered materialise on first load. After that, things move only when touched.
- Everything the person does daily is in the lower two thirds; settings and history are behind the app bar and the last tab.

## Don't

- Don't add a second card as large as the quest. If two things are the most important, neither is.
- Don't put a feed, tips or promotions on this screen.
