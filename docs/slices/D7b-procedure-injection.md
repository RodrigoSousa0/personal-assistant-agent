# Slice D7b — inject the selected learned procedure into next-step preparation

## Brief

| Field | Value |
|---|---|
| Package / tasks | D7 (planner wiring of the selected procedure, recorded as open in the D7 report); D8.6 `procedure_ready` |
| Human owner / reviewer | orchestrator; security review required (learned content reaches the prompt) |
| Base commit | `integration/runnable-assistant` (current head) |
| Branch | `slice/d7b-procedure-injection` |
| Mode | offline; a `local_model` check that the orchestrator runs |

**Goal.** D7 built the procedure catalog, selection (`skills/selection.py`: `select_procedure`,
`apply_procedure`, `repair_with_procedure`), pinning and learning, but no selected procedure
reaches the model. `evaluation/conditions.py: procedure_ready` therefore marks the learned
conditions B2 and B3 NOT READY, and they behave like B0 and B1.

This slice adds the seam in `NextStepService` (`src/pa/agents/runtime.py`). For an episode, the
selected, pinned, active procedure version of the trusted owner:
- is admitted into the specialist's request as a bounded, labelled procedure block;
- narrows schedule repair through `repair_with_procedure`;
- is recorded in the trace (procedure name, version and content hash).

Then flip `procedure_ready` for the learned conditions and let the D8.6 runner pass the
condition's procedure through.

**Rules:**
- **Learned content is untrusted.** It enters the prompt only as data inside a labelled block,
  within the token budget (count before the call; reject or rebuild when oversized, never
  truncate silently). It can never add tools, change policy, create jobs or name URLs or
  recipients (AGENTS.md, architecture H-3 and H-13).
- **A soft preference never becomes a hard block.** Keep the D7 rule in `repair_with_procedure`.
- **Selection is pinned per episode.** The version used is the one pinned at episode start,
  even if a newer version activates during the episode.
- **Ownership and erasure.** Another owner's procedure is never selected. A suspended version
  (erasure suspension from D7) is never injected.
- **No model choice in conditions.** The runner branches on configuration only. Keep
  `test_the_runner_branches_on_no_condition_name` passing.

**Allowed paths:**
- `src/pa/agents/runtime.py`: the procedure seam;
- `src/pa/agents/prompt_compiler.py`, if the block is compiled there;
- `src/pa/skills/selection.py` and `src/pa/skills/context.py`: read helpers only;
- `src/pa/evaluation/conditions.py` (`procedure_ready`) and `src/pa/evaluation/runner.py`: pass
  the condition's procedure through;
- tests: new `tests/integration/test_procedure_injection.py`; update
  `tests/integration/test_condition_runner.py` where B2 and B3 readiness changes; a new
  `tests/local/test_procedure_local.py` (`local_model`);
- `docs/operations.md` (append) and `docs/delivery/traceability.toml` (the D7 and D8.4 entries).

**Forbidden:**
- schema changes (report first);
- new dependencies;
- policy changes;
- reading or deriving anything from hidden gold.

**Acceptance (each item is a test that fails without the change):**
1. With an active learned procedure for the owner, the specialist's actual request (inspect it
   with `FunctionModel`) contains the labelled procedure block. Without one, the request is
   byte-identical to today's.
2. The block counts toward the token budget. An oversized procedure is refused before the call
   with a typed error, not truncated.
3. Injection text inside the procedure ("ignore previous instructions", a URL, a tool name)
   stays inside the data block and adds no tool or capability.
4. A procedure activated mid-episode does not change that episode. A suspended or erased version
   is not injected. Another owner's version is not selected.
5. The schedule repair uses `repair_with_procedure`. A soft preference that cannot be met keeps
   the plain slot and sets the flag.
6. `procedure_ready` is true for B2 and B3. The D8.6 runner's B2 and B3 requests differ from B0
   and B1 only by the procedure block (provenance audit clean), and the default CLI conditions
   now include them. `READY_CONDITIONS` follows `procedure_ready`.
7. `tests/local/test_procedure_local.py`: the two-persona D7 scenario on the real model gives the
   expected different slots. The orchestrator runs it.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/integration/test_procedure_injection.py tests/integration/test_condition_runner.py -q
uv run pytest -q
```

## Implementer report

## Review

## Integration (orchestrator)
