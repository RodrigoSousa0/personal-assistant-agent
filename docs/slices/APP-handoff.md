# John AI app: handoff to Andrei (24 November 2026)

> **Read first: [AD-38](../decisions/AD-38-one-harness-three-interfaces.md), adopted by Rodrigo on
> 25 November 2026.** John is one harness with three interfaces (the terminal, Telegram and the
> app); the app is an easier way to see John's memory and information and to talk to John, not a
> separate product. What it changes for you:
>
> - **Who builds what.** Rodrigo's side (the orchestrator) builds the Python routes in
>   `src/pa/appserver/` and the harness wiring (chat, actions, approvals, the activity stream).
>   You build the screens in `app/` on the API contract (`docs/slices/APP-api-v1.md`).
> - **The contract for your chat, confirmation and approval screens is frozen** (AD-38 H0,
>   25 November 2026): [APP-api-v1, "AD-38 additions"](APP-api-v1.md#ad-38-additions-chat-confirmations-approvals-the-terminal-session).
>   It has sending a line and reading the reply by turn ID (polling, with the activity line), the
>   history, the confirmations list, the approval card with its typed app confirmation code, and the
>   terminal's login slot. Build on it now; each route answers `404` (`GET`) or `405` (`POST`) until the
>   slice that builds it (H1a, H1b, H1c, H2a, H2b) lands. Where the sections below disagree with it, the contract wins.
> - **Chat.** The app's question is an owner turn in the one owner-wide conversation, with the
>   resource `john-app`; the supervisor's one chat agent configuration answers it and the app reads
>   the reply back. No second agent, and the reply never goes to Telegram. The section "Chat in the
>   app" below is superseded where it says otherwise.
> - **Approvals.** The app confirmation code described below is adopted (AD-38 R5.1): the server
>   issues a short code bound to the action, its payload hash and the app session; the owner types
>   it back; the app never reissues. Held edits will bind to the owner and the change, so they can
>   be confirmed in any interface. The exact shapes and refusals are in the contract section above.
> - **New screens to plan for:** the follow-through trail of a task (a timeline from the message
>   that created it to the receipt that closed it), where each memory item came from, and a preview
>   of what "forget" will remove. Their view models come first, on Rodrigo's side.
> - **Branches.** `integration/john-app` is merged into `integration/teacher-improvements` for the
>   harness work; keep working on `integration/john-app`, and later merges carry your work over.

Rodrigo handed the app to Andrei on 24 November 2026 ("don't build the app, Andres will be
responsible for that"). This page says what exists, what was decided, and what the next slices
must handle. The design page with the real screens is the artifact "John AI App" (private to
Rodrigo; ask him to share it).

## What exists on `integration/john-app` (local, not pushed)

| Piece | Where | State |
|---|---|---|
| Decision | [AD-36](../decisions/AD-36-john-ai-app.md) | adopted: home Wi-Fi with QR pairing, React 19 + Tailwind + KokonutUI, approvals in the app with a one-use code, sessions as bearer tokens |
| API contract | [APP-api-v1](APP-api-v1.md) | session and reads frozen; chat, confirmations, approvals and the terminal session frozen by AD-38 H0 (routes not built yet); dedicated task actions and devices still to add |
| App (APP-2) | `app/` (Node project), built into `src/pa/appserver/static/` | Today, Chat (not connected), Tasks with detail, Memory, More; desktop and phone; en and pt; 95 tests |
| Server (APP-1) | `src/pa/appserver/`, started by `src/pa/ops/runtime.py` | inside `john run` on `127.0.0.1:8765`; `john app` sign-in; read API; reviewed twice |
| Ledger | `docs/delivery/status.md`, section "The John AI app, APP-0 to APP-2" | gate counts, follow-ups, owner gates |

Commands: `cd app ; npm ci ; npm test ; npm run build ; npm run check-build` (the build and its two
hashes are committed, so owners need no Node), then `uv run pytest tests/unit/test_app_build.py
tests/unit/test_appserver_auth.py tests/policy/test_appserver_boundaries.py
tests/integration/test_appserver_api.py -q`.

## APP-3: chat, task and memory actions, approvals

A code tracing of 24 November found the paths below; line numbers are from `integration/john-app`
at `3dace60`. Read them before briefing APP-3.

### Chat in the app

The safe path is the one Telegram already uses, with the app as a second chat.

1. **Store the question.** Use `ConversationLog.record_owner_message`
   (`memory/conversation.py:194`) on the Telegram control connection, with a new chat ID such as
   `APP_CHAT_ID = "john-app"` beside `CLI_CHAT_ID` (`conversation.py:107`), a fresh
   `provider_message_id` per request (`app_<uuid>`), and then `wake_ask()`. The supervisor's
   `_ask_step` (`runtime.py:2182`) answers it under the model lock: one GPU queue, and
   `_owner_first` already lets a waiting question go before background work.
2. **Keep the answer out of Telegram.** `_answer` (`runtime.py:2386`) stores the reply first
   (`record_reply`, 2431) and then sends to Telegram. For an app turn it must skip all of these:
   - `_deliver` (2445);
   - the `:private` message (2456);
   - `_show_confirmations` (2462) and `_show_edits` (2463);
   - the typing bubble (2390).

   `Turn` has no chat field, so find it through `source_events.resource_id` or add one; adding one
   is a core change and goes in an orchestrator commit.
3. **No Telegram apology.** `_answer_expired` (2347, via `expired_unanswered` at 2360) would send a
   "stale question" message to Telegram for an app question. Exclude the app chat there.
4. **Build a second chat agent.** `_chat_agent_for` (2714) builds one agent with the Telegram
   `control_chat_id`. Held edits, owner tasks, sites and the source-pause guard read that ID
   (`agents/chat_tools.py:1021-1031`, 1617, 1658; `chat_flights.py:141`). Build a second agent
   with the app chat ID, as `CliAsk` does (`cli/ask.py:175-191`).
5. **Name the channel.** `chat_context._channel_text` (`agents/chat_context.py:524-545`) knows
   only the terminal; without an app branch the model is told an app turn came from Telegram.

### Commands, task and memory actions

- Reuse `LocalOwnerChannel` (`cli/local_channel.py:137`) inside the supervisor:
  - free text goes to the stored-question path above, never its in-process ask;
  - call `run()` through the supervisor's `blocking` helper;
  - pass the shared `SitesService` and `ToolsService`;
  - give every request a fresh `app_<uuid>` message ID; receipts key on it
    (`channel/commands.py:679`, 726).
- `CommandResult.executed=False` is a refusal, not an exception (not found, wrong state). A stale
  revision raises `PaError(STALE_REVISION, ..., owner_visible=True)`.
- Memory: `MemoryView.handle(ctx, "pin" | "unpin" | "forget" | "show", ref)`
  (`ops/memory_view.py:153`). Forget needs the deletion manifest (`_manifest_ready`, 192-197);
  check that the supervisor's store has one. Never expose `export`.
- `tests/integration/test_command_parity.py` must cover the app too: the same reply and the same
  refusal category as Telegram and the terminal.

### Approvals and confirmations: decide before building

- **Approvals.** The clear nonce exists only in the unsent approval notice
  (`channel/cli.py:161-184`). `reissue` (`actions/approvals.py:130`) is CLI-only and makes a new
  nonce.

  An app with the terminal's trust could reissue and approve in one request. Then the owner never
  has to see a code, and "one-use code" turns into one tap.

  AD-36 promised a one-use code bound to the change. A design that keeps that promise:
  1. The server issues an app confirmation code bound to the action ID, the payload hash and the
     app session (4 to 8 characters, a 2-minute life, used once).
  2. The app shows the code on the approval card, and the owner types it back.
  3. Only then does the server submit the exact `/approve <id> <hash> <nonce>` line through the
     router.

  Write it into the contract and get Rodrigo's sign-off.
- **Held tainted edits (D4.20).**
  - They live in an in-memory `ConfirmationBook` (`web/confirm.py:115`), bound to the channel
    `"telegram"` (`channel/edit_confirm.py:87`), and a restart forgets them.
  - For the app: keep the held edit server-side, show `edit.preview`, check the digest, then run
    `apply_edit`. A binding with an `"app"` channel string gives the one-use rule and the TTL.
- **Calendar confirmations.** Their tokens are bound to `owner_chat` (`actions/approvals.py:390`),
  so the app cannot spend one issued for Telegram. An app path issues its own under the CLI
  context and needs the calendar `effects` mapping that only the tap handler and the CLI hold
  (`channel/confirmations.py:254`, 404).

### Open follow-ups from APP-1 and APP-2

- **Sign-in edge cases:**
  - a `#login` link opened in an already-loaded tab is a hash change: it is not exchanged and
    stays in the address bar, so handle `hashchange`;
  - a refused old link clears a still-valid stored token; keep the session when `/me` answers.
- **Smaller items:**
  - the task detail shows the server's English due text;
  - add an in-flight guard for overlapping polls;
  - uvicorn's own protocol-error answers carry no security headers;
  - a complete request head over 16 KiB sent in one packet is not refused.
- **Owner gates, none done:**
  - a real Edge window against a real `john run`;
  - Ctrl+C and Ctrl+Break with the server up;
  - no Windows Defender prompt;
  - another device on the Wi-Fi refused.

## APP-4: the phone on home Wi-Fi

AD-36 section 3 item 2 has the design:
- a second listener on the PC's private address only after a pairing;
- a QR code with a 5-minute, one-use code;
- device tokens kept as hashes and revocable from the desktop.

It needs a security review like APP-1's: binding, Host and origin with a LAN address, token
storage on the phone, and the plain-HTTP limit.

## What Rodrigo's side does meanwhile

The fix-first bugs and the teacher-note improvements (tasks v2, the planner role, memory recall)
are built on a separate branch from `integration/v1.2-memory`, so the two merge in either order.
They do not touch `src/pa/appserver/` or `app/`. When tasks v2 adds steps, the app shows them
through a later contract addition.
