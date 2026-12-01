# Assistant: a proactive personal agent

The Assistant group is for products where an agent works for one person without being asked each time: it watches sources they chose, notices what creates an obligation, remembers, prepares a next step, asks when it must, acts, and checks that it worked. The AI group (Composer, Thread, ToolCalls, ApprovalCard) is for an agent you are talking to. This group is for one that speaks first.

## The loop, and its component

| Step | The owner's question | Component |
| --- | --- | --- |
| Watch | What can it see right now? | SourceHealth |
| Notice | What did it pick up, and from where? | ObligationCard |
| Remember | What does it believe about me, and since when? | MemoryFact |
| Prepare | What does it know how to do for me? | SkillCard |
| Ask | What exactly am I agreeing to? | ExactApproval |
| Act and verify | What did it do, and did it work? | ActionReceipt |
| Explain | Why did it do that? | RunTrace |
| Brief | What needs me today? | DailyDigest |
| Talk | How do I correct it? | OwnerChat |
| Measure | Does each part earn its place? | EvalMatrix |

AssistantHome in Pages puts them on one screen.

## On a phone

| Screen | Component |
| --- | --- |
| Home | AssistantToday: the digest as cells, with capture in the centre of the tab bar |
| A notification | ProactiveNotice: the fact, the proposal, one or two answers |
| Approving | ApprovalSheet: the exact change in a bottom sheet |
| Talking | OwnerChat |
| Telling it something | QuickCapture: say it, check how it was understood, save |
| What it knows | MemoryList: search, swipe to correct or forget |
| The contract | SourceSettings: what it reads, what it may do, when it speaks |

## Shared parts

- `hy-phase`: five segments for Noticed, Remembered, Prepared, Acted, Verified.
- `hy-evidence`: the quoted words, with source and time read.
- `hy-change`: field, now, after. Used in approvals, receipts and chat.
- `hy-expiry`: a ring and a time for how long an approval stays valid.
- `hy-trace`: the six stages of an episode.

## Rules for the whole group

1. **Evidence, not confidence.** Every claim the assistant makes about the owner's life shows the words it came from and when they were read. No percentages.
2. **Sorted by who acts.** Needs you, Handled, Watching. Never sorted by source app.
3. **An approval covers what is shown, once.** If the proposal changes, it is asked again. Expiry means no.
4. **Done means checked.** An action is finished when it has been read back from the source, and the receipt says so.
5. **Blind spots are stated.** A source that is not current is named wherever a decision could depend on it.
6. **Corrections stick visibly.** When the owner corrects something, the corrected fact is repeated back and shown as remembered.
7. **Quiet.** One message per obligation. No streaks, praise or nagging. An empty "Needs you" is the goal.
8. **The owner's words.** "Calendar writes need your approval", not policy names or identifiers. Identifiers are in RunTrace.

## Motion

The only motion in this group is functional: the digest rows arriving once, the expiry ring emptying, a BorderBeam on the one open approval, the trace stepping through an episode on replay, the typing dots in chat, and the capture wave while the microphone is on.
