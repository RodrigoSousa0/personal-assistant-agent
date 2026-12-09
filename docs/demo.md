# Demonstration: the defence walk-through, and the replays behind it

The defence demo runs on the real setup: your own accounts, the local model, `john run` and the
app. Everything below the walk-through is the fallback and the reviewer's offline evidence.

## The day before

- **Upgrade the database once.** Start `john run` and let it finish its first start: it backs up
  the database and upgrades it to migration 046. Do not do this for the first time on stage.
- **Run the live checks once.** Telegram pairing, a real calendar write through an approval, and the
  app (`john app`) on this laptop. Note anything that misbehaves; the replays below are the fallback.
- **Rehearse with the real timings.** WhatsApp is read every 60 s (`PA_RUN_WHATSAPP_INTERVAL_S`),
  Gmail every 300 s (`PA_RUN_GMAIL_INTERVAL_S`), a conversation window closes after about 60 s of
  quiet, and the outbox ticks every 30 s (`PA_RUN_OUTBOX_TICK_S`). For the session, lower the
  WhatsApp and Gmail intervals in `.env` and restart `john run`.
- **Check the phone once.** Windows Firewall asks once to allow the network listener on private
  networks: allow it, and make sure the Wi-Fi is set to a private network. The phone and the PC
  must be on the same Wi-Fi (a guest network or a hotspot that isolates devices will not work).
  Pair the phone, make one change from it, then revoke the test phone from Devices afterwards.
- **Mind the question cap.** The assistant answers 20 questions per rolling hour
  (`PA_ASK_RATE_PER_HOUR`); a rehearsal just before counts.
- **Decide what is on the projector.** The app shows your real tasks, notes and the lines your
  tasks came from. Look through Today, Tasks and Memory beforehand and forget anything you do not
  want shown (`/forget`, with its dry run). `PA_TELEGRAM_MINIMAL_REPLIES=true` keeps titles and notes
  out of Telegram, the app and the terminal if you prefer a neutral screen.

## Just before

```powershell
uv run john doctor --load
uv run john status
uv run john app
```

`doctor --load` warms the model (Ollama unloads an idle one after five minutes; setting
`OLLAMA_KEEP_ALIVE=-1` where Ollama starts keeps it loaded). `john status` should show every source
healthy. To show the terminal in English on a computer set to another language, start it with
`$env:LANG = "en_US.UTF-8"`.

## The walk-through (about eleven minutes)

The thread through every step: **John follows through on what people ask of you, and it can prove
each step.** Name the difference from a general agent (Hermes, OpenClaw) as you go.

1. **Today (1 min).** What needs you now: approvals with their countdown, changes waiting for a yes,
   what is due, the day's calendar, a source that needs fixing. *A general agent wakes up on a
   timer; John's day is built from the messages it read.*
2. **One task, end to end (2 min).** Open a task that came from a message (Tasks, then the task).
   Show the follow-through bar (Noticed → Remembered → Prepared → Acted → Verified), **why this task
   exists** (the exact line and the source it came from), the next step, what John prepared, the
   reminders and what John did. *This trail is the core difference: an obligation with evidence that
   closes only on a checked outcome.*
3. **Live: a new message becomes a task (2 min).** Send yourself a message in a selected WhatsApp
   chat or an email that asks something of you with a date ("can you send me the report by
   Thursday?"). While it travels, show the Activity panel in Chat: each agent step (triage, planner,
   specialist) with its calls, seconds and tokens against the budget. When the task appears, open it
   and show its evidence line. *Expect one to three minutes with lowered intervals.*
3b. **The flagship: Christmas becomes a trip (2 min).** Beforehand: flight search on (`john onboard
   travel --flow advanced` with home airport `BRU`, then `john workflow seed flights --approve`;
   setup section 7.3). In the selected WhatsApp chat, a contact (a second phone) writes
   **"Vens passar o Natal a Lisboa? Chegamos dia 20 de dezembro."** and you answer **"Sim!"** from
   your own phone, so the trip is yours (or `/accept` the invitation task in Telegram). John makes a
   travel task, checks the calendar and your preferences, reads the synthetic flight site and sends
   one Telegram notice with typed one-way options. Open the task: the options, the source line, and
   the state still open, because John never books. *Use exactly this message: "Natal" alone is not
   one certain day (John says so instead of searching), and the synthetic site answers only Brussels
   to Lisbon on 20 December 2026.* If it does not arrive in time, show the same screen from the
   sample data (`?fixtures=all`, the Christmas task).
