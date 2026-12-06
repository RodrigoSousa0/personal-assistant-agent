import type { TaskKind, TaskState } from "@/api/types"
import type { Key, T } from "@/i18n"

// Task states and kinds in the owner's words, shared by the sidebar, the lists and the detail.

const stateKeys: Record<TaskState, Key> = {
  proposed: "stateProposed",
  active: "stateActive",
  waiting_user: "stateWaitingUser",
  waiting_external: "stateWaitingExternal",
  blocked: "stateBlocked",
  closed: "stateClosed",
  cancelled: "stateCancelled",
}

const kindKeys: Record<TaskKind, Key> = {
  travel: "kindTravel",
  bill: "kindBill",
  deadline: "kindDeadline",
  meeting: "kindMeeting",
  other: "kindOther",
}

/** A skill's slug in words ("trip-preps" reads "Trip preps"): the server sends only the slug. */
export function skillName(slug: string): string {
  const words = slug.replace(/[-_]+/g, " ").trim()
  return words === "" ? slug : words.charAt(0).toLocaleUpperCase() + words.slice(1)
}

export function stateLabel(t: T, state: string): string {
  const key = stateKeys[state as TaskState]
  return key ? t(key) : state.replaceAll("_", " ")
}

export function kindLabel(t: T, kind: string): string {
  const key = kindKeys[kind as TaskKind]
  return key ? t(key) : t("kindOther")
}
