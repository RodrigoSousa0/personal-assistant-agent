"""The payloads of the two held items an action workflow can produce (AD-35 section 11.1).

An Undo of a workflow that switched itself on (`skill_undo`, a tap) and an offer to switch on a
`changes` workflow (`workflow_on`, the typed one-use code). Each is bound to the exact version and
hash the owner was shown; `digest()` is what the desk compares, so a payload cannot be swapped.
"""

from __future__ import annotations

from dataclasses import dataclass

from pa.core.action_workflows import EffectClass
from pa.core.canonical import payload_hash


@dataclass(frozen=True, slots=True)
class ActionWorkflowUndo:
    workflow_id: str
    version: int
    content_hash: str

    @property
    def subject(self) -> str:
        return f"awf:{self.workflow_id}"

    def digest(self) -> str:
        return payload_hash(
            {
                "kind": "action_workflow_undo",
                "workflow_id": self.workflow_id,
                "version": self.version,
                "content_hash": self.content_hash,
            }
        )


@dataclass(frozen=True, slots=True)
class ActionWorkflowOffer:
    workflow_id: str
    version: int
    content_hash: str
    effect_class: EffectClass

    @property
    def subject(self) -> str:
        return f"awf:{self.workflow_id}"

    def digest(self) -> str:
        return payload_hash(
            {
                "kind": "action_workflow_offer",
                "workflow_id": self.workflow_id,
                "version": self.version,
                "content_hash": self.content_hash,
                "effect_class": self.effect_class,
            }
        )
