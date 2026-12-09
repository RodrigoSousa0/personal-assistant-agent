import { act, fireEvent, renderHook, screen, waitFor, within } from "@testing-library/react"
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

// MEMUI: people and plans are told apart, and the map draws only the links the server computed from
// shared source events. The fixtures below are synthetic.
type Line = (typeof memory.digest)[number]

function line(id: string, kind: Line["kind"], text: string, more: Partial<Line> = {}): Line {
  return { ...memory.digest[0]!, id, kind, text, relation: null, when: null, with_whom: null, about: null, linked: [], from_owner: false, ...more }
}

const withDigest = (digest: Line[]) => ({ ...memory, digest, digest_total: digest.length })

const daysAgo = (n: number) => new Date(Date.now() - n * 86_400_000).toISOString()

describe("the memory map", () => {
  const t = makeT()
  const linkedData = withDigest([
    line("p1", "person", "Ana", { relation: "colleague", about: "Nurse on ward 3", linked: ["a1", "p2", "ghost"] }),
    line("p2", "person", "Ben", { relation: "other", linked: ["a2"] }),
    line("p3", "person", "Cleo"),
    line("a1", "plan", "Ward party", { when: "Friday", linked: ["p1"] }),
    line("a2", "plan", "Hike", { when: "Sunday", linked: [] }),
    line("n1", "preference", "Likes tea"),
  ])

  test("draws only the links the server sent, once per pair, with no relation hub or note node", () => {
    const { nodes, edges } = layoutMemory(linkedData, t)
    // p1<->a1 is listed on both sides, p2>a2 on one side only; a link to a person or an unknown id is dropped.
    expect(new Set(edges.map((e) => e.id))).toEqual(new Set(["p1>a1", "p2>a2"]))
    expect(edges).toHaveLength(2)
    expect(new Set(nodes.map((n) => n.kind))).toEqual(new Set(["person", "plan"]))
    expect(nodes).toHaveLength(5)
    expect(nodes.map((n) => n.label)).not.toContain("Colleague")
    expect(layoutMemory(linkedData, t)).toEqual({ nodes, edges, height: expect.any(Number) })
  })

  test("with no link in the data there is no line, however alike the names are", () => {
    const data = withDigest([line("p1", "person", "Ana"), line("a1", "plan", "Dinner with Ana", { with_whom: "Ana" })])
    expect(layoutMemory(data, t).edges).toEqual([])
  })

  test("every person and plan shows its label, a line is drawn per pair, and the legend names it", async () => {
    mockApi({ "/memory": ok(linkedData) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    const shown = [...map.querySelectorAll("text.jc-map__label")].map((n) => n.textContent)
    expect(shown.sort()).toEqual(["Ana", "Ben", "Cleo", "Hike", "Ward party"])
    expect([...map.querySelectorAll("text.jc-map__sub")].map((n) => n.textContent).sort()).toEqual(["Friday", "Nurse on ward 3", "Sunday"])
    expect(map.querySelectorAll(".jc-map__edge")).toHaveLength(2)
    expect(map.querySelector("[data-node-kind=hub], [data-node-kind=target], [data-node-kind=note]")).toBeNull()
    expect(within(map).getByRole("button", { name: "Ana, Nurse on ward 3" })).toBeInTheDocument()
    expect(document.querySelector(".jc-map-legend")?.textContent).toMatch(/Line: this person and this plan come from the same message/)
  })

  test("a long label is cut on the map but whole in the accessible name", async () => {
    const long = "A".repeat(60)
    mockApi({ "/memory": ok(withDigest([line("p1", "person", long)])) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    expect(map.querySelector("text.jc-map__label")?.textContent).toMatch(/…$/)
    expect(within(map).getByRole("button", { name: long })).toBeInTheDocument()
  })

  test("is keyboard navigable: arrows move along people then plans and Enter opens the detail", async () => {
    mockApi({ "/memory": ok(linkedData) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    const ana = within(map).getByRole("button", { name: "Ana, Nurse on ward 3" })
    ana.focus()
    fireEvent.keyDown(ana, { key: "ArrowDown" })
    expect(within(map).getByRole("button", { name: "Ben" })).toHaveFocus()
    fireEvent.keyDown(within(map).getByRole("button", { name: "Ben" }), { key: "End" })
    expect(within(map).getByRole("button", { name: "Hike, Sunday" })).toHaveFocus()
    fireEvent.keyDown(ana, { key: "Enter" })
    const detail = await screen.findByTestId("memory-node")
    expect(within(detail).getByText("Ana")).toBeInTheDocument()
    expect(within(detail).getByText("Nurse on ward 3")).toBeInTheDocument()
  })

  test("selecting a person lights its lines and lists its plans, each one press away", async () => {
    mockApi({ "/memory": ok(linkedData) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    const map = await screen.findByTestId("memory-map")
    fireEvent.click(within(map).getByRole("button", { name: "Ana, Nurse on ward 3" }))
    expect(map.querySelectorAll(".jc-map__edge.is-lit")).toHaveLength(1)
    const links = await screen.findByTestId("node-links")
    fireEvent.click(within(links).getByRole("button", { name: "Ward party" }))
    const detail = await screen.findByTestId("memory-node")
    expect(within(detail).getByText("Ward party")).toBeInTheDocument()
    expect(within(await screen.findByTestId("node-links")).getByRole("button", { name: "Ana" })).toBeInTheDocument()
  })

  test("with no people or plans the map says so", async () => {
    mockApi({ "/memory": ok(withDigest([line("n1", "preference", "Likes tea")])) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Map" }))
    expect(await screen.findByText("No people or plans yet.")).toBeInTheDocument()
  })

  test("a phone opens on the list", async () => {
    setViewport(390)
    mockApi()
    renderApp("#/memory")
    expect(await screen.findByRole("heading", { level: 2, name: /^About you/ })).toBeInTheDocument()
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
    expect(await screen.findByRole("heading", { level: 2, name: /^About you/ })).toBeInTheDocument()
    expect(screen.queryByTestId("memory-map")).toBeNull()
  })

  test("a date-only fact value reads as a day in the list (D1)", async () => {
    const data = { ...memory, facts: [{ ...memory.facts[0]!, predicate: "deadline.due", value: "2026-12-11" }] }
    mockApi({ "/memory": ok(data) })
    renderApp("#/memory")
    expect(await screen.findByText("Due: Fri 11 Dec")).toBeInTheDocument()
  })
})

describe("the people and plans lists", () => {
  // Built inside each test, under the setup's fixed clock: built here, `daysAgo` would read the
  // real date and the 30-day line would move with the day the suite runs.
  const data = () =>
    withDigest([
      line("p1", "person", "Ana", { relation: "colleague", about: "Nurse on ward 3", linked: ["a1"] }),
      line("p2", "person", "Ben", { relation: "other" }),
      line("p3", "person", "Cleo", { relation: "friend" }),
      line("a1", "plan", "Ward party", { when: "Friday", recorded_at: daysAgo(2), linked: ["p1"] }),
      line("a2", "plan", "Old picnic", { when: "May", recorded_at: daysAgo(45) }),
      line("n1", "preference", "Likes tea"),
    ])

  test("a person card shows who they are, hides an `other` badge, and lists their plans", async () => {
    mockApi({ "/memory": ok(data()) })
    renderApp("#/memory")
    const people = await screen.findByRole("region", { name: /^People/ })
    const [ana, ben, cleo] = within(people).getAllByRole("listitem") as HTMLElement[]
    expect(within(ana!).getByText("Nurse on ward 3")).toBeInTheDocument()
    expect(within(ana!).getByText("Colleague")).toBeInTheDocument()
    expect(within(ana!).getByText("In 1 plan")).toBeInTheDocument()
    expect(within(ana!).getByRole("button", { name: "Ward party" })).toBeInTheDocument()
    // A bare name with an `other` relation says what is not known, and shows no "Other" badge.
    expect(within(ben!).getByText("John doesn't know more about them yet")).toBeInTheDocument()
    expect(within(ben!).queryByText("Other")).toBeNull()
    // A specific relation alone is already something John knows.
    expect(within(cleo!).queryByText("John doesn't know more about them yet")).toBeNull()
    expect(within(cleo!).getByText("Friend")).toBeInTheDocument()
  })

  test("plans older than 30 days sit under Earlier, collapsed until the button is pressed", async () => {
    mockApi({ "/memory": ok(data()) })
    renderApp("#/memory")
    const plans = await screen.findByRole("region", { name: /^Plans/ })
    expect(within(plans).getByText("Ward party")).toBeInTheDocument()
    expect(within(plans).queryByText("Old picnic")).toBeNull()
    const show = within(plans).getByRole("button", { name: "Show 1 plan noted earlier" })
    expect(show).toHaveAttribute("aria-expanded", "false")
    fireEvent.click(show)
    expect(within(plans).getByText("Old picnic")).toBeInTheDocument()
    expect(within(plans).getByRole("button", { name: "Hide plans noted earlier" })).toHaveAttribute("aria-expanded", "true")
  })

  test("a plan shows its people as chips, and preferences have their own panel", async () => {
    mockApi({ "/memory": ok(data()) })
    renderApp("#/memory")
    const plans = await screen.findByRole("region", { name: /^Plans/ })
    expect(within(within(plans).getByTestId("plan-people")).getByText("Ana")).toBeInTheDocument()
    expect(within(await screen.findByRole("region", { name: /^Other things John noted/ })).getByText("Likes tea")).toBeInTheDocument()
  })

  test("a person's plan button opens an earlier plan and moves the focus to it", async () => {
    const earlierLinked = withDigest([
      line("p1", "person", "Ana", { linked: ["a2"] }),
      line("a2", "plan", "Old picnic", { recorded_at: daysAgo(45), linked: ["p1"] }),
    ])
    mockApi({ "/memory": ok(earlierLinked) })
    renderApp("#/memory")
    fireEvent.click(await screen.findByRole("button", { name: "Old picnic" }))
    await waitFor(() => expect(document.getElementById("plan-a2")).toHaveFocus())
  })

  test("search matches a person's `about` and opens the earlier plans it finds", async () => {
    mockApi({ "/memory": ok(data()) })
    renderApp("#/memory")
    const search = await screen.findByRole("searchbox")
    fireEvent.change(search, { target: { value: "ward 3" } })
    expect(within(await screen.findByRole("region", { name: /^People/ })).getByText("Ana")).toBeInTheDocument()
    fireEvent.change(search, { target: { value: "picnic" } })
    expect(await screen.findByText("Old picnic")).toBeInTheDocument()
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
    // Today has no inspector since DESKUX; Memory still has one.
    renderApp("#/memory")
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
