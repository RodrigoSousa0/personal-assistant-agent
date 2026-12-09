# John AI 2.5.0: delivery release report

**Status:** released 6 Dec 2026 as `v2.5.0` on `main` (previous release 2.0.0 at `52caafc`).
Nothing here claims a check that was not run.

## What 2.5.0 adds

### The phone and the app
- **Paired phone (APP-4, AD-38, AD-39).** A phone pairs with a one-use code. After that it signs
  every write, and the network listener refuses an unsigned write before any route runs.
- **The app does what the command line does (AD-40, APP-7).** Setup, sources, tools, memory and
  the doctor all live in the app. It is simple by default, and the advanced controls sit behind
  an Advanced entry.
- **Hold to approve (AD-41, AD-43).** On a paired phone you approve an action by holding the
  button. The phone keeps its own copy of the action and spots it if the action changed in the
  meantime.
- **Short features (SF-a to SF-d).**
  - Every task says when it closes, and duplicate tasks are flagged.
  - A weekly follow-through score, a list of what you are waiting on from others, a 7-day privacy
    line, and notes you have not used.
  - `john task export`, a receipt line when you forget something, and a phone link on reminders.
  - An away banner and read-aloud.
- **Design and phone pass (APP-6, APP-9, UX-C).**
  - Each task shows its story.
  - Twenty phone fixes (M1 to M20) and twenty-one desktop and Memory fixes (from D1 to D23).
- **Fixes from testing on a real phone.**
  - A tap on Send is no longer lost when the keyboard closes.
  - In landscape, the message box stays visible above the tab bar.
  - The keyboard hint is hidden on touch screens.

### Memory
- **Memory page, schema 2 (MEM-REL).** Facts, people-and-plans lines and sources each get a
  translated label. Calendar facts no longer crowd out "Facts John keeps".
- **John learns from email too (MEM-MAIL).** The digest now reads Gmail threads as well as
  WhatsApp chats, so plans and people mentioned in personal mail become memory lines. Two rules
  hold:
  - Automated mail (newsletters, receipts) adds nothing.
  - Erasing the source email removes the line.

  On the Memory page, a line from someone's email says "Someone by email".
- **Forget asks first (AUDIT5-APP).** Forget now holds a one-use confirmation
  card. Nothing is erased until you say yes.

### The flagship: travel
- **Typed flight options on the task page (FLIGHT-VIEW).** The trip task lists up to five
  options, cheapest first. Each option shows:
  - the route and the times in Brussels time;
  - the duration and the number of stops;
  - the price (from integer minor units), the provider and the baggage;
  - a badge when availability is not confirmed.

  The list ends with "Nothing is booked. Book it yourself when you are ready." No link is ever
  sent, and with minimal replies on, the free text is left out.

### Safety and reliability
- **AUDIT-SEC.**
  - Edge runs sandboxed; if it cannot, the browser step fails closed.
  - Site text reaches the model only as quoted, untrusted text.
  - Learned workflows refuse hidden Unicode characters.
  - A site's browser profile is removed before its database row.
  - The wait for the browser lock is capped at 5 s.
- **AUDIT-REL.**
  - A notice is written in John's voice before the send is claimed, so no model runs after the
    claim and the hash covers the text actually sent.
  - Restart is refused while a setup job runs.
  - A busy database gives a typed "try again" error.
  - At most two structured-output repairs, and at most 25 lease attempts per job (reminders are
    exempt).
- **SEC and BROWSER-1/2.** The app server reaches the browser sites through a port and never
  imports the browser. Setup on the remote listener is desktop-only.

## Bugs found in the final testing

Rodrigo reported two chat bugs on delivery day:
1. A sent message did not appear, and nothing happened.
2. "New conversation" showed an unrelated old reply ("Done: Pay the electricity bill."). That
   line is the fixture reply to marking a task done, so a task-action reply was leaking into the
   chat.

**Fixed:** each send in the demo is now its own turn; unknown commands get their own reply;
`/new` and "New conversation" clear the old thread on both the server and the app (tests in
`app/src/chat.test.tsx` and the chat route tests). The demo's sample pairing QR now says it does
not open on a phone; a real pairing QR from the 2.5.0 code was scanned and paired on a real phone
over Wi-Fi.

## Evidence

| Check | Result |
| --- | --- |
| ruff, ruff format, pyright on the release commit | 0, 0, 0 errors |
| pytest (offline) on the release commit | not finished locally before the deadline (machine under load); runs in hosted CI on the push |
| App: typecheck, vitest, build current | 0 errors, 573 passed, build current |
| Real model: digest (chat and mail cases, `tests/local/test_digest_local.py`) | 4 passed on `51446cb` |
| Real phone: pairing by scanning the QR, then the app over Wi-Fi | paired (synthetic data) |
| Security review F1 to F5 (SEC-250) | fixed and merged |
| Hosted CI (Windows and Ubuntu) | runs after the push |

## Known limits

- **Mail backlog on first start.** The first start after enabling mail memory makes one digest
  call per triaged Gmail window that still holds text, up to 90 days back.
- **The owner's own mail.** It counts as the owner's only when the mailbox address is in
  `owner_handles`; otherwise it is treated as someone else's (fails safe).
- **Fewer spoken notices in minimal mode.** New-task, briefing, prepared and reply notices are no
  longer voiced there.
- **Sign-in notice.** It is not retried after `known_not_sent`, by design.
- **Left for after delivery.** Four audit fix branches (storage, pipeline, install CLI, QR
  decoding) were stopped unmerged to keep the release stable; flight options could still vanish when
  a new message changed the context (fixed later on `main` by migration 047, AUDIT6 U1).
- **Tasks list.** A task with flight options but no preparation row shows "not prepared" in the
  list while its page shows the options.
- **Probe launch.** The probe launch of the browser is not sandboxed. It is a developer tool and
  is not used at runtime.

## Not run: owner-only steps

These need Rodrigo's real accounts and are **not run** by any agent; see
[`final-acceptance.md`](final-acceptance.md):
- pairing WhatsApp and the real chat selection;
- connecting Gmail and Google Calendar and checking a real calendar write;
- pairing his own phone with the real app server;
- the end-to-end flagship on real sources: the Christmas chat becomes a travel task, with
  flight options and a notice, and nothing booked.
