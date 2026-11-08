"""Personal procedures (D7): strict import, owner-scoped catalog, pinning, selection, learning.

`context` is the read-only loading primitive (R1). `skillmd` parses a SKILL.md, `registry` owns
versions, the catalog head and episode pins, `selection` chooses and loads a procedure without a
model, `learning` queues coalesced reviews and runs the restricted generator, `validation` tests
a candidate with synthetic cases (no model) and `background` runs both in idle time. None of them
activates a version: that is the owner's tap.
Nothing here grants a capability or lets a model change the catalog.
"""
