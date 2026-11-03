"""Personal procedures (D7): strict import, owner-scoped catalog, pinning, selection, learning.

`context` is the read-only loading primitive (R1). `skillmd` parses a SKILL.md, `registry` owns
versions, the catalog head and episode pins, `selection` chooses and loads a procedure without a
model, and `learning` queues coalesced reviews and runs the restricted generator.
Nothing here grants a capability or lets a model change the catalog.
"""
