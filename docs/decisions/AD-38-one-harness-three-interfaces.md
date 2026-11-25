# AD-38: One harness, three interfaces, and the follow-through John can prove

- **Status:** proposed by the orchestrator on 25 November 2026, for Rodrigo's adoption. The
  slices below run on `integration/teacher-improvements` after `integration/john-app` is merged into
  it. Andrei builds the app's screens on top of this record; the harness side is the orchestrator's.
- **Owner request, in Rodrigo's words (25 Nov):**
  1. "I want John AI to work like this: the same harness with 3 different interfaces, the cli,
     telegram and the app. The app shouldnt be separate from the cli and telegram, just an easier
     way to visualise memory and information and communicate with john AI."
  2. "Review and make strong improvements to the harness, compare it with hermes. [...] its very
     important that this project has something that separates it from hermes and other agentic
     frameworks and it should have something better than hermes."
- **Background:** the Hermes comparison of 18 November
  ([hermes-comparison-2026-11-18.md](../delivery/hermes-comparison-2026-11-18.md), sections 3.8,
  3.9 and 5), the proposals of the same day (sections 1.4 and 4), AD-36 (the app) and its handoff
  note `docs/slices/APP-handoff.md` on `integration/john-app`.
- **Amends:** AD-36 section 4 (chat and approvals), the APP-handoff "Chat in the app" section, and
  proposals 1.4 (chat while running), as section 4 below says.
- **Unchanged:** action policy; the exact one-use approval; owner identity from a trusted
  transport; taint and held edits (AD-30, D4.20); no model-facing schedule, URL, recipient or
  capability; no hosted fallback; one writer and one GPU queue.

## 1. One harness

The harness is the `john run` supervisor and nothing else: one store and writer, one worker, one
model queue, one chat agent configuration, one command router, one outbox, one set of view models.
The terminal, Telegram and the app are **interfaces** onto it. None of them owns logic for tasks,
memory, approvals or chat.

What exists today, and where it is still three products instead of one:

| Seam | Today | Problem |
|---|---|---|
| Terminal chat while `john run` runs | refused: `RUNNING_LINE`, "ask on Telegram, or stop `john run`" (`cli/lazy_ask.py:27`, `:65`) | the terminal is a separate product the moment John is running |
| Terminal conversation | its own resource `CLI_CHAT_ID = "john-cli"` (`memory/conversation.py:107`) and its own in-process `CliAsk` agent | what the owner says in the terminal is not the conversation John has on Telegram |
| App chat (planned) | the handoff plans a third chat ID, `APP_CHAT_ID`, and a second chat agent | a third conversation and a third agent |
| Held tainted edits | bound to the channel string `"telegram"` (`channel/edit_confirm.py:87`) | a change held in one interface cannot be confirmed in another |
| Calendar confirmations | tokens bound to `owner_chat` (`actions/approvals.py:390`) | same |
| Replies | `_answer` stores the reply, then always sends to Telegram (`ops/runtime.py` `_answer`) | the harness has no idea which interface asked |
| A turn | `Turn` carries no interface (`memory/conversation.py:111`) | the reply cannot be routed |

### Rules

- **R1. One conversation.** The owner has one conversation with John. Every owner turn and every
  reply is stored in it, tagged with the interface it came from (`telegram`, `terminal`, `app`).
  John's recent context reads the whole conversation, so what the owner said in the app is known on
  Telegram and in the terminal.
- **R2. The reply goes where the question came from.** A question asked in the app is answered in
  the app, never pushed to Telegram, and the same for the other two. Proactive messages (notices,
  reminders, briefings) keep going to Telegram, and the app and terminal show them too.
- **R3. One turn at a time per owner**, whichever interface asked, through the supervisor's existing
  stored-question path (`record_owner_message`, `wake_ask`, `_ask_step`) and its owner-first queue.
- **R4. One command grammar.** Every command and action exists in all three interfaces through
  `OwnerRouter`, with the same reply and the same refusal category. The parity test covers three
  interfaces.
- **R5. One approval, spendable anywhere once.** An approval code, a held edit or a calendar
  confirmation issued in one interface can be spent in any interface by the owner, exactly once,
  and is spent everywhere at that moment. No interface gets a one-tap approve. Identity still comes
  from the interface's own trusted transport.
- **R6. One set of view models.** Every screen of the app renders a view model the terminal also
  renders as text and Telegram as its short form. New information gets a view model first. The app
  adds visuals, never data the other two cannot reach.
- **R7. The terminal joins the running harness.** While `john run` runs, the terminal sends its
  question through the harness's local API (the loopback server of AD-36, with a token only the
  owner's account can read) and shows the answer. When `john run` is not running, the terminal works
  alone, as today. There is never a second model user.

## 2. What separates John from Hermes and other agent frameworks

**Hermes waits to be told what to do. John notices what other people expect of the owner, follows
it through, and can prove each step.**

