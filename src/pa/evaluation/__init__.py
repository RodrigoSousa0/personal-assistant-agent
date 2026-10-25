"""Evaluation machinery: manifests, gold custody, harness, verifiers, metrics and reports.

Evaluation-only types live here, not in `pa.core`. Runtime code must never import this package:
the assistant has no path to gold, expected outcomes or evaluator tags (plan 15.1, H-17).
"""