4. **Changes, and who may approve them (1.5 min).** Ask in Chat for a calendar change ("move my
   study block on Tuesday to 14:00"): your own chat turn is the approval, so it runs at once and the
   reply shows the result read back from the calendar. A change John proposes from a source (a
   moved meeting in an email) instead waits as an approval that names the exact change; open one if
   it is waiting, and approve it with its one-use code. Then say what John refuses: a contact writing
   "approved" in a chat approves nothing; a turn that read someone else's text needs a code first;
   an `unknown` outcome is shown as "check by hand", never retried.
5. **Memory and forgetting (1 min).** Memory: notes and facts with where each came from. Run a
   forget with its dry run and show what it would erase before it does. *Erasure follows derived
   data and survives a backup restore.*
6. **The phone (1 min).** In the app on the PC, open More, then Devices, and choose "Pair a phone".
   Scan the QR code with the phone on the same Wi-Fi, and show Today on the phone. Accept or snooze
   one task on the phone, then show the change on the PC. *The phone stays on the home network; the
   change was signed by that phone, and a key never crossed the Wi-Fi.* Say the limit: plain HTTP,
   so reads can be seen on the same Wi-Fi.
6b. **A watched site (30 s, optional).** Setup > Sites shows Leho (fixture mode: the synthetic
   page `leho.fixture.invalid`); choose Read: three deadlines are counted, no model runs. Switch
   Watch on and, at the watch's next pass, they arrive as proposed tasks, one due on 25 Oct 2026,
   the night the clocks go back, still dated the 25th in Brussels.
7. **Close (30 s).** A 4B model with an 8k context on this laptop, measured: the frozen evaluation
   and its numbers are in `docs/release-v2.md`. Everything runs locally; the Claude API is opt-in.

If the model server fails mid-session, `john status` shows `triage: failing (model unavailable
...)`; restart Ollama and the waiting windows are read on the next look. If a live step does not
arrive in time, move on and come back to it; the replays below show the same steps offline.

## Without accounts: the app's sample data

To show the interface without any account (a fallback, or for a reviewer):

```powershell
cd app
npm ci
npm run dev
```

Then open `http://localhost:5173/?fixtures=all`. `npm run build:demo` builds the same as one
self-contained HTML file. Label it as sample data: it is the app with canned answers, not the
pipeline.

## From a clean checkout: the offline replays

Everything below runs offline, on CPU, in fixture mode, with scripted models and fake effects. No
account, network service, GPU or personal data is used. Each command needs a **new** database file
(an existing file is refused untouched); without `--db` a fresh temporary folder is used.

```powershell
git clone https://github.com/RodrigoSousa0/personal-assistant-agent.git
cd personal-assistant-agent
uv sync --locked
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit tests/policy tests/contract tests/recovery   # the fast suites
```

The whole offline suite (`uv run pytest`) has about 17,300 tests and takes about an hour on the
laptop. Run it before a session, not during one.

| Command | Shows | Report line |
|---|---|---|
| `uv run john fixture run` | synthetic chat → durable events, window and triage job (no model) | IDs only |
| `uv run john fixture d4` | source → validated facts → obligation; replay without inference; correction; stale-edit rejection; schedule repair; mixed/sole-support erasure | `D4_DEMO {...}` |
| `uv run john fixture d5` | separate specialist with real in-process MCP reads; schedule and deadline preparations; correction and cancellation invalidation | `D5_DEMO {...}` |
| `uv run john fixture g1` | one obligation despite a duplicate delivery, a next step prepared without an owner request, owner notice through the effects gateway with receipt and echo suppression, one reminder, cancellation, owner correction | `G1_DEMO {...}` |
| `uv run john fixture g2` | changed meeting → exact calendar proposal → owner `/approve` with action ID, payload hash and nonce → fake calendar move, readback receipt → meeting closed on that receipt; study deadline notified and honestly open | `G2_DEMO {...}` |

Each command exits non-zero and prints a typed failure if any of its checks fails. The JSON reports
contain IDs, states and counts, never message bodies. Label them as **fixture replay**: the owner
channel and calendar are in-memory fakes, the "owner" approval in `g2` is the replay reading the
request it just rendered, and the models are scripted. Real-model and live-source evidence are
separate (see `docs/delivery/status.md`).

## Model-backed replays (the laptop with the GPU)

```powershell
uv run john doctor --load
uv run pytest -m local_model
uv run john fixture run --triage --db "$env:TEMP\pa-christmas-demo.db"
uv run john fixture run --triage --cancel --db "$env:TEMP\pa-christmas-demo.db"
```

These need the local Ollama model `pa-qwen3.5-4b:8k` and are serialized on one GPU.
