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
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pytest
```

Then the demonstrations, in the order of the shared capability spine:

| Command | Shows | Report line |
|---|---|---|
| `uv run pa fixture run` | synthetic chat → durable events, window and triage job (no model) | IDs only |
| `uv run pa fixture d4` | source → validated facts → obligation; replay without inference; correction; stale-edit rejection; schedule repair; mixed/sole-support erasure | `D4_DEMO {...}` |
| `uv run pa fixture d5` | separate specialist with real in-process MCP reads; schedule and deadline preparations; correction and cancellation invalidation | `D5_DEMO {...}` |
| `uv run pa fixture g1` | gate G1: one obligation despite a duplicate delivery, unprompted next step, owner notice through the effects gateway with receipt and echo suppression, one reminder, cancellation, owner correction | `G1_DEMO {...}` |
| `uv run pa fixture g2` | gate G2: changed meeting → exact calendar proposal → owner `/approve` with action ID, payload hash and nonce → fake calendar move, readback receipt → meeting closed on that receipt; study deadline notified and honestly open | `G2_DEMO {...}` |

Each command exits non-zero and prints a typed failure if any of its checks fails. The JSON
reports contain IDs, states and counts, never message bodies.

## Talking points for the defence (plan 13.4)

1. A source reports a moved meeting (`g2`): the repair is computed by code, not the model.
2. Current availability and the deadline change the proposal (`d5`, `g2`).
3. The exact approved change is read back; the assignment stays open (`g2`).
4. One correction or restart and its evidence (`d4` correction, `g1` owner correction,
   startup recovery in `g1`/`g2`).

Label everything as **fixture replay**: the owner channel and calendar are in-memory fakes, the
"owner" approval in `g2` is the replay reading the request it just rendered, and the models are
scripted. Real-model and live-source evidence are separate (see `docs/delivery/status.md`).

## Model-backed replays (Rodrigo's laptop only)

```powershell
uv run pa doctor --load
uv run pytest -m local_model
uv run pa fixture run --triage --db "$env:TEMP\pa-christmas-demo.db"
uv run pa fixture run --triage --cancel --db "$env:TEMP\pa-christmas-demo.db"
```

These need the local Ollama model `pa-qwen3.5-4b:8k` and are serialized on one GPU.
