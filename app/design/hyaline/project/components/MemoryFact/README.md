# MemoryFact

One thing the assistant remembers about its owner, with where it came from, when it became true, and every earlier version. Memory you can read is memory you can trust and correct.

## Anatomy

1. Head: the kind of fact ("Routine", "Preference", "Person", "Deadline") and a segmented control, "As known on", for looking back in time.
2. The fact as one sentence, then a line saying whether it is current or what replaced it.
3. KeyValue: true from (when it holds in the world), learned (when and how the assistant found out), used by (which abilities read it).
4. History: a Timeline, newest first. Each entry is a change, its source in words, and its date. Corrections quote what the person said.
5. Actions: "Correct" and "Forget".

## Two clocks

A fact has the time it is true and the time it was learned. They differ: a class moved on the 20th may only be noticed on the 22nd. Show both, never merge them. The "As known on" control answers "what did you believe then?", which is what explains an old decision.

## Rules

- Nothing is overwritten. A correction adds a version and marks the previous one replaced; versions later than the selected date are dimmed, not hidden.
- Every version names its source in plain words: "From you, in chat", "From your calendar", "From a message".
- "Forget" removes the fact and everything derived from it, and says so before it does. It uses a confirm Dialog that names the fact.
- "Correct" opens the sentence for editing in place. The person's words become the new evidence.
- Guesses are not facts. Something inferred but not confirmed is shown as a question in the DailyDigest, not stored here.

## Don't

- Don't show a confidence score.
- Don't list raw records or identifiers; this is for the owner, not for debugging. RunTrace is for that.
