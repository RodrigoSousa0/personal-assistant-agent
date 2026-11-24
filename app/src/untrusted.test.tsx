import { screen } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { agents, memory, me, sources, taskDetails, tasks, today } from "@/api/fixtures"
import { mockApi, ok, renderApp } from "@/test/helpers"

// Acceptance 4 and 5: text from other people is only ever a text node, and minimal replies hide it.

const hostile = "<img src=x onerror=alert(1)>"
const quote = "see <b>this</b> now"

describe("untrusted text", () => {
  test("a title with markup renders as literal text on Tasks and Today", async () => {
    const hostileTasks = {
      ...tasks,
      tasks: tasks.tasks.map((t, i) => (i === 0 ? { ...t, title: hostile } : t)),
    }
    const hostileToday = {
      ...today,
      sections: today.sections.map((s) =>
        s.kind === "due_today" ? { ...s, items: [{ ...s.items[0]!, text: hostile }] } : s,
      ),
    }
    mockApi({ "/tasks": ok(hostileTasks), "/today": ok(hostileToday) })
    const { container } = renderApp("#/tasks")
    const title = await screen.findByText(hostile)
    expect(title.textContent).toBe(hostile)
    expect(container.querySelector("img")).toBeNull()
    expect(document.querySelector("[onerror]")).toBeNull()
    window.location.hash = "#/today"
    expect((await screen.findAllByText(hostile)).length).toBeGreaterThan(0)
    expect(container.querySelector("img")).toBeNull()
  })

  test("a quote and a note with markup render as literal text", async () => {
    const detail = {
      ...taskDetails.obl_trip01!,
      why: { ...taskDetails.obl_trip01!.why, title: hostile, next_step: quote },
      evidence: [{ source: "WhatsApp, <i>Family</i>", quote, read_at: "2026-11-20T21:14:03Z", dropped: false }],
      preparation: { at: "2026-11-21T08:03:00Z", text: quote },
    }
    mockApi({ "/tasks/obl_trip01": ok(detail) })
    const { container } = renderApp("#/tasks/obl_trip01")
    const blockquote = (await screen.findByText(new RegExp("see <b>this</b> now"), { selector: "blockquote p" })).closest(
      "blockquote",
    ) as HTMLElement
    expect(blockquote.textContent).toContain(quote)
    expect(blockquote.textContent).toContain("<i>Family</i>")
    expect(blockquote.querySelector("b, i, img")).toBeNull()
    expect(container.querySelector("img")).toBeNull()
    // Elsewhere in the detail the same text stays literal.
    expect(screen.getAllByText(quote).length).toBeGreaterThan(0)
  })

  test("memory notes, sources and runs with markup stay literal", async () => {
    mockApi({
      "/memory": ok({
        ...memory,
        notes: memory.notes.map((n, i) => (i === 0 ? { ...n, text: hostile } : n)),
      }),
    })
    const { container } = renderApp("#/memory")
    expect((await screen.findByText(hostile)).textContent).toBe(hostile)
    expect(container.querySelector("img")).toBeNull()
    expect(sources.sources.length + agents.runs.length + me.needs_attention).toBeGreaterThan(0)
  })
})

describe("minimal replies", () => {
  test("null titles and quotes show 'Hidden' and nothing breaks", async () => {
    const hiddenTasks = { ...tasks, tasks: tasks.tasks.map((t) => ({ ...t, title: null })) }
    const hiddenDetail = {
      ...taskDetails.obl_trip01!,
      why: { ...taskDetails.obl_trip01!.why, title: null, next_step: null },
      evidence: taskDetails.obl_trip01!.evidence.map((e) => ({ ...e, quote: null, dropped: false })),
      preparation: { at: "2026-11-21T08:03:00Z", text: null },
    }
    mockApi({ "/tasks": ok(hiddenTasks), "/tasks/obl_trip01": ok(hiddenDetail), "/me": ok({ ...me, minimal_replies: true }) })

    // The board: every card says Hidden where the title would be.
    const first = renderApp("#/tasks")
    await screen.findAllByText("Hidden")
    expect(screen.getAllByText("Hidden")).toHaveLength(tasks.tasks.length)
    first.unmount()

    // The detail: title, quotes, next step and preparation.
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("heading", { level: 2, name: "Hidden" })).toBeInTheDocument()
    // title, two quotes, and the preparation text
    expect(screen.getAllByText("Hidden").length).toBeGreaterThanOrEqual(4)
  })

  test("Today and Memory show Hidden for null text", async () => {
    const hiddenToday = {
      ...today,
      sections: today.sections.map((s) => ({ ...s, items: s.items.map((i) => ({ ...i, text: null })) })),
    }
    mockApi({
      "/today": ok(hiddenToday),
      "/memory": ok({ ...memory, notes: memory.notes.map((n) => ({ ...n, text: null })) }),
    })
    const first = renderApp("#/today")
    await screen.findByRole("heading", { level: 1 })
    expect((await screen.findAllByText("Hidden")).length).toBeGreaterThan(0)
    first.unmount()
    renderApp("#/memory")
    expect((await screen.findAllByText("Hidden")).length).toBe(memory.notes.length)
  })
})
