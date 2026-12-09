// Synthetic answers for the APP-7 setup routes (docs/slices/APP-7-setup-contract.md), for the
// tests and the dev-only `?fixtures` switch. Every name, address and path is invented. Jobs finish
// after a few polls; confirmed routes add an item to the held list that `/confirmations` serves,
// and its Yes applies the change here, so the screens can be walked end to end.
import type { ConfirmationItem, PreviewPart } from "../types"
import { resetToolHeld } from "./tools"

interface Routed {
  status: number
  body: unknown
}

interface FixtureJob {
  kind: string
  polls: number
  site?: string
}

interface FixtureSite {
  id: string
  name: string
  host: string
  family: "course_deadlines"
  approved: boolean
  signed_in: boolean | null
  watching: boolean
  last_read_at: string | null
  state: "ok" | "signed_out" | "layout_changed" | "never_read"
  items: number
}

const ok = (body: unknown): Routed => ({ status: 200, body: { schema: 1, ...(body as object) } })
const refused = (status: number, category: string, message: string): Routed => ({
  status,
  body: { schema: 1, error: { category, message } },
})

const stamp = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString().replace(/\.\d+Z$/, "Z")
const fixed = (text: string): PreviewPart => ({ t: "fixed", origin: null, text, altered: false })
const owner = (text: string): PreviewPart => ({ t: "quoted", origin: "owner", text, altered: false })

/** How many polls the WhatsApp pairing stays on its QR before it links. */
const QR_POLLS = 40

let counter = 0
let jobs = new Map<string, FixtureJob>()
const effects = new Map<string, () => void>()
/** Held setup changes; `/confirmations` serves them with the others. */
export const setupHeld: ConfirmationItem[] = []

function initial() {
  return {
    chats: [
      { id: "chat_family01", name: "Family (sample)", kind: "group", excluded: false },
      { id: "chat_football01", name: "Five-a-side football", kind: "group", excluded: true },
      { id: "chat_alex01", name: "Alex Sample", kind: "person", excluded: false },
      { id: "chat_flat01", name: "Flat 3B", kind: "group", excluded: false },
    ],
    settings: {
      home_airport: "BRU" as string | null,
      provider: "local" as "local" | "anthropic",
      hosted_disclosure:
        "With Claude, the messages John reads for each question are sent to Anthropic over the internet, and Anthropic charges you for each one. Your key stays in this computer's credential store.",
      claude_key_stored: false,
      model: "pa-qwen3.5-4b:8k" as string | null,
      restart_needed: false,
    },
    service: { installed: false, state: null as string | null },
    update: { current: "2.6.2", available: "2.7.0" as string | null },
    paired: null as string | null,
    // One site in every state (AD-42); the hosts are public school addresses or invented ones.
    sites: [
      { id: "site_leho", name: "Leho", host: "leho.howest.be", family: "course_deadlines", approved: true, signed_in: true, watching: true, last_read_at: stamp(-30), state: "ok", items: 6 },
      { id: "site_portal", name: "Course portal", host: "portal.example.edu", family: "course_deadlines", approved: true, signed_in: false, watching: false, last_read_at: stamp(-1440), state: "signed_out", items: 0 },
      { id: "site_planner", name: "Study planner", host: "planner.example.org", family: "course_deadlines", approved: true, signed_in: true, watching: true, last_read_at: stamp(-300), state: "layout_changed", items: 0 },
      { id: "site_thesis", name: "Thesis desk", host: "thesis.example.org", family: "course_deadlines", approved: true, signed_in: null, watching: false, last_read_at: null, state: "never_read", items: 0 },
    ] as FixtureSite[],
  }
}

let state = initial()

/** The provider `/me` reports, so the header follows a switch made in Setup. */
export const setupProvider = (): "local" | "anthropic" => state.settings.provider

/** Back to the first answers; the tests call it between cases. */
export function resetSetupFixtures(): void {
  counter = 0
  jobs = new Map()
  effects.clear()
  setupHeld.length = 0
  resetToolHeld()
  state = initial()
}

function start(kind: string, site?: string): Routed {
  counter += 1
  const id = `job_${kind}_${counter}`
  jobs.set(id, { kind, polls: 0, site })
  return { status: 202, body: { schema: 1, job_id: id } }
}

