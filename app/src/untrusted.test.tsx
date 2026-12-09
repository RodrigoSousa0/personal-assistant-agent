import { act, fireEvent, screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import {
  agents,
  answers,
  approvalCard,
  confirmations,
  inbox,
  me,
  memory,
  sources,
  taskDetails,
  tasks,
  today,
  turnAnswered,
} from "@/api/fixtures"
import { ALL, mockApi, ok, openApproval, openNeed, renderApp, showMemoryList, withFeatures } from "@/test/helpers"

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
      preparation: { at: "2026-11-21T08:03:00Z", text: quote, options: [] },
    }
    mockApi({ "/tasks/obl_trip01": ok(detail) })
    const { container } = renderApp("#/tasks/obl_trip01")
    const blockquote = (await screen.findByText(new RegExp("see <b>this</b> now"), { selector: "blockquote p bdi" })).closest(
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
    await showMemoryList()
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
      preparation: { at: "2026-11-21T08:03:00Z", text: null, options: [] },
    }
    mockApi({ "/tasks": ok(hiddenTasks), "/tasks/obl_trip01": ok(hiddenDetail), "/me": ok({ ...me, minimal_replies: true }) })

    // The board: every card says Hidden where the title would be.
    const first = renderApp("#/tasks")
    await screen.findAllByText("Hidden")
    expect(screen.getAllByText("Hidden")).toHaveLength(tasks.tasks.length)
    first.unmount()

    // The detail: title, quotes, next step and preparation.
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("heading", { level: 1, name: "Hidden" })).toBeInTheDocument()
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

describe("untrusted text in the AD-38 screens", () => {
  const noMarkup = (container: HTMLElement) => {
    expect(container.querySelector("img")).toBeNull()
    expect(document.querySelector("[onerror]")).toBeNull()
  }

  test("a question, a reply and a citation label render as literal text", async () => {
    const turn = {
      ...turnAnswered,
      question: hostile,
      reply: {
        at: "2026-11-24T07:14:09Z",
        text: `${hostile} and <b>bold</b>`,
        citations: [
          { kind: "task" as const, label: hostile, task_id: "obl_trip01" },
          { kind: "note" as const, label: `${hostile} note`, task_id: null },
        ],
      },
    }
    mockApi({ ...withFeatures(["chat"]), "/chat/turns?limit=20": ok({ schema: 1, turns: [turn], more: false }) })
    const { container } = renderApp("#/chat")
    expect((await screen.findAllByText(hostile)).length).toBeGreaterThan(0)
    expect(screen.getByText(`${hostile} and <b>bold</b>`)).toBeInTheDocument()
    expect(screen.getByText(`${hostile} note`)).toBeInTheDocument()
    expect(container.querySelector("b")).toBeNull()
    noMarkup(container)
  })

  test("a preview part on an approval and on a held change renders as literal text", async () => {
    const preview = [
      { t: "fixed" as const, origin: null, text: "Move ", altered: false },
      { t: "quoted" as const, origin: "third_party" as const, text: hostile, altered: false },
    ]
    mockApi({
      ...withFeatures(ALL),
      "/approvals/act_demo01": ok({ ...approvalCard, preview }),
      "/confirmations": ok({ ...confirmations, items: [{ ...confirmations.items[0]!, preview }] }),
    })
    const { container } = renderApp("#/today")
    await openApproval()
    expect((await screen.findAllByText(hostile)).length).toBeGreaterThanOrEqual(1)
    noMarkup(container)
    // The held change's row says it as text too, and so does its card once opened.
    const held = await openNeed(`Move ${hostile}`)
    expect(within(held).getAllByText(hostile).length).toBeGreaterThanOrEqual(1)
    noMarkup(container)
  })

  test("a title in the palette and a hostile preview in the inbox stay text", async () => {
    const hostileTasks = { ...tasks, tasks: tasks.tasks.map((t, i) => (i === 0 ? { ...t, title: hostile } : t)) }
    mockApi({ "/tasks": ok(hostileTasks), "/inbox": ok({ ...inbox, items: [{ ...inbox.items[0]!, preview: hostile }] }) })
    const { container } = renderApp("#/today")
    await screen.findByTestId("focus-card")
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)))
    fireEvent.keyDown(document.body, { key: "k", ctrlKey: true })
    const dialog = await screen.findByRole("dialog")
    fireEvent.change(within(dialog).getByRole("combobox"), { target: { value: "<img" } })
    expect(within(dialog).getAllByRole("option").map((o) => o.textContent)).toEqual([hostile, hostile])
    noMarkup(container)
  })

  test("a hostile line from the router is a toast of literal text", async () => {
    mockApi({
      ...withFeatures(["chat", "commands"]),
      // A command that ran shows the app's own sentence; a refusal shows the router's line.
      "POST /chat/messages": ok({ ...answers.refused, reply: hostile }),
    })
    const { container } = renderApp("#/tasks")
    fireEvent.click((await screen.findAllByRole("button", { name: "Done" }))[0] as HTMLElement)
    expect(await screen.findByText(hostile)).toBeInTheDocument()
    noMarkup(container)
  })
})
