"""Personal procedures (D7): strict import, owner-scoped catalog, pinning, selection, learning.

`context` is the read-only loading primitive (R1). `skillmd` and `importer` bring an explicit
file in as an inactive blueprint, `registry` owns versions, the catalog head and episode pins,
`selection` chooses and loads a procedure without a model, `learning` queues coalesced reviews
and runs the restricted generator, and `validation` checks a candidate on synthetic cases.
Nothing here grants a capability or lets a model change the catalog.
"""
