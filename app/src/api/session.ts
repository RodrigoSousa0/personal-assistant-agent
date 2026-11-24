import { api } from "./client"

export type SessionStart = "none" | "signed-in" | "rejected"

/**
 * Reads a `#login=<code>` fragment once, removes it from the address bar first (whatever its
 * shape, and whether or not anything after it succeeds), and posts a non-empty code a single time.
 * Called before React renders, so StrictMode cannot run it twice. A malformed code is a refusal,
 * never an exception.
 */
export async function startSession(): Promise<SessionStart> {
  const hash = window.location.hash
  if (!hash.startsWith("#login")) return "none"
  window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`)
  const match = /^#login=([^&/#]+)$/.exec(hash)
  if (!match) return "rejected"
  let code: string
  try {
    code = decodeURIComponent(match[1] ?? "")
  } catch {
    return "rejected"
  }
  if (code === "") return "rejected"
  try {
    await api<null>("/session", { method: "POST", json: { code } })
    return "signed-in"
  } catch {
    return "rejected"
  }
}
