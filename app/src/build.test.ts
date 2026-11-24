import { readFileSync, readdirSync, statSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, test, vi } from "vitest"
import { api } from "@/api/client"
import { me } from "@/api/fixtures"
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

  test("no http(s) address to another host appears in the build", () => {
    // Namespace identifiers and error or licence strings are text, never fetched: the SVG, MathML
    // and XML namespaces, React's error-decoder address, a Tailwind licence comment and a metadata
    // namespace inside a font. Anything else would be a remote asset and the CSP would refuse it.
    const allowed = ["www.w3.org", "react.dev", "tailwindcss.com", "c2pa.org"]
    for (const file of walk(STATIC)) {
      if (!/\.(js|html|css|svg)$/.test(file)) continue
      for (const match of readFileSync(file, "utf8").matchAll(/https?:\/\/([A-Za-z0-9.-]+)/g)) {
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

  test("the app makes no write call other than the session", () => {
    const sources = walk(APP_SRC).filter((f) => /\.(ts|tsx)$/.test(f) && !/\.test\.tsx?$/.test(f))
    const methods = sources
      .flatMap((f) => [...readFileSync(f, "utf8").matchAll(/method:\s*"([A-Z]+)"/g)])
      .map((m) => m[1])
    expect(new Set(methods)).toEqual(new Set(["POST", "DELETE"]))
  })
})