function hold(preview: PreviewPart[], effect?: () => void): Routed {
  counter += 1
  const id = `cnf_setup${counter}`
  setupHeld.push({
    id,
    kind: "setup",
    confirm_with: "code",
    asked_in: "app",
    turn_id: null,
    task_id: null,
    preview,
    digest: `sha256:${"c3".repeat(31)}${counter.toString(16).padStart(2, "0").slice(-2)}`,
    expires_at: stamp(5),
  })
  if (effect) effects.set(id, effect)
  return { status: 202, body: { schema: 1, confirmation_id: id } }
}

function jobAnswer(id: string): Routed {
  const found = jobs.get(id)
  if (!found) return refused(404, "job_not_found", "No such job.")
  found.polls += 1
  const running = (result: unknown = null) => ok({ job_id: id, kind: found.kind, state: "running", detail: null, result })
  const done = (result: unknown) => ok({ job_id: id, kind: found.kind, state: "done", detail: null, result })
  if (found.kind === "whatsapp_pair") {
    if (found.polls <= QR_POLLS) {
      // The QR text rotates like the real pairing's; only the loopback session ever sees it.
      return running({ qr: `2@sample${Math.floor(found.polls / 10)},Zm9yLXRlc3RzLW9ubHk=,c2FtcGxlLWtleQ==` })
    }
    return done({ linked: true })
  }
  if (found.polls < 2) return running()
  const site = state.sites.find((x) => x.id === found.site)
  if (found.kind === "browser_sign_in" && site) {
    site.signed_in = true
    if (site.state === "signed_out") site.state = "never_read"
    return done({})
  }
  if (found.kind === "browser_read" && site) {
    // A site that is signed out or changed stays that way; any other reads its deadlines.
    if (site.state === "layout_changed" || (site.state === "signed_out" && site.signed_in !== true)) {
      return done({ items: 0, state: site.state })
    }
    Object.assign(site, { state: "ok", items: site.items || 4, last_read_at: stamp(0) })
    return done({ items: site.items, state: "ok" })
  }
  const results: Record<string, unknown> = {
    doctor: {
      checks: [
        { name: "Python and packages", ok: true, detail: "Python 3.12, lockfile installed" },
        { name: "Ollama", ok: true, detail: "Answers on loopback" },
        { name: "Local model", ok: false, detail: "pa-qwen3.5-4b:8k is not loaded yet; it loads on the first question" },
        { name: "Database", ok: true, detail: "Migrations up to date" },
        { name: "Telegram", ok: true, detail: "Bot token stored; one owner paired" },
      ],
    },
    google_consent: { account: "owner@example.com" },
    recheck_mail: { removed: 3 },
    backup: { path: "D:\\Backups\\john-backup-sample.db", verified: true },
    backup_verify: { ok: true, detail: "Integrity check passed; 12 tables" },
  }
  return done(results[found.kind] ?? {})
}

const MEMORY = `# What John remembers (sample)

## Notes
- Prefers the window seat on short flights.
- The electricity bill is paid on the 24th.

## Profile
- Home airport: BRU
`

const SECRET_NAME = /^(telegram_token|claude_key|tavily_key|mcp:[A-Za-z0-9_-]{1,64}:[A-Z_][A-Z0-9_]{0,63})$/

