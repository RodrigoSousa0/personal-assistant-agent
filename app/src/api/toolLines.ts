import { ApiError } from "./client"

// APP-7a: the command lines of the Tools screen and the Sources controls. They are the lines the
// shared router already accepts (owner_router.py: _SKILLS_GRAMMAR, _WORKFLOWS_GRAMMAR,
// _SITES_GRAMMAR, the tools grammar), sent through the same chat route as `harness.command`. Each
// argument is one token with the router's own character set, so a line the router would read as
// something else is refused here, before any request.

const NAME = /^[A-Za-z0-9_.-]{1,64}$/
const ID = /^[A-Za-z0-9_.-]{1,128}$/

function bad(): never {
  throw new ApiError(0, "invalid_input", "")
}

const TESTABLE_SOURCES: ReadonlySet<string> = new Set(["gmail", "mail", "calendar", "google_calendar", "whatsapp"])

function name(value: string): string {
  const word = value.trim()
  return NAME.test(word) ? word : bad()
}

// Python's \S also treats U+0085 and U+001C-U+001F as white space; so must a token here.
const SPACE = /[\s\u0085\u001c-\u001f]/

function token(value: string, max: number): string {
  const word = value.trim()
  return word.length >= 1 && word.length <= max && !SPACE.test(word) ? word : bad()
}

// The router's `_TASK_REF` (the `#` is optional) and `_FREE_TEXT`: one line, no line break of any kind.
const TASK = /^#?[A-Za-z0-9_.-]{1,128}$/
const BREAKS = /[\r\n\u2028\u2029\u0085]/

function task(value: string): string {
  return TASK.test(value) ? value : bad()
}

/** The owner's own words: one line (a line break is refused, never collapsed), at most 1,000 characters. */
function words(value: string): string {
  const line = value.trim()
  return line.length >= 1 && line.length <= 1000 && !BREAKS.test(line) ? line : bad()
}

/** The line, or null when an argument is not one the router would accept (the control stays off). */
export function tryLine(build: () => string): string | null {
  try {
    return build()
  } catch {
    return null
  }
}

