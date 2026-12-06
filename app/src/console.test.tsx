import { act, fireEvent, renderHook, screen, within } from "@testing-library/react"
import { readFileSync, readdirSync, statSync } from "node:fs"
import { join } from "node:path"
import { afterEach, describe, expect, test, vi } from "vitest"
import { agents, memory, tasks } from "@/api/fixtures"
import { layoutMemory } from "@/components/MemoryMap"
import { makeT } from "@/i18n"
import { rowPhases } from "@/lib/phases"
import { navigate, useRoute } from "@/lib/route"
import { setViewport } from "@/test/environment"
import { mockApi, ok, renderApp, withFeatures } from "@/test/helpers"

// APP-7: the agent console. What these tests pin is behaviour the redesign added: the production
// bundle has no demo switch, the memory map invents no link, a task row never claims more than the
// list proves, routes survive a frame that refuses the address, and the shell's new parts.

const STATIC = join(process.cwd(), "..", "src", "pa", "appserver", "static")

function walk(dir: string, found: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) walk(path, found)
    else found.push(path)
  }
  return found
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe("the demo switch", () => {
  test("the production bundle contains no demo mode, no demo marker and no in-memory demo router", () => {
    const own = walk(STATIC).filter((f) => /\.(js|html|css)$/.test(f))
    expect(own.length).toBeGreaterThan(0)
    for (const file of own) {
      const text = readFileSync(file, "utf8")
      for (const marker of ["john-demo", "dist-demo", "inlineDynamicImports", '"demo"']) {
        expect(text, `${file} must not contain ${marker}`).not.toContain(marker)
      }
    }
  })
})

describe("routing in a frame", () => {
  test("when the address cannot be written, routes are kept in memory and still reach the screens", () => {
    window.location.hash = "#/today"
    const { result } = renderHook(() => useRoute())
    // jsdom's location cannot be redefined, so the frame's refusal is a location whose hash setter
    // throws and whose hash never changes.
    const refusing = {
      get hash() {
        return "#/today"
      },
      set hash(_value: string) {
        throw new DOMException("blocked", "SecurityError")
      },
    } as unknown as Location
    const spy = vi.spyOn(window, "location", "get").mockReturnValue(refusing)
    act(() => navigate("#/memory"))
    spy.mockRestore()
    expect(result.current.place).toBe("memory")
    // Once the address works again it wins.
    navigate("#/tasks")
    expect(window.location.hash).toBe("#/tasks")
  })
})

describe("the follow-through line", () => {
  test("a task row shows what the list proves and never claims acted or verified", () => {
    expect(rowPhases({ prepared: false })).toEqual([true, true, false, false, false])
    expect(rowPhases({ prepared: true })).toEqual([true, true, true, false, false])
  })

  test("rows carry the thin line, named apart from the task's own progress", async () => {
    mockApi()
    renderApp("#/tasks")
    await screen.findByText("Pay the electricity bill")
    const lines = screen.getAllByRole("img", { name: /^Follow-through:/ })
    expect(lines.length).toBeGreaterThanOrEqual(tasks.tasks.length)
    expect(screen.queryByRole("img", { name: /^Progress:/ })).toBeNull()
  })
})

