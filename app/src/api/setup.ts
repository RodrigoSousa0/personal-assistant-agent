import { api, ApiError, readToken } from "./client"
import { hasFixtureFlag } from "./fixtureFlag"

// The desktop-only setup routes (AD-40 rule 2, docs/slices/APP-7-setup-contract.md). Every write
// to `/setup/*` is built here, like `harness.ts` does for the chat routes. A confirmed route
// answers a confirmation id, which the screen shows on the existing card; a job route answers a
// job id, which the screen polls with `job()`.

export interface Started {
  schema: 1
  job_id: string
}

export interface Held {
  schema: 1
  confirmation_id: string
}

export interface Job<R = unknown> {
  schema: 1
  job_id: string
  kind: string
  state: "running" | "done" | "failed"
  detail: string | null
  result: R | null
}

export interface OnboardingSection {
  name: string
  title: string
  state: "done" | "todo" | "blocked"
  next: string | null
}

export interface Onboarding {
  schema: 1
  sections: OnboardingSection[]
}

export interface WhatsAppChat {
  id: string
  name: string
  kind: "group" | "person"
  excluded: boolean
}

export interface TelegramPairing {
  schema: 1
  requests: { code: string; name: string; asked_at: string; expires_at: string }[]
  paired: string | null
  /** Whether a Telegram bot is set up (a token is stored, never the token). Older servers omit it. */
  bot?: boolean
}

export interface SetupSettings {
  schema: 1
  home_airport: string | null
  provider: "local" | "anthropic"
  hosted_disclosure: string
  /** Whether a Claude key is in the credential store (never the key). Older servers omit it. */
  claude_key_stored?: boolean
  /** The model John thinks with now, e.g. `pa-qwen3.5-4b:8k`. */
  model?: string | null
  /** A saved change that applies after John restarts. */
  restart_needed?: boolean
}

export interface Saved {
  saved: true
  restart_needed?: boolean
}

export interface ServiceState {
  schema: 1
  installed: boolean
  state: string | null
}

export interface UpdateState {
  schema: 1
  current: string
  available: string | null
}

export type SiteState = "ok" | "signed_out" | "layout_changed" | "never_read"

/** A site John watches (AD-42). `signed_in` is null while John cannot tell. */
export interface Site {
  id: string
  name: string
  host: string
  family: "course_deadlines"
  approved: boolean
  signed_in: boolean | null
  watching: boolean
  last_read_at: string | null
  state: SiteState
  items: number
}

export interface Sites {
  schema: 1
  sites: Site[]
}

export interface McpAdd {
  name: string
  command: string[]
  env: Record<string, string>
  secret_env: string[]
}

// The names of the secrets, never a value. pragma: allowlist secret
export type SecretName = "telegram_token" | "claude_key" | "tavily_key" | `mcp:${string}:${string}` // pragma: allowlist secret

/** Polling interval for a job. Tests set it near 0. */
export const setupTiming = { pollMs: 1500 }

export function isHeld(answer: unknown): answer is Held {
  return typeof (answer as Held | null)?.confirmation_id === "string"
}

const seg = (value: string): string => encodeURIComponent(value)
const post = <T>(path: string, json?: unknown) => api<T>(`/setup${path}`, { method: "POST", json })

export const setup = {
  doctor: () => post<Started>("/doctor"),
  googleClient: (path: string) => post<{ stored: true }>("/google/client", { path }),
  googleConsent: (replaceAccount: boolean) => post<Started>("/google/consent", { replace_account: replaceAccount }),
  whatsappPair: () => post<Started>("/whatsapp/pair"),
  whatsappChat: (id: string, excluded: boolean, forget: boolean) =>
    post<{ excluded: boolean } | Held>(`/whatsapp/chats/${seg(id)}`, { excluded, forget }),
  telegramApprove: (code: string, replace: boolean) => post<Held>(`/telegram/pairing/${seg(code)}`, { replace }),
  /** The value goes in this one body and nowhere else; the answer never carries it back. */
  // Replacing a stored Claude key is held: the answer is then a confirmation id, not `stored`.
  storeSecret: (name: SecretName, value: string) => post<{ stored: true } | Held>(`/secrets/${seg(name)}`, { value }),
  mcpAdd: (body: McpAdd) => post<Held>("/mcp", body),
  saveSettings: (body: { home_airport?: string; provider?: "local" | "anthropic" }) =>
    post<Saved | Held>("/settings", body),
  restart: () => post<Held>("/restart"),
  recheckMail: () => post<Started>("/sources/recheck-mail"),
  disconnect: (id: string, removeGoogleSignin: boolean) =>
    post<Held>(`/sources/${seg(id)}/disconnect`, { remove_google_signin: removeGoogleSignin }),
  service: (action: "install" | "uninstall") => post<Held>(`/service/${action}`),
  backup: () => post<Started>("/backup"),
  verifyBackup: (path: string) => post<Started>("/backup/verify", { path }),
  update: () => post<Held>("/update"),
  /** AD-41: a held change; the card shows the exact command and runs it on the one-use code. */
  remote: (which: "on" | "off") => post<Held>(`/remote/${which}`, {}),
  addSite: (body: { name: string; host: string; family: "course_deadlines"; asset_hosts?: string[] }) => post<Held>("/browser/sites", body),
  siteSignIn: (id: string) => post<Started>(`/browser/sites/${seg(id)}/sign-in`),
  siteWatch: (id: string, on: boolean) => post<{ watching: boolean }>(`/browser/sites/${seg(id)}/watch`, { on }),
  siteRead: (id: string) => post<Started>(`/browser/sites/${seg(id)}/read`),
  removeSite: (id: string) => api<Held>(`/setup/browser/sites/${seg(id)}`, { method: "DELETE" }),
}

export const job = <R>(id: string): Promise<Job<R>> => api<Job<R>>(`/setup/jobs/${seg(id)}`)

/**
 * `GET /setup/memory/export` is a Markdown download, not JSON, so it is fetched here with the
 * bearer token and handed to the browser as a Blob URL. The dev fixtures answer it without a fetch.
 */
export async function exportMemory(): Promise<{ url: string; name: string }> {
  let text: string
  if (import.meta.env.MODE === "demo" || (import.meta.env.DEV && hasFixtureFlag(window.location.search))) {
    const { fixtureRoute } = await import("./fixtures")
    text = String(fixtureRoute("GET", "/setup/memory/export").body)
  } else {
    let response: Response
    try {
      const token = readToken()
      response = await fetch("/api/v1/setup/memory/export", {
        credentials: "omit",
        headers: { Accept: "text/markdown", ...(token === null ? {} : { Authorization: `Bearer ${token}` }) },
      })
    } catch {
      throw new ApiError(0, "source_unavailable", "")
    }
    if (!response.ok) {
      const body = (await response.json().catch(() => null)) as { error?: { category?: string; message?: string } } | null
      throw new ApiError(response.status, body?.error?.category ?? "source_unavailable", body?.error?.message ?? "")
    }
    text = await response.text()
  }
  const url = URL.createObjectURL(new Blob([text], { type: "text/markdown" }))
  return { url, name: `john-memory-${new Date().toISOString().slice(0, 10)}.md` }
}
