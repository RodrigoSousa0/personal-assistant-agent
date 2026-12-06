import type { DigestKind, MemoryFact, Relation, TaskKind, TaskState } from "@/api/types"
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

/** A fact as one line: "Trip destination: Lisbon". `day` turns a date-only value into words. */
export function factTitle(t: T, fact: MemoryFact, day: (value: string) => string = (v) => v): string {
  return `${predicateLabel(t, fact.predicate)}: ${fact.value === null ? t("hidden") : day(fact.value)}`
}

// The server's source labels are fixed English phrases built by code (pa/memory/source_labels.py),
// never source text: each known shape is said in the app's language, anything else as sent.
const turnKeys: Record<string, Key> = {
  "the app": "srcLabelTurnApp",
  "the terminal": "srcLabelTurnTerminal",
  Telegram: "srcLabelTurnTelegram",
}

export function sourceLabel(t: T, label: string): string {
  if (label === "a source that is gone") return t("srcLabelGone")
  const turn = /^your message in (.+)$/.exec(label)
  const key = turn ? turnKeys[turn[1] ?? ""] : undefined
  if (key) return t(key)
  const yours = /^your (.+) message$/.exec(label)
  if (yours) return t("srcLabelYours", { name: yours[1] ?? "" })
  const contact = /^a contact's (.+) message$/.exec(label)
  if (contact) return t("srcLabelContact", { name: contact[1] ?? "" })
  return label
}
