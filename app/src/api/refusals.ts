import type { Key, T } from "@/i18n"
import { lookup } from "@/lib/lookup"
import type { ApiError } from "./client"

/** Where a refusal came from: the approval routes say "Approve on the computer." for a `lan`
 * session, and a wrong code is an `invalid_input` only where a code was sent. */
export type RefusalContext = "approval" | "code" | "other"

const byReason: Record<string, Key> = {
  secret_shaped: "refCodeLike", // pragma: allowlist secret (the contract's reason name, not a secret)
  hourly_cap: "refHourly",
  interface_cap: "refInterface",
  queue_full: "refQueue",
  session_rate: "refSessionRate",
  code_rate: "refCodeRate",
  too_many_codes: "refTooManyCodes",
  already_decided: "refAlreadyDecided",
  hash_mismatch: "refHashMismatch",
  superseded_or_decided: "refSuperseded",
  recovery_hold: "refRecovery",
  tap_item: "refTapItem",
  // Set by the client for a paired phone's refused signature (see `api()`), not sent by the server.
  signature: "refSignature",
}

const byCategory: Record<string, Key> = {
  approval_expired: "refExpired",
  stale_revision: "refStale",
  ambiguous: "refAmbiguous",
  source_unavailable: "refUnavailable",
  rate_limited: "refRateGeneral",
}

/**
 * The line for a refusal, chosen from `error.category` and `error.reason` and never from the
 * status or the server's message (the contract). An unknown reason gets the general line.
 */
export function refusalKey(error: ApiError, context: RefusalContext = "other"): Key {
  if (error.reason === "lan_read_only") return context === "approval" ? "refLanApproval" : "refLan"
  const reason = lookup(byReason, error.reason)
  if (reason) return reason
  if (error.category === "invalid_input") return context === "code" ? "refWrongCode" : "refInvalid"
  return lookup(byCategory, error.category) ?? "refGeneral"
}

export function refusalText(t: T, error: ApiError, context: RefusalContext = "other"): string {
  return t(refusalKey(error, context))
}
