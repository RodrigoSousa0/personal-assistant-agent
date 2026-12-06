import type { Activity, AgentRun, TaskDetail } from "@/api/types"
import type { Key, T } from "@/i18n"
import { zonedDate } from "./dayTime"

// The visible proof (APP-5): what you approved is what ran, what a reply cost, what happened to a
// task, and that nothing left this computer. Plain functions of the API's fields, so tests pin them.

/** The first six characters of a payload hash or digest ("sha256:ab12cd…" → "ab12cd"). */
export function fingerprint(hash: string): string {
  const hex = hash.includes(":") ? hash.slice(hash.indexOf(":") + 1) : hash
  return hex.slice(0, 6)
}

/**
 * Where John ran: "on Claude", or the owner's computer, which is "this computer" on the PC and
 * "your computer" on a paired phone (a `lan` session), where "this" would name the phone.
 */
export function whereRan(t: T, provider: "local" | "anthropic", lan = false): string {
  if (provider === "anthropic") return t("onClaude")
  return lan ? t("onYourComputer") : t("onComputer")
}

/** "3 of 8 steps · 14 s · on this computer", under a finished reply. */
export function budgetLine(t: T, activity: Activity, provider: "local" | "anthropic" | null | undefined, lan = false): string {
  const parts: string[] = []
  if (activity.calls_used !== null && activity.calls_cap !== null) {
    parts.push(t("steps", { used: activity.calls_used, cap: activity.calls_cap }))
  }
  if (activity.seconds !== null) parts.push(t("seconds", { n: Math.round(activity.seconds) }))
  if (provider) parts.push(whereRan(t, provider, lan))
  return parts.join(" · ")
}

/** Today's runs in the owner's zone, and how many of them ran on the hosted model. */
export function runsToday(runs: AgentRun[], now: Date, zone: string): { runs: number; hosted: number } {
  const day = zonedDate(now, zone)
  const today = runs.filter((run) => !Number.isNaN(new Date(run.started_at).getTime()) && zonedDate(new Date(run.started_at), zone) === day)
  return { runs: today.length, hosted: today.filter((run) => run.provider === "anthropic").length }
}

export type StoryEntry =
  | { kind: "noticed"; at: string; source: string; dropped: boolean; quote: string | null }
  | { kind: "history"; at: string; reason: string; state: string }
  | { kind: "prepared"; at: string }
  | { kind: "action"; at: string; id: string; label: string; outcome: "confirmed" | "known_not_sent" | "unknown" | null; state: string; receipt: string | null; hash?: string }
  | { kind: "reminder"; at: string; state: "pending" | "done" | "cancelled" | "held" }

const ORDER: Record<StoryEntry["kind"], number> = { noticed: 0, history: 1, prepared: 2, action: 3, reminder: 4 }

/**
 * One dated list of what happened to a task, oldest first, from "Noticed in WhatsApp" to
 * "Verified": the evidence's read times, the history, the preparation, the actions and the
 * reminders. Same instant: the order above, so noticing comes before what followed from it.
 */
export function taskStory(detail: TaskDetail): StoryEntry[] {
  const entries: StoryEntry[] = [
    ...detail.evidence.map((e): StoryEntry => ({ kind: "noticed", at: e.read_at, source: e.source, dropped: e.dropped, quote: e.quote })),
    ...detail.history.map((h): StoryEntry => ({ kind: "history", at: h.at, reason: h.reason, state: h.state })),
    ...(detail.preparation ? [{ kind: "prepared", at: detail.preparation.at } as StoryEntry] : []),
    ...detail.actions.map((a): StoryEntry => ({ kind: "action", at: a.at, id: a.id, label: a.label, outcome: a.outcome, state: a.state, receipt: a.receipt, hash: a.payload_hash })),
    ...detail.reminders.map((r): StoryEntry => ({ kind: "reminder", at: r.at, state: r.state })),
  ]
  const time = (at: string) => {
    const ms = new Date(at).getTime()
    return Number.isNaN(ms) ? Number.POSITIVE_INFINITY : ms
  }
  return entries.sort((a, b) => time(a.at) - time(b.at) || ORDER[a.kind] - ORDER[b.kind])
}

export const reminderKeys: Record<"pending" | "done" | "cancelled" | "held", Key> = {
  pending: "reminderPending",
  done: "reminderDone",
  cancelled: "reminderCancelled",
  held: "reminderHeld",
}