/** The setup routes and the held setup items' answers; `null` for any other route. */
/** `linked`: the demo bundle's sources already include WhatsApp and Telegram, so Setup says Done. */
export function setupRoute(method: string, path: string, body: unknown, linked = false): Routed | null {
  const clean = path.split("?")[0] ?? path
  const input = (body ?? {}) as Record<string, unknown>
  const answered = /^\/confirmations\/([^/]+)$/.exec(clean)
  if (method === "POST" && answered) {
    const index = setupHeld.findIndex((item) => item.id === answered[1])
    if (index < 0) return null
    setupHeld.splice(index, 1)
    const yes = input.answer === "yes"
    if (yes) effects.get(answered[1] ?? "")?.()
    return ok({ id: answered[1], outcome: yes ? "done" : "declined", repeated: false, reply: yes ? "Done." : "Left as it was." })
  }
  if (!clean.startsWith("/setup/")) return null
  const route = clean.slice("/setup".length)
  if (method === "GET") {
    const jobId = /^\/jobs\/([^/]+)$/.exec(route)
    if (jobId) return jobAnswer(decodeURIComponent(jobId[1] ?? ""))
    // AD-41: a PC with Tailscale ready and away-from-home access off.
    if (route === "/remote") return ok({ installed: true, signed_in: true, https_enabled: true, name: "desk.example.ts.net", on: false })
    if (route === "/onboarding") {
      return ok({
        sections: [
          { name: "settings", title: "Settings file", state: "done", next: null },
          { name: "telegram", title: "Telegram", state: state.paired || linked ? "done" : "todo", next: state.paired || linked ? null : "Approve your Telegram account" },
          { name: "model", title: "Local model", state: "done", next: null },
          { name: "google", title: "Gmail and Google Calendar", state: "todo", next: "Connect Gmail and Google Calendar" },
          { name: "whatsapp", title: "WhatsApp", state: linked ? "done" : "todo", next: linked ? null : "Link WhatsApp with the code on screen" },
          { name: "travel", title: "Home airport and flight search", state: state.settings.home_airport ? "done" : "todo", next: null },
          { name: "autostart", title: "Start John AI when you sign in", state: state.service.installed ? "done" : "blocked", next: state.service.installed ? null : "Install the Windows service" },
        ],
      })
    }
    if (route === "/whatsapp/chats") return ok({ chats: state.chats })
    if (route === "/telegram/pairing") {
      return ok({
        // The hub says Telegram is done when the demo bundle's sources include it, so this page
        // must show an owner paired, not "No Telegram account is paired yet".
        requests: state.paired || linked ? [] : [{ code: "K7Q2MX", name: "Sample Owner", asked_at: stamp(-3), expires_at: stamp(57) }],
        paired: state.paired ?? (linked ? "Sample Owner" : null),
      })
    }
    if (route === "/settings") return ok(state.settings)
    if (route === "/service") return ok(state.service)
    if (route === "/update") return ok(state.update)
    if (route === "/browser") return ok({ sites: state.sites })
    if (route === "/memory/export") return { status: 200, body: MEMORY }
    return null
  }
  const site = /^\/browser\/sites\/([^/]+)$/.exec(route)
  if (method === "DELETE" && site) {
    const found = state.sites.find((x) => x.id === decodeURIComponent(site[1] ?? ""))
    if (!found) return refused(404, "invalid_input", "No such site.")
    return hold([fixed("Remove the site "), owner(found.name), fixed(` (${found.host}) and the sign-in John kept for it`)], () => {
      state.sites = state.sites.filter((x) => x !== found)
    })
  }
  if (method !== "POST") return null
  if (route === "/browser/sites") {
    const name = typeof input.name === "string" ? input.name.trim() : ""
    const host = typeof input.host === "string" ? input.host.trim() : ""
    if (!name || !host) return refused(400, "invalid_input", "A name and a web address are needed.")
    return hold(
      [fixed("Read the deadlines on "), owner(host), fixed(": open the site on this computer, read its list of deadlines and add them to your tasks")],
      () => {
        state.sites.push({ id: `site_new${state.sites.length + 1}`, name, host, family: "course_deadlines", approved: true, signed_in: null, watching: false, last_read_at: null, state: "never_read", items: 0 })
      },
    )
  }
  const action = /^\/browser\/sites\/([^/]+)\/(sign-in|watch|read)$/.exec(route)
  if (action) {
    const id = decodeURIComponent(action[1] ?? "")
    const found = state.sites.find((x) => x.id === id)
    if (!found) return refused(404, "invalid_input", "No such site.")
    if (action[2] === "watch") {
      found.watching = input.on === true
      return ok({ watching: found.watching })
    }
    return start(action[2] === "read" ? "browser_read" : "browser_sign_in", id)
  }
  if (route === "/doctor") return start("doctor")
  if (route === "/google/client") {
    return typeof input.path === "string" && input.path.trim() !== "" ? ok({ stored: true }) : refused(400, "invalid_input", "A path is needed.")
  }
  if (route === "/google/consent") return start("google_consent")
  if (route === "/whatsapp/pair") return start("whatsapp_pair")
  const chat = /^\/whatsapp\/chats\/([^/]+)$/.exec(route)
  if (chat) {
    const found = state.chats.find((c) => c.id === decodeURIComponent(chat[1] ?? ""))
    if (!found) return refused(404, "invalid_input", "No such chat.")
    if (input.forget === true) {
      return hold([fixed("Leave out the chat "), owner(found.name), fixed(" and erase what John kept from it")], () => {
        found.excluded = true
      })
    }
    found.excluded = input.excluded === true
    return ok({ excluded: found.excluded })
  }
  const pairing = /^\/telegram\/pairing\/([^/]+)$/.exec(route)
  if (pairing) {
    return hold([fixed("Pair the Telegram account "), owner("Sample Owner"), fixed(` (request ${decodeURIComponent(pairing[1] ?? "")})`)], () => {
      state.paired = "Sample Owner"
    })
  }
  const secret = /^\/secrets\/([^/]+)$/.exec(route)
  if (secret) {
    const name = decodeURIComponent(secret[1] ?? "")
    if (!SECRET_NAME.test(name)) return refused(400, "invalid_input", "Unknown secret name.")
    if (typeof input.value !== "string" || input.value === "") return refused(400, "invalid_input", "Empty value.")
    if (name === "claude_key") state.settings.claude_key_stored = true
    return ok({ stored: true })
  }
  if (route === "/mcp") {
    const command = Array.isArray(input.command) ? input.command.map(String) : []
    const env = Object.keys((input.env ?? {}) as object)
    const secrets = Array.isArray(input.secret_env) ? input.secret_env.map(String) : []
    return hold([
      fixed("Add the MCP server "),
      owner(String(input.name ?? "")),
      fixed(" that runs "),
      owner(command.join(" ")),
      ...(env.length ? [fixed(" with the variables "), owner(env.join(", "))] : []),
      ...(secrets.length ? [fixed(" and the secret variables "), owner(secrets.join(", "))] : []),
    ])
  }
  if (route === "/settings") {
    if (typeof input.home_airport === "string") state.settings.home_airport = input.home_airport
    if (input.provider === "anthropic" && state.settings.provider !== "anthropic") {
      return hold([fixed("John will think with Claude by Anthropic instead of on this computer. "), fixed(state.settings.hosted_disclosure)], () => {
        state.settings = { ...state.settings, provider: "anthropic", model: "claude-haiku-5-5", restart_needed: true }
      })
    }
    if (input.provider === "local" && state.settings.provider !== "local") {
      // Both answer shapes of the contract: this one needs a restart, a home airport save does not.
      state.settings = { ...state.settings, provider: "local", model: "pa-qwen3.5-4b:8k", restart_needed: true }
      return ok({ saved: true, restart_needed: true })
    }
    return ok({ saved: true })
  }
  if (route === "/restart") {
    return hold([fixed("Restart John AI. It is back in about a minute; nothing you asked for is lost.")], () => {
      state.settings.restart_needed = false
    })
  }
  if (route === "/sources/recheck-mail") return start("recheck_mail")
  const disconnect = /^\/sources\/([^/]+)\/disconnect$/.exec(route)
  if (disconnect) {
    const name = decodeURIComponent(disconnect[1] ?? "")
    // The server accepts only these keys (setup.py DISCONNECTABLE) and answers 404 to anything else.
    if (!["gmail", "calendar", "whatsapp"].includes(name)) {
      return { status: 404, body: { schema: 1, error: { category: "not_found", message: "" } } }
    }
    return hold([
      fixed("Disconnect "),
      owner(name),
      fixed(input.remove_google_signin === true ? " and remove the Google sign-in from this computer" : ", keeping the Google sign-in"),
    ])
  }
  const service = /^\/service\/(install|uninstall)$/.exec(route)
  if (service) {
    const install = service[1] === "install"
    return hold([fixed(install ? "Install the Windows service that starts John AI when you sign in" : "Remove the Windows service")], () => {
      state.service = install ? { installed: true, state: "running" } : { installed: false, state: null }
    })
  }
  if (route === "/backup") return start("backup")
  if (route === "/backup/verify") return start("backup_verify")
  if (route === "/update") {
    const to = state.update.available
    return hold([fixed(`Update John AI from ${state.update.current} to ${to ?? state.update.current}`)], () => {
      state.update = { current: to ?? state.update.current, available: null }
    })
  }
  return null
}