describe("the memory map", () => {
  const t = makeT("en")
  const now = new Date("2026-11-24T08:00:00Z").getTime()

  test("is deterministic and links only what the route carries", () => {
    const first = layoutMemory(memory, t, now)
    expect(layoutMemory(memory, t, now)).toEqual(first)
    const ids = new Set(first.nodes.map((n) => n.id))
    for (const edge of first.edges) {
      expect(ids.has(edge.from) && ids.has(edge.to)).toBe(true)
      const to = first.nodes.find((n) => n.id === edge.to)
      if (edge.origin) {
        // An origin links a note to where it came from, by its own `source` field.
        expect(to?.kind).toBe("note")
        expect(edge.from).toBe(to?.source === "owner" ? "origin-owner" : "origin-derived")
      } else {
        expect(["you", "hub-about", "hub-remember", "hub-facts", "hub-skills"]).toContain(edge.from)
      }
    }
    // One leaf per note, fact group and skill, and nothing else on the outer ring.
    const leaves = first.nodes.filter((n) => n.kind === "note" || n.kind === "fact" || n.kind === "skill")
    expect(leaves).toHaveLength(memory.notes.length + memory.facts.length + memory.skills.length)
  })

  test("is one press from the list, every point is a button, and Enter opens it in the inspector", async () => {
    mockApi(withFeatures(["chat", "commands"]))
    renderApp("#/memory")
    // The list is the default; the map is one press away.
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    const note = within(map).getByRole("button", { name: "Lives in Kortrijk, You said, Pinned" })
    fireEvent.keyDown(note, { key: "Enter" })
    const detail = await screen.findByTestId("memory-node")
    expect(within(detail).getByRole("button", { name: "Unpin" })).toBeInTheDocument()
    expect(within(detail).getByRole("button", { name: "Forget" })).toBeInTheDocument()
  })

  test("with 40 notes a leaf shows its label only when focused", async () => {
    const notes = Array.from({ length: 40 }, (_, i) => ({ ...memory.notes[0]!, id: `m${i}`, text: `Note number ${i}` }))
    mockApi({ "/memory": ok({ ...memory, notes }) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    const leaves = map.querySelectorAll("[data-node-kind=note], [data-node-kind=fact], [data-node-kind=skill]")
    expect(leaves.length).toBeGreaterThan(16)
    for (const leaf of leaves) expect(leaf.querySelector("text")).toBeNull()
    fireEvent.focus(leaves[3] as Element)
    expect(leaves[3]?.querySelector("text")).toHaveTextContent("Note number 3")
    expect(map.querySelectorAll("[data-node-kind=note] text")).toHaveLength(1)
  })

  test("a phone opens on the list", async () => {
    setViewport(390)
    mockApi()
    renderApp("#/memory")
    expect(await screen.findByRole("heading", { level: 2, name: "About you" })).toBeInTheDocument()
    expect(screen.queryByTestId("memory-map")).toBeNull()
  })
})

describe("the shell", () => {
  test("a desktop has no status line or model chip, and the sidebar collapses to a rail and remembers it", async () => {
    mockApi()
    renderApp("#/today")
    await screen.findByRole("button", { name: "Collapse sidebar" })
    expect(screen.queryByTestId("status-bar")).toBeNull()
    expect(screen.queryByText("local model")).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }))
    expect(window.localStorage.getItem("john.rail")).toBe("1")
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toHaveAttribute("aria-expanded", "false")
  })

  test("the agents' runs and budget meters are under Advanced, not beside the daily screens", async () => {
    setViewport(1440)
    mockApi()
    renderApp("#/today")
    await screen.findByTestId("inspector")
    expect(screen.queryByRole("tab", { name: "Activity" })).toBeNull()
    expect(screen.queryByRole("meter")).toBeNull()
    window.location.hash = "#/more/agents"
    expect(await screen.findAllByRole("meter", { name: /^steps: \d+ of 8$/ })).not.toHaveLength(0)
  })

  test("a run with unknown calls still shows its time meter", async () => {
    const run = { ...agents.runs[0]!, calls_used: null, calls_cap: null }
    mockApi({ "/agents": ok({ ...agents, runs: [run] }) })
    renderApp("#/more/agents")
    expect(await screen.findByRole("meter", { name: "time: 14s of 120s" })).toBeInTheDocument()
    expect(screen.queryByRole("meter", { name: /^steps:/ })).toBeNull()
  })

  test("between 1024 and 1279px a task opens as its own page, and Escape returns to the list", async () => {
    setViewport(1100)
    mockApi()
    renderApp("#/tasks/obl_trip01")
    const heading = await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })
    expect(screen.queryByRole("dialog", { name: "Task" })).toBeNull()
    fireEvent.keyDown(heading, { key: "Escape" })
    expect(window.location.hash).toBe("#/tasks")
  })
})
