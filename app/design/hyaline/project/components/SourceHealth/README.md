# SourceHealth

The places the assistant reads from, how recently it read each one, how much of it, and whether it may write there. A proactive assistant is only as good as what it can currently see, so this is always one tap away.

## Anatomy

- Head: "Sources", a count of how many are current, and "Check now".
- A warning Banner when a source is stale: which one, since when, and what follows from it.
- One row per source: icon, name, a line with last read time, coverage and access, a Badge, and a Switch to pause watching.

## States

| Badge | Meaning |
| --- | --- |
| Current (positive) | Read within its expected interval |
| Reading (info) | A read is in progress |
| Offline (warning) | Reads are failing; the last good time is shown |
| Paused (neutral) | Turned off by the owner, with the date |
| Needs sign-in (danger) | Access expired; the row gets a "Sign in" button |

## Rules

- Coverage is stated: "next 60 days", "last 30 days", "two chats you chose". The owner must know what is outside the window.
- Access is stated per source: "Read only" or "Can write".
- A stale source changes behaviour, and the Banner says how: nothing is decided from a source that is not current.
- Pausing is immediate and needs no confirmation. Resuming says what will be read.
- Sources are named by what they are (Calendar, Mail, Messages), with the provider in the details.

## Don't

- Don't show sync logs here. One line per source.
- Don't use a green dot alone; the Badge carries text.
