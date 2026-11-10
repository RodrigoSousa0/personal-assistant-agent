# Synthetic demonstration and clean-checkout replay

Everything below runs offline, on CPU, in fixture mode, with scripted models and fake effects.
No account, network service, GPU or personal data is used. Each command needs a **new**
database file (an existing file is refused untouched); without `--db` a fresh temporary folder
is used.

## From a clean checkout

```powershell
git clone https://github.com/RodrigoSousa0/personal-assistant-agent.git
cd personal-assistant-agent
uv sync --locked
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit tests/policy tests/contract tests/recovery   # the fast suites, about 7 minutes
```

The whole offline suite (`uv run pytest`) has about 12,500 tests and takes about an hour on the
laptop. Run it before a session, not during one.

Then the demonstrations, in the order of the shared capability spine:

| Command | Shows | Report line |
|---|---|---|
| `uv run john fixture run` | synthetic chat → durable events, window and triage job (no model) | IDs only |
| `uv run john fixture d4` | source → validated facts → obligation; replay without inference; correction; stale-edit rejection; schedule repair; mixed/sole-support erasure | `D4_DEMO {...}` |
| `uv run john fixture d5` | separate specialist with real in-process MCP reads; schedule and deadline preparations; correction and cancellation invalidation | `D5_DEMO {...}` |
| `uv run john fixture g1` | gate G1: one obligation despite a duplicate delivery, a next step prepared without an owner request (the replay script triggers it; no scheduler exists yet), owner notice through the effects gateway with receipt and echo suppression, one reminder, cancellation, owner correction | `G1_DEMO {...}` |
| `uv run john fixture g2` | gate G2: changed meeting → exact calendar proposal → owner `/approve` with action ID, payload hash and nonce → fake calendar move, readback receipt → meeting closed on that receipt; study deadline notified and honestly open | `G2_DEMO {...}` |

Each command exits non-zero and prints a typed failure if any of its checks fails. The
`d4`, `d5`, `g1` and `g2` demonstrations need a new database file; `fixture run` is idempotent
and accepts an existing one. In `g1` the reminder is already delivered before cancellation, so
its "nothing sent after cancellation" check cannot fail there; reminder retirement is covered by
the obligation-service tests. The JSON
reports contain IDs, states and counts, never message bodies.

## Talking points for the defence (plan 13.4)

1. A source reports a moved meeting (`g2`): the repair is computed by code, not the model.
2. Current availability and the deadline change the proposal (`d5`; the D7 persona tests show
   different evidenced preferences giving different repaired slots). The `g2` replay uses one
   fixed scenario and does not itself show a fact changing a proposal.
3. The exact approved change is read back; the assignment stays open (`g2`).
4. One correction or restart and its evidence (`d4` correction, `g1` owner correction,
   startup recovery in `g1`/`g2`).

Label everything as **fixture replay**: the owner channel and calendar are in-memory fakes, the
"owner" approval in `g2` is the replay reading the request it just rendered, and the models are
scripted. Real-model and live-source evidence are separate (see `docs/delivery/status.md`).

## Before a live session on the laptop

Checked in the code on 10 November 2026; the fixture replays above are the fallback if any of
these fails on the day.

- **Warm the model first.** Run `uv run john doctor --load` just before. Ollama unloads an idle
  model after five minutes by default, and a chat call waits at most 60 s, so the first question
  after a pause can end as "cannot reach the language model". Setting `OLLAMA_KEEP_ALIVE=-1` in
  the environment that starts Ollama keeps it loaded.
- **Pick the language.** The terminal answers its fixed lines and buttons in the language of the
  computer's locale. To show English on a computer set to another language, start the terminal
  with `$env:LANG = "en_US.UTF-8"`.
- **Expect minutes, not seconds, from a new message to a notice.** WhatsApp is read every 60 s
  (`PA_RUN_WHATSAPP_INTERVAL_S`), Gmail every 300 s, a conversation window closes after 60 s
  of quiet, and the outbox ticks every 30 s (`PA_RUN_OUTBOX_TICK_S`). Rehearse with the real
  timings or lower the two settings for the session.
- **Mind the question cap.** The assistant answers 20 questions per rolling hour
  (`PA_ASK_RATE_PER_HOUR`); a rehearsal just before counts.
- **If the model server fails mid-session,** `john status` shows `triage: failing (model
  unavailable ...)`; restart Ollama and the waiting windows are read on the next look.

## Model-backed replays (Rodrigo's laptop only)

```powershell
uv run john doctor --load
uv run pytest -m local_model
uv run john fixture run --triage --db "$env:TEMP\pa-christmas-demo.db"
uv run john fixture run --triage --cancel --db "$env:TEMP\pa-christmas-demo.db"
```

These need the local Ollama model `pa-qwen3.5-4b:8k` and are serialized on one GPU.
