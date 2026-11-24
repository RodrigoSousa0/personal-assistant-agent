import { api } from "./client"

export type SessionStart = "none" | "signed-in" | "rejected"

/**
 * Reads a `#login=<code>` fragment once, removes it from the address bar whether or not the post
 * succeeds, and posts the code a single time. Called before React renders, so StrictMode cannot
 * run it twice.
 */
export async function startSession(): Promise<SessionStart> {
  const match = /^#login=([^&]*)$/.exec(window.location.hash)
  if (!match) return "none"
  const code = decodeURIComponent(match[1] ?? "")
  window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`)
  try {
    await api<null>("/session", { method: "POST", json: { code } })
    return "signed-in"
  } catch {
    return "rejected"
  }
}