export const toolLine = {
  skillEnable: (skill: string): string => `/skills enable ${name(skill)}`,
  skillDisable: (skill: string): string => `/skills disable ${name(skill)}`,
  skillsLearning: (on: boolean): string => `/skills learning ${on ? "on" : "off"}`,

  workflows: (all = false): string => (all ? "/workflows all" : "/workflows"),
  workflow: (verb: "on" | "off" | "pin" | "delete", workflow: string): string =>
    `/workflows ${verb} ${name(workflow)}`,

  sites: (): string => "/sites",
  /** Prefixes are paths, each starting with `/`, separated by spaces (at most 7). */
  siteAdd: (url: string, prefixes = ""): string => {
    const list = prefixes.trim() === "" ? [] : prefixes.trim().split(/ +/)
    if (list.length > 7 || list.some((p) => !p.startsWith("/") || p.length > 200 || SPACE.test(p))) bad()
    return ["/sites add", token(url, 2048), ...list].join(" ")
  },
  siteRemove: (host: string): string => `/sites remove ${token(host, 253)}`,
  siteRefreshAll: (): string => "/sites refresh",
  siteRefresh: (host: string): string => `/sites refresh ${token(host, 253)}`,

  mcp: (): string => "/mcp",
  mcpShow: (server: string): string => `/mcp ${name(server)}`,
  mcpDisable: (server: string, tool: string): string => `/mcp disable ${name(server)} ${name(tool)}`,
  mcpOff: (server: string): string => `/mcp off ${name(server)}`,

  /** The source key the router names: `gmail`, `google_calendar`, `whatsapp`. */
  sourceTest: (source: string): string => {
    const key = source.trim().toLowerCase().replace(/\s+/g, "_")
    // The server's `/sources test` reads only these accounts; Telegram and watched sites are
    // refused there (sites are checked with "Check now" under Setup > Sites).
    return TESTABLE_SOURCES.has(key) ? `/sources test ${name(key)}` : bad()
  },
  /** Bare, the router answers with the connections it could act on, one `/pause <id> · <name>` line each. */
  pauseChoices: (): string => "/pause",
  resumeChoices: (): string => "/resume",
  pause: (connection: string): string => (ID.test(connection) ? `/pause ${connection}` : bad()),
  resume: (connection: string): string => (ID.test(connection) ? `/resume ${connection}` : bad()),
  senders: (): string => "/sources senders",
  senderExclude: (sender: string): string => `/sources exclude-sender ${token(sender, 300)}`,
  senderInclude: (sender: string): string => `/sources include-sender ${token(sender, 300)}`,

  // The owner's edits of a task (AD-37); the words after the ID are read by the router's resolver.
  due: (id: string, when: string): string => `/due ${task(id)} ${words(when)}`,
  rename: (id: string, title: string): string => `/rename ${task(id)} ${words(title)}`,
  remind: (id: string, when: string): string => `/remind ${task(id)} ${words(when)}`,
  /** Without a time the task waits with no date. */
  wait: (id: string, when = ""): string => (when.trim() === "" ? `/wait ${task(id)}` : `/wait ${task(id)} until ${words(when)}`),
  /** The router takes a task here only as `#handle` or `obl_...`. */
  resumeTask: (id: string): string => (/^(#[A-Za-z0-9_.-]{1,128}|obl_[A-Za-z0-9_.-]{0,124})$/.test(id) ? `/resume ${id}` : bad()),
  stepMark: (id: string, number: string, action: "done" | "skip"): string =>
    /^[0-9]{1,2}$/.test(number.trim()) ? `/step ${task(id)} ${number.trim()} ${action}` : bad(),
  stepAdd: (id: string, text: string): string => `/step ${task(id)} add ${words(text)}`,
  plan: (id: string): string => `/plan ${task(id)}`,

  // The chat (owner_router.py `_CONVERSATION_GRAMMAR`, `_GRAMMAR`, `_HELP`).
  stop: (): string => "/stop",
  newChat: (): string => "/new",
  correct: (text: string): string => `/correct ${words(text)}`,
  help: (): string => "/help",
} as const

/** One line of the router's bare `/pause` or `/resume` answer: a connection the owner may pick. */
export function connectionChoices(reply: string | null, verb: "pause" | "resume"): { id: string; label: string }[] {
  const line = new RegExp(`^/${verb} ([A-Za-z0-9_.-]{1,128}) \\u00b7 (.+)$`)
  const found: { id: string; label: string }[] = []
  for (const text of (reply ?? "").split("\n")) {
    const match = line.exec(text.trim())
    if (match?.[1] && match[2]) found.push({ id: match[1], label: match[2] })
  }
  return found
}

export interface WorkflowRow {
  name: string
  effect: "reads" | "changes"
  /** The router's state word: active, checked, draft, off, stale or archived. */
  state: string
  pinned: boolean
  uses: number
  needsConfirmation: boolean
}

const WORKFLOW_STATES = ["active", "checked", "draft", "off", "stale", "archived"]

/**
 * The rows of the router's `/workflows` list. The router writes each as two spaces, then
 * `name · reads|changes · state [· pinned] · last used X · N uses [...]` (code-written, from closed
 * words); any line that does not have that shape is skipped, so no owner or model text is read as
 * structure. An empty result means the reply was not recognised and the caller keeps the text.
 */
export function parseWorkflowRows(reply: string | null): WorkflowRow[] {
  const rows: WorkflowRow[] = []
  for (const text of (reply ?? "").split("\n")) {
    if (!text.startsWith("  ") || text.startsWith("   ")) continue
    const parts = text.trim().split(" \u00b7 ")
    const [rowName, effect, state] = parts
    const uses = parts.find((p) => /^\d+ uses?$/.test(p))
    if (!rowName || !NAME.test(rowName) || (effect !== "reads" && effect !== "changes")) continue
    if (state === undefined || !WORKFLOW_STATES.includes(state) || uses === undefined) continue
    rows.push({
      name: rowName,
      effect,
      state,
      pinned: parts.includes("pinned"),
      uses: Number.parseInt(uses, 10),
      needsConfirmation: parts.includes("needs your confirmation"),
    })
  }
  return rows
}
