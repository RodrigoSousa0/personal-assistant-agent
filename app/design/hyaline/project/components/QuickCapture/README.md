# QuickCapture

The fastest way to tell the assistant something: press the centre button, say or type it, check how it was understood, save. For people who would otherwise forget to write it down.

## Anatomy

- A BottomSheet at `glass-3` over the current screen, detents 300 and 500px.
- The words as heard, at 20px, in a polite live region. While listening it says "Listening."
- `div.hy-wave`: 28 thin bars that move only while `data-listening="true"`. Still bars mean the microphone is off.
- "Understood as": chips for the kind (Event, Fact, Task, Correction) and a two-column Change table with what, when, and where it will go.
- Bottom row, 52px: the microphone toggle, "Save" (primary), "Not what I meant".

## Behaviour

- Opens already listening when started from the centre tab button; typing is one tap on the text.
- The interpretation appears as soon as speech stops. Changing the kind chip re-reads the same words.
- "Save" stores it. If saving implies a change somewhere (a calendar event), it goes to "Needs you" as a proposal; the sheet says so.
- "Not what I meant" keeps the words and puts the cursor in them.

## Rules

- Always show the interpretation before saving. The words alone are not what gets stored.
- "Goes to" states the destination and whether approval is needed.
- The wave is the microphone indicator and moves only while audio is being captured. Under reduced motion the bars are simply taller while listening.
- Nothing is sent anywhere until Save.
- One thing per capture. If two were said, they are shown as two cards to save separately.

## Don't

- Don't auto-save after a pause.
- Don't answer a capture with a chat reply; captures are silent unless something needs the owner.
