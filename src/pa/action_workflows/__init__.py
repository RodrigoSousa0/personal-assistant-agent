"""Learned action workflows (AD-35): the store, the runner's types and the call-site hooks.

The records are in `pa.core.action_workflows`. This package holds what operates on them, split so
that three later slices fill disjoint modules without editing each other's: trace and draft (D7.6b:
`trace_hooks.py`, `draft.py`), run and check (D7.6c: `runner.py` body, `check.py`, `chat_hooks.py`,
`lifecycle.py`, `offers.py`) and upkeep (D7.6e: `upkeep.py`). `hooks.py` is the one fixed set of
call sites the chat path and the supervisor use; it only delegates and is not edited again.

Nothing here imports a browser, a shell, a network client or `pa.connectors`, and no module but
`chat_tool.py` registers a tool (`tests/policy/test_action_workflow_boundaries.py`).
"""
