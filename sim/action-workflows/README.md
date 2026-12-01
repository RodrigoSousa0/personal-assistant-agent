# Action-workflow evaluation families (AD-35 section 7, D7.6e)

Synthetic only: no owner data, names or numbers. Six families: find a message, find free time, move
an event, add a study block after an event, create a task from a request, flight offers through
`use`. Each runs first with no workflow (the plain tool loop) and then with its workflow active.

| File | Read by | Holds |
|---|---|---|
| `manifest.json` | the run process | the synthetic request, the typed result and, for the offline `ScriptedRunner`, the script of each mode |
| `expected.json` | the scorer only | the tools and typed result a correct run has, and the workflow the nth run must choose |

```powershell
uv run john workflows eval run --scripted --out runs.json     # process 1: never reads expected.json
uv run john workflows eval score runs.json                    # process 2: never runs a model
```

The numbers in `manifest.json` are fixtures that make the harness testable offline. They are not
measurements and prove nothing about AD-35 section 7. The real numbers come from the
orchestrator's run on `pa-qwen3.5-4b:8k` (first run against nth run, three runs each), through a
runner that answers `eval_families.Runner`.

This is a separate root from `sim/development`, which the frozen `john eval score` owns; the
scorer here refuses any path under a folder named `development`.