| | Hermes and general agent frameworks | John |
|---|---|---|
| Where work comes from | the user's prompt, a cron job the user writes, a goal | the owner's incoming conversations: a commitment in a WhatsApp chat or an email becomes a tracked obligation with the quoted evidence and a resolved date, without a prompt |
| What "done" means | the agent's run ended | a receipt read back from the provider closes the obligation; a finished run is not a finished obligation |
| What the user can ask | "what did you do" (logs, sessions) | "why?" about any task, memory or answer: the message it came from, every role that ran, every proposal, approval, attempt and receipt |
| Forgetting | delete a memory file | "forget this" shows what it will reach (messages, index, digest lines, stored replies) and then proves it is gone |
| Proof that it works | demos | proactivity measured on synthetic families: detection precision, timely recall, on-time closure |
| Where it runs | a 64k-context hosted or large model; Hermes refuses smaller (`MINIMUM_CONTEXT_LENGTH = 64_000`) | a 4B model with an 8k context on the owner's GPU, with every prompt counted before it is sent |

The better-than-Hermes feature is the **follow-through trail** (section 3, H4): for any task, the
full chain from the message that created it to the receipt that closed it, the same in all three
interfaces. Hermes cannot build it, because it has no obligation, no payload-bound approval and no
receipt to show.

## 3. Harness improvements

| Slice | What | Contract change (orchestrator, before the slice) | Depends on |
|---|---|---|---|
| H1 | Interface-tagged turns and one conversation: R1 to R5. The terminal and the app write to the owner's conversation; `_answer` routes by interface; held edits and confirmations bind to the owner and the action, not to a channel string; the parity test runs on three interfaces | `OwnerInterface` (`telegram`, `terminal`, `app`) in `pa.core`; a nullable `interface` column on `conversation_turns` (existing turns read as `telegram`, or `terminal` for `john-cli`); one migration | merge of `integration/john-app`; DR1b (it owns `_deliver`) |
| H2 | The terminal joins the running harness (R7): `john` and `john ask` post through the local API while `john run` runs, show live progress and the answer; `RUNNING_LINE` goes | none | H1, the app server (AD-36, APP-1) |
| H3 | Live activity and `/stop`: code-written stage lines from run records ("reading your calendar", "drafting the reply") stream to the interface that asked; `/stop` ends the owner's turn at the next model-call boundary, never during a dispatch claim | a `cancelled` run outcome if `RunOutcome` lacks one | H1 |
| H4 | The follow-through trail: one view model per obligation joining the source events, link history, revisions, runs (role, calls, seconds, outcome), steps, proposals, approvals, dispatch attempts, receipts and closure; `/why` in the terminal and Telegram, a timeline in the app | none (read only) | TV2-a (steps) for the step rows |
| H5 | Explain and forget for memory: every memory item names its sources; "forget" shows a dry run of what erasure will reach, per store, before it runs, in all three interfaces; forgetting a note offers to forget the owner message it came from (MEM-1 security finding M1) | none expected (the dry run reuses the erasure selections) | MEM-1 |
| H6 | Evidence: run the development evaluation (C0, B1, B3; then the planner condition) on the local model and show the numbers in `john status` and the app | none | owner gate: integration owner's GPU run |

Order: H4 and H5 can start at once (read only). H1 follows the john-app merge and DR1b. H2 and H3
follow H1. H6 runs on the laptop when the GPU is free.

Each slice keeps the project's evidence rules: offline tests, the failure paths (duplicate delivery,
a crash between turn and reply, the wrong owner, a third party typing "approved", a tainted turn),
and a security review for H1, H2, H3 and H5.

## 4. What this changes in earlier records

- **AD-36 section 4 (Chat).** "The supervisor's own chat turn on the owner's control conversation"
  stays, and now means R1 and R2: the app's turn is tagged `app` and answered in the app.
- **AD-36 section 4 (Approve).** Becomes R5: the code shown in any interface works in any
  interface, once.
- **APP-handoff, "Chat in the app".** No `APP_CHAT_ID` thread and no second chat agent. The app's
  question is an owner turn tagged `app` in the one conversation; the supervisor's own agent answers
  it; the reply is routed to the app and kept out of Telegram (handoff items 2 and 3 still hold).
  The "Name the channel" item becomes: the context tells the model which interface asked.
- **Proposals 1.4.** Option (a), through the local API that AD-36 already added, instead of a
  separate pipe.

## 5. Open for Rodrigo

1. Adopt this record.
2. One conversation (R1) instead of one conversation per interface. Recommended: the owner talks
   to one John, and memory, tasks and approvals are already shared.
3. Merge `integration/john-app` into `integration/teacher-improvements` now, so the harness slices
   and Andrei's screens build on one branch (Andrei keeps working on `integration/john-app`; later
   merges carry his work over).
