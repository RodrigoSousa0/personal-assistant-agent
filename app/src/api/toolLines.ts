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
  sourceTest: (source: string): string => `/sources test ${name(source.trim().toLowerCase().replace(/\s+/g, "_"))}`,
  /** Bare, the router answers with the connections it could act on, one `/pause <id> · <name>` line each. */
  pauseChoices: (): string => "/pause",
  resumeChoices: (): string => "/resume",
  pause: (connection: string): string => (ID.test(connection) ? `/pause ${connection}` : bad()),
  resume: (connection: string): string => (ID.test(connection) ? `/resume ${connection}` : bad()),
  senders: (): string => "/sources senders",
  senderExclude: (sender: string): string => `/sources exclude-sender ${token(sender, 300)}`,
  senderInclude: (sender: string): string => `/sources include-sender ${token(sender, 300)}`,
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
