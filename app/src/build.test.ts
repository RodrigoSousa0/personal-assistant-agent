import { readFileSync, readdirSync, statSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, test, vi } from "vitest"
import { api } from "@/api/client"
import { me } from "@/api/fixtures"
import { ANDROID_APP_URL } from "@/screens/Devices"
import { mockApi, ok } from "@/test/helpers"

// Vitest runs from app/, so these resolve to app/src and the committed build.
const APP_SRC = join(process.cwd(), "src")
const STATIC = join(process.cwd(), "..", "src", "pa", "appserver", "static")

function walk(dir: string, found: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) walk(path, found)
    else found.push(path)
  }
  return found
}

// Acceptance 10 and the dev-only fixture switch.

describe("fixture switch", () => {
  test("is honoured in a dev build with ?fixtures", async () => {
    window.history.replaceState(null, "", "/?fixtures")
    const { fetchMock } = mockApi()
    await expect(api("/me")).resolves.toEqual(me)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  test("is ignored when the build is not a dev build", async () => {
    vi.stubEnv("DEV", false)
    window.history.replaceState(null, "", "/?fixtures")
    const { fetchMock } = mockApi({ "/me": ok({ ...me, build: "real-server" }) })
    await expect(api<typeof me>("/me")).resolves.toMatchObject({ build: "real-server" })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  test("the built app contains no fixture, no switch and no demo content", () => {
    const own = walk(STATIC).filter((f) => /\.(js|html|css)$/.test(f) && !/vendor-react|rolldown-runtime/.test(f))
    expect(own.length).toBeGreaterThan(0)
    for (const file of own) {
      const text = readFileSync(file, "utf8")
      for (const marker of ["Christmas trip to Lisbon", "c3c559e94f4a", "Kortrijk", "fixtureRoute", "obl_trip01"]) {
        expect(text, `${file} must not contain "${marker}"`).not.toContain(marker)
      }
    }
    // The only query the app reads is gone with the dev branch.
    const scripts = own.filter((f) => f.endsWith(".js")).map((f) => readFileSync(f, "utf8"))
    expect(scripts.some((s) => s.includes("fixtures"))).toBe(false)
  })
})

describe("the built app", () => {
  test("index.html has no inline script, no inline style and no remote asset", () => {
    const html = readFileSync(join(STATIC, "index.html"), "utf8")
    for (const match of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)) {
      expect(match[1]).toContain("src=")
      expect(match[2]?.trim()).toBe("")
    }
    expect(html).not.toMatch(/<style\b/i)
    expect(html).not.toMatch(/\sstyle=/i)
    expect(html).not.toMatch(/\son[a-z]+=/i)
    expect(html).not.toMatch(/(?:src|href)=["']https?:/i)
  })

  test("no component renders a <style> element, which the CSP would refuse", () => {
    // default-src 'self' without 'unsafe-inline' blocks a rendered <style>; keyframes go in
    // styles/app.css instead.
    const sources = walk(join(process.cwd(), "src")).filter((f) => f.endsWith(".tsx"))
    expect(sources.length).toBeGreaterThan(0)
    for (const file of sources) {
      expect(readFileSync(file, "utf8"), file).not.toMatch(/<style[\s>]/)
    }
  })

  test("no http(s) address to another host appears in the build", () => {
    // Namespace identifiers and error or licence strings are text, never fetched: the SVG, MathML
    // and XML namespaces, React's error-decoder address, a Tailwind licence comment and a metadata
    // namespace inside a font. The one exception is the Android app's exact download link in More →
    // Devices: a link the owner follows, never an asset the page loads. Any other address would be a
    // remote asset and the CSP would refuse it.
    const allowed = ["www.w3.org", "react.dev", "tailwindcss.com", "c2pa.org"]
    for (const file of walk(STATIC)) {
      if (!/\.(js|html|css|svg)$/.test(file)) continue
      for (const match of readFileSync(file, "utf8").replaceAll(ANDROID_APP_URL, "").matchAll(/https?:\/\/([A-Za-z0-9.-]+)/g)) {
        expect(allowed, `${file} mentions ${match[0]}`).toContain(match[1])
      }
    }
    for (const file of walk(STATIC).filter((f) => f.endsWith(".css"))) {
      expect(readFileSync(file, "utf8")).not.toMatch(/url\(\s*["']?https?:/i)
    }
  })

  test("the sources never use dangerouslySetInnerHTML or write markup", () => {
    const sources = walk(APP_SRC).filter((f) => /\.(ts|tsx)$/.test(f) && !/\.test\.tsx?$/.test(f))
    expect(sources.length).toBeGreaterThan(10)
    for (const file of sources) {
      const text = readFileSync(file, "utf8")
      expect(text, file).not.toContain("dangerouslySetInnerHTML")
      expect(text, file).not.toMatch(/\.innerHTML\s*=|insertAdjacentHTML|document\.write/)
    }
  })

  test("POST and DELETE appear only in api/client.ts, api/harness.ts and api/setup.ts, and only to paths the contract lists", () => {
    const sources = appSources()
    const writes = /method:\s*"(POST|DELETE|PUT|PATCH)"/
    const writers = sources.filter((f) => writes.test(readFileSync(f, "utf8")))
    expect(writers.map(shortName).sort()).toEqual(["api/client.ts", "api/harness.ts", "api/setup.ts"])
    // The path of each write, with every id written as {id}.
    const found = new Set<string>()
    const call = /api<[^>]*>\(\s*([`"])([^`"]*)\1\s*,\s*\{\s*method:\s*"(POST|DELETE)"/g
    for (const file of writers) {
      for (const match of readFileSync(file, "utf8").matchAll(call)) {
        const path = (match[2] ?? "").replace(/\$\{[^}]*\}\)?\}?/g, "{id}")
        found.add(`${match[3]} ${path}`)
      }
    }
    // docs/slices/APP-api-v1.md: the session routes and the AD-38 additions; AD-39's pairing and
    // device routes. Nothing else.
    expect([...found].sort()).toEqual(
      [
        "POST /session",
        "DELETE /session",
        "POST /pair",
        "POST /devices/pairing",
        "DELETE /devices/pairing",
        "DELETE /devices/{id}",
        "POST /chat/messages",
        "POST /approvals/{id}",
        "POST /approvals/{id}/code",
        "POST /approvals/{id}/deny",
        "POST /confirmations/{id}",
        "POST /confirmations/{id}/code",
        // AD-42: removing a watched site; the card answers it like every held change.
        "DELETE /setup/browser/sites/{id}",
        // api/setup.ts's one `post()` helper; the setup paths behind it are listed below.
        "POST /setup{id}",
      ].sort(),
    )
    // APP-7 (docs/slices/APP-7-setup-contract.md, plus the restart Rodrigo asked for): every setup
    // write goes through `post()` in api/setup.ts, to one of these paths.
    const setupFile = writers.find((f) => shortName(f) === "api/setup.ts") ?? ""
    const setupPaths = new Set<string>()
    for (const match of readFileSync(setupFile, "utf8").matchAll(/post<[^>]*>\(\s*([`"])([^`"]*)\1/g)) {
      setupPaths.add((match[2] ?? "").replace(/\$\{[^}]*\}\)?\}?/g, "{id}"))
    }
    expect([...setupPaths].sort()).toEqual(
      [
        "/doctor",
        "/google/client",
        "/google/consent",
        "/whatsapp/pair",
        "/whatsapp/chats/{id}",
        "/telegram/pairing/{id}",
        "/secrets/{id}",
        "/mcp",
        "/settings",
        "/restart",
        "/sources/recheck-mail",
        "/sources/{id}/disconnect",
        "/service/{id}",
        "/backup",
        "/backup/verify",
        "/update",
        "/remote/{id}",
        "/browser/sites",
        "/browser/sites/{id}/sign-in",
        "/browser/sites/{id}/watch",
        "/browser/sites/{id}/read",
      ].sort(),
    )
  })

  test("localStorage is used only in api/client.ts, api/device.ts, lib/theme.ts and lib/witness.ts, and no other store is used", () => {
    const sources = appSources()
    const users = sources.filter((f) => readFileSync(f, "utf8").includes("localStorage"))
    expect(users.map(shortName).sort()).toEqual(["api/client.ts", "api/device.ts", "lib/theme.ts", "lib/witness.ts"])
    for (const file of sources) {
      const text = readFileSync(file, "utf8")
      for (const banned of ["sessionStorage", "indexedDB", "serviceWorker", "caches.open", "new Notification", "requestPermission", "document.cookie"]) {
        expect(text, `${file} uses ${banned}`).not.toContain(banned)
      }
    }
  })

  test("no source builds a nonce, an /approve line or a reissue path", () => {
    for (const file of appSources()) {
      // Comments explain why the app never does this; only code is checked.
      const code = readFileSync(file, "utf8").replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:])\/\/.*$/gm, "$1")
      // The one exception is AD-39's request-signing header name, a per-request random value the
      // phone makes for replay protection; it is not an approval nonce.
      expect(code.replaceAll('"X-John-Nonce"', ""), file).not.toMatch(/nonce|reissue|\/approve /i)
    }
  })
})

/** The app's own sources: no tests, no test helpers, and not the dev-only fixtures. */
function appSources(): string[] {
  return walk(APP_SRC).filter(
    (f) => /\.(ts|tsx)$/.test(f) && !/\.test\.tsx?$/.test(f) && !/[\\/](fixtures|test)[\\/]/.test(f),
  )
}

function shortName(file: string): string {
  return file.split(/[\\/]/).slice(-2).join("/")
}
