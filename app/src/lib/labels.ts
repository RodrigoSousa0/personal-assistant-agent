import type { DigestKind, Relation, TaskKind, TaskState } from "@/api/types"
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

// Memory enums in the owner's words: the server sends stored values, never wording.

const digestKindKeys: Record<DigestKind, Key> = {
  person: "digestPerson",
  preference: "digestPreference",
  plan: "digestPlan",
  owner_fact: "digestOwnerFact",
}

const relationKeys: Record<Relation, Key> = {
  family: "relFamily",
  partner: "relPartner",
  friend: "relFriend",
  colleague: "relColleague",
  client: "relClient",
  neighbour: "relNeighbour",
  other: "relOther",
}

const predicateKeys: Record<string, Key> = {
  location: "predLocation",
  destination: "predDestination",
  "preference.travel.max_price": "predMaxPrice",
  "preference.travel.max_stops": "predMaxStops",
  "preference.travel.departure_airport": "predDepartureAirport",
  "obligation.travel.destination": "predTripDestination",
  "obligation.travel.origin": "predTripOrigin",
  "deadline.due": "predDue",
  "project.membership": "predMember",
}

export function digestKindLabel(t: T, kind: string): string {
  const key = digestKindKeys[kind as DigestKind]
  return key ? t(key) : kind.replaceAll("_", " ")
}

export function relationLabel(t: T, relation: string): string {
  const key = relationKeys[relation as Relation]
  return key ? t(key) : relation.replaceAll("_", " ")
}

/** A fact's predicate in words: a known one by name, a family by its prefix, any other by its last
 * part ("style.greeting" reads "Greeting"). */
export function predicateLabel(t: T, predicate: string): string {
  const key = predicateKeys[predicate]
  if (key) return t(key)
  if (/^obligation\.[a-z]+\.when$/.test(predicate)) return t("predTaskWhen")
  if (predicate.startsWith("calendar.")) return t("predCalendar")
  return skillName(predicate.split(".").at(-1) ?? predicate)
}
