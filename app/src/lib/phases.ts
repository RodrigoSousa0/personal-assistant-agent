import type { Task, TaskDetail } from "@/api/types"
import type { Key } from "@/i18n"

// The five phases of John's follow-through, in order. A phase is lit only from data that proves it.

export const phaseKeys: Key[] = ["phaseNoticed", "phaseRemembered", "phasePrepared", "phaseActed", "phaseVerified"]

/** Contiguous: a phase is lit only when every earlier phase holds. */
function contiguous(raw: boolean[]): boolean[] {
  return raw.map((value, i) => raw.slice(0, i + 1).every(Boolean) && value)
}

/**
 * Which of the five phases John has data for, from a task's detail and nothing else: a phase with
 * no data stays empty, never guessed.
 */
export function phasesOn(detail: TaskDetail): boolean[] {
  // One rule with the row: only a confirmed outcome is "Acted" ("not sent" sent nothing, and
  // "unknown" proves nothing), and "Verified" needs the receipt that checked it.
  const acted = detail.actions.filter((a) => a.outcome === "confirmed")
  return contiguous([
    detail.evidence.length > 0 || detail.why.first_seen !== null,
    detail.history.length > 0,
    detail.preparation !== null,
    acted.length > 0,
    acted.some((a) => a.receipt !== null),
  ])
}

/**
 * The thin line of a task row, from the list fields alone (the app reads no detail per row): a task
 * on the list was noticed and is held in John's ledger (remembered); `prepared` is prepared. Acting and
 * verifying are only known from the detail's receipts, so a row never claims them.
 */
export function rowPhases(task: Pick<Task, "prepared">): boolean[] {
  return contiguous([true, true, task.prepared, false, false])
}
