---
name: task-slot-preparation
version: 1
family: task-slot-preparation
description: Prepare a source-backed study or task slot before a dated deadline for the owner.
preconditions: obligation_kind=deadline; tentative=false
stop: no legal slot exists | the deadline is missing
---
# Prepare a task slot

Read the deadline and the owner's calendar for the days before it.
Propose the earliest legal slot that finishes before the deadline.
Ask the owner before any calendar change; never change one without approval.
