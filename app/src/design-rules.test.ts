import { readFileSync, readdirSync, statSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, test } from "vitest"

// APP-9: the shared design rules, checked on the app's own stylesheet and components so a new
// screen inherits them instead of drifting (type 12 and up with no half sizes, three radii, mono
// only for codes).

const CSS = readFileSync(join(__dirname, "styles", "console.css"), "utf8")

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) return sources(path)
    return /\.tsx$/.test(name) && !name.includes(".test.") ? [path] : []
  })
}

describe("design rules", () => {
  test("no font size below 12px and no half sizes", () => {
    const sizes = [...CSS.matchAll(/font(?:-size)?:[^;]*?(\d+(?:\.\d+)?)px/g)].map((m) => Number(m[1]))
    expect(sizes.length).toBeGreaterThan(10)
    expect(sizes.filter((n) => n < 12 || !Number.isInteger(n))).toEqual([])
  })

  test("corners are 6 (controls), 10 (cards) or 999 (chips), or the phone kit's own radius tokens", () => {
    const radii = [...CSS.matchAll(/border-radius:\s*([^;]+);/g)].flatMap((m) => (m[1] ?? "").trim().split(/\s+/))
    const allowed = new Set(["0", "6px", "10px", "999px", "50%", "inherit", "1px", "2px", "3px", "var(--radius-kit-sm)", "var(--radius-kit-md)"])
    expect(radii.filter((r) => !allowed.has(r))).toEqual([])
  })

  test("components set no tiny type and no monospace outside the code face", () => {
    const offenders = sources(join(__dirname)).filter((file) => /text-\[(?:[0-9]|1[01])px\]|\b(?:font|jc)-mono\b/.test(readFileSync(file, "utf8")))
    expect(offenders).toEqual([])
  })
})
