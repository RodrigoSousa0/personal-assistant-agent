import { act, fireEvent, renderHook, screen, within } from "@testing-library/react"
import { readFileSync, readdirSync, statSync } from "node:fs"
import { join } from "node:path"
import { afterEach, describe, expect, test, vi } from "vitest"
import { agents, memory, tasks } from "@/api/fixtures"
import { layoutMemory, newestNotes } from "@/components/MemoryMap"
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

  test("is deterministic and every line is a stored relation, never a group", () => {
    const first = layoutMemory(memory, t)
    expect(layoutMemory(memory, t)).toEqual(first)
    // The links the data holds, computed here from the route's fields alone.
    const hidden = t("hidden")
    const want = new Set<string>([
      // A source that is gone (no date) links nowhere (D4).
      ...memory.notes.flatMap((n) => n.sources.filter((s) => s.at !== null).map((s) => `note-${n.id}>src:${s.label ?? hidden}`)),
      ...memory.digest.flatMap((d) => [
        ...(d.relation ? [`digest-${d.id}>rel:${d.relation}`] : []),
        ...(d.with_whom ? [`digest-${d.id}>ent:${d.with_whom}`] : []),
      ]),
      ...memory.facts.map((f) => `fact-${f.id}>ent:${f.subject ?? hidden}`),
    ])
    expect(new Set(first.edges.map((e) => `${e.from}>${e.to}`))).toEqual(want)
    // A note without a source and every skill have no line at all; no edge touches a group.
    const touched = new Set(first.edges.flatMap((e) => [e.from, e.to]))
    expect(touched.has("note-n3")).toBe(false)
    for (const s of memory.skills) expect(touched.has(`skill-${s.name}`)).toBe(false)
    for (const g of first.groups) expect(touched.has(g.id)).toBe(false)
    // One leaf per note, chat line, fact and skill; the rest are the link targets.
    const leaves = first.nodes.filter((n) => n.kind !== "target")
    expect(leaves).toHaveLength(memory.notes.length + memory.digest.length + memory.facts.length + memory.skills.length)
    const targets = first.nodes.filter((n) => n.kind === "target").map((n) => n.id)
    expect(new Set(targets)).toEqual(new Set(first.edges.map((e) => e.to)))
    // Two notes from "your WhatsApp message" share one source point.
    expect(targets.filter((id) => id === "src:your WhatsApp message")).toHaveLength(1)
  })

  test("draws a line per stored relation and a dashed arc per group, and the legend names both", async () => {
    mockApi(withFeatures(["chat", "commands"]))
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    expect(map.querySelectorAll(".jc-map__edge")).toHaveLength(layoutMemory(memory, t).edges.length)
    expect(map.querySelectorAll(".jc-map__group")).toHaveLength(5)
    expect(map.querySelector("[data-node-kind=origin], [data-node-kind=hub], [data-node-kind=you]")).toBeNull()
    const legend = document.querySelector(".jc-map-legend")?.textContent ?? ""
    expect(legend).toMatch(/Line: where a note came from, the person or relation a line names/)
    expect(legend).toMatch(/Not kept by you/)
    expect(legend).toMatch(/Dashed arc: a group, not a link/)
  })

  test("the panel is never empty: plain counts and the five newest notes, each one press from its detail", async () => {
    mockApi(withFeatures(["chat", "commands"]))
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    await screen.findByTestId("memory-map")
    const panel = screen.getByTestId("memory-summary")
    expect(within(panel).getByText("Kept by you")).toBeInTheDocument()
    expect(within(panel).getByText("John may forget this")).toBeInTheDocument()
    expect(panel.textContent).not.toMatch(/noticed in your chats|messages John read|Pinned/)
    const newest = within(within(panel).getByRole("list", { name: "Newest notes" })).getAllByRole("button")
    expect(newest.map((b) => b.textContent)).toEqual(newestNotes(memory.notes).map((n) => n.text))
    expect(newest.length).toBe(Math.min(5, memory.notes.length))
    fireEvent.click(within(panel).getByRole("button", { name: "Lives in Kortrijk" }))
    const detail = await screen.findByTestId("memory-node")
    expect(within(detail).getByText("Lives in Kortrijk")).toBeInTheDocument()
    // The map draws no floating origin nodes; its legend names the two marks, the link and the group.
    expect(screen.getByTestId("memory-map").querySelector("[data-node-kind=origin]")).toBeNull()
    expect(document.querySelectorAll(".jc-map-legend > span")).toHaveLength(4)
  })

  test("newest notes come first by when John learned them", () => {
    const notes = [0, 3, 1, 5, 2, 4, 6].map((d) => ({ ...memory.notes[0]!, id: `d${d}`, created_at: `2026-11-0${d + 1}T10:00:00Z` }))
    expect(newestNotes(notes).map((n) => n.id)).toEqual(["d6", "d5", "d4", "d3", "d2"])
  })

  test("is one press from the list, every point is a button, and Enter opens it in the inspector", async () => {
    mockApi(withFeatures(["chat", "commands"]))
    renderApp("#/memory")
    // The list is the default; the map is one press away.
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    const note = within(map).getByRole("button", { name: "Lives in Kortrijk, Kept by you" })
    fireEvent.keyDown(note, { key: "Enter" })
    const detail = await screen.findByTestId("memory-node")
    expect(within(detail).getByRole("button", { name: "Let John forget it" })).toBeInTheDocument()
    expect(within(detail).getByRole("button", { name: "Forget" })).toBeInTheDocument()
  })

  test("with 40 notes the five newest keep their label and any other leaf shows it on hover or focus", async () => {
    const at = (i: number) => new Date(Date.UTC(2026, 9, 1 + i, 10)).toISOString()
    const notes = Array.from({ length: 40 }, (_, i) => ({ ...memory.notes[0]!, id: `m${i}`, text: `Note number ${i}`, created_at: at(i) }))
    mockApi({ "/memory": ok({ ...memory, notes }) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    const leaves = [...map.querySelectorAll("[data-node-kind=note], [data-node-kind=fact], [data-node-kind=skill]")]
    expect(leaves.length).toBeGreaterThan(16)
    const labels = () => [...map.querySelectorAll("[data-node-kind=note] text")].map((n) => n.textContent)
    expect(labels().sort()).toEqual(["Note number 35", "Note number 36", "Note number 37", "Note number 38", "Note number 39"])
    expect(map.querySelectorAll("[data-node-kind=fact] text, [data-node-kind=skill] text")).toHaveLength(0)
    fireEvent.focus(leaves[3] as Element)
    expect(leaves[3]?.querySelector("text")).toHaveTextContent("Note number 3")
    fireEvent.blur(leaves[3] as Element)
    fireEvent.pointerEnter(leaves[4] as Element)
    expect(leaves[4]?.querySelector("text")).toHaveTextContent("Note number 4")
    expect(labels()).toHaveLength(6)
  })

  test("a phone opens on the list", async () => {
    setViewport(390)
    mockApi()
    renderApp("#/memory")
    expect(await screen.findByRole("heading", { level: 2, name: "About you" })).toBeInTheDocument()
    expect(screen.queryByTestId("memory-map")).toBeNull()
  })

  test("on a phone there is no Map to pick (M16)", async () => {
    setViewport(375)
    mockApi()
    renderApp("#/memory")
    const group = await screen.findByRole("group", { name: "View" })
    expect(within(group).getAllByRole("button").map((b) => b.textContent)).toEqual(["List", "Timeline"])
    expect(screen.queryByTestId("memory-map")).toBeNull()
  })

  test("a map picked on a wide window shows the list once the window narrows", async () => {
    mockApi()
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    await screen.findByTestId("memory-map")
    act(() => setViewport(375))
    expect(await screen.findByRole("heading", { level: 2, name: "About you" })).toBeInTheDocument()
    expect(screen.queryByTestId("memory-map")).toBeNull()
  })

  test("one point per person, and a gone source links nowhere (D3, D4)", () => {
    const data = {
      ...memory,
      notes: [{ ...memory.notes[0]!, id: "g1", sources: [{ label: "a source that is gone", at: null }] }, { ...memory.notes[0]!, id: "g2", sources: [{ label: "a source that is gone", at: null }] }],
      digest: [{ ...memory.digest[0]!, id: "p1", relation: null, with_whom: "Noor" }],
      facts: [{ ...memory.facts[0]!, id: "q1", subject: "Noor" }],
      skills: [],
    }
    const { nodes, edges } = layoutMemory(data, t)
    expect(nodes.filter((n) => n.kind === "target").map((n) => n.id)).toEqual(["ent:Noor"])
    expect(nodes.find((n) => n.id === "ent:Noor")?.count).toBe(2)
    expect(edges.some((e) => e.to.startsWith("src:"))).toBe(false)
  })

  test("a date-only fact value reads as a day, on the map and in the list (D1)", async () => {
    const data = { ...memory, facts: [{ ...memory.facts[0]!, predicate: "deadline.due", value: "2026-12-11" }] }
    mockApi({ "/memory": ok(data) })
    renderApp("#/memory")
    expect(await screen.findByText("Due: Fri 11 Dec")).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    expect(within(map).getByRole("button", { name: "Due: Fri 11 Dec" })).toBeInTheDocument()
  })

  test("a person's point lists what links to it, each one press away (D10)", async () => {
    mockApi(withFeatures(["chat", "commands"]))
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    fireEvent.click(within(map).getByRole("button", { name: /^Alex: linked to/ }))
    const links = await screen.findByTestId("node-links")
    const first = within(links).getAllByRole("button")[0] as HTMLElement
    expect(within(links).getAllByRole("button").length).toBeGreaterThan(0)
    fireEvent.click(first)
    expect(within(await screen.findByTestId("memory-node")).queryByTestId("node-links")).toBeNull()
  })

  test("a fact's detail on the map shows its subject, sources and window", async () => {
    mockApi(withFeatures(["chat", "commands"]))
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    fireEvent.click(within(map).getByRole("button", { name: "Flight budget: EUR 120.00" }))
    const detail = await screen.findByTestId("memory-node")
    expect(within(detail).getByText("Alex")).toBeInTheDocument()
    expect(within(detail).getByText(/^your message in Telegram, /)).toBeInTheDocument()
    expect(within(detail).getByText("Replaced 1 earlier value")).toBeInTheDocument()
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
