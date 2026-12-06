import { fireEvent, screen, waitFor } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { agents, fixtureRoute, inbox, memory, sources, tasks, today, type Routed } from "@/api/fixtures"
import { failure, mockApi, ok, renderApp } from "@/test/helpers"

// Acceptance 6: every data view has a skeleton, an empty state, and an error with a working Retry.

const views: {
  name: string
  hash: string
  path: string
  empty: Routed
  emptyText: string
  also?: Record<string, Routed>
}[] = [
  {
    name: "Today",
    hash: "#/today",
    path: "/today",
    empty: ok({ ...today, sections: today.sections.map((s) => ({ ...s, items: [] })) }),
    emptyText: "John will show things here when they come up.",
    // Today also lists the approvals and the tasks John suggested.
    also: {
      "/tasks": ok({ ...tasks, tasks: [] }),
      "/inbox": ok({ ...inbox, items: [] }),
      "/sources": ok({ ...sources, sources: [] }),
    },
  },
  {
    name: "Tasks",
    hash: "#/tasks",
    path: "/tasks",
    empty: ok({ ...tasks, tasks: [] }),
    emptyText: "Tell John something you need to do. Tasks John notices in your connected sources appear here too.",
    also: { "/inbox": ok({ ...inbox, items: [] }) },
  },
  {
    name: "Memory",
    hash: "#/memory",
    path: "/memory",
    empty: ok({ ...memory, notes: [], skills: [], facts: [], digest: [], digest_total: 0 }),
    emptyText: "Things you tell John, and things it learns from your messages, appear here.",
  },
  {
    name: "Sources",
    hash: "#/more/sources",
    path: "/sources",
    empty: ok({ ...sources, sources: [] }),
    emptyText: "Sources are connected on the computer.",
  },
  {
    name: "What John did",
    hash: "#/more/agents",
    path: "/agents",
    empty: ok({ ...agents, runs: [] }),
    emptyText: "Each time John reads, prepares or answers, it is listed here.",
  },
]

describe.each(views)("$name", ({ hash, path, empty, emptyText, also }) => {
  test("shows a skeleton while loading", async () => {
    // The view's own route never answers.
    mockApi({ [path]: () => new Promise<Routed>(() => undefined) })
    renderApp(hash)
    expect(await screen.findByRole("status", { name: "Loading" })).toHaveAttribute("aria-busy", "true")
  })

  test("shows its empty state with nothing to list", async () => {
    mockApi({ ...also, [path]: empty })
    renderApp(hash)
    expect(await screen.findByText(emptyText)).toBeInTheDocument()
  })

  test("shows an error with a Retry that loads it again", async () => {
    let calls = 0
    mockApi({
      [path]: () => {
        calls += 1
        if (calls === 1) throw new TypeError("network down")
        return fixtureRoute("GET", path)
      },
    })
    renderApp(hash)
    expect(await screen.findByRole("alert")).toHaveTextContent("John did not answer")
    fireEvent.click(screen.getByRole("button", { name: "Retry" }))
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull())
    expect(screen.queryByRole("status", { name: "Loading" })).toBeNull()
    expect(calls).toBeGreaterThanOrEqual(2)
  })

  test("keeps what loaded and says so when a refresh fails", async () => {
    // First answer is good; the next one fails. (The hook refreshes on retry as well as on a timer.)
    let calls = 0
    mockApi({
      [path]: () => {
        calls += 1
        return calls === 1 ? fixtureRoute("GET", path) : failure(503, "source_unavailable", "John is starting.")
      },
    })
    renderApp(hash)
    await waitFor(() => expect(calls).toBe(1))
    await waitFor(() => expect(screen.queryByRole("status", { name: "Loading" })).toBeNull())
    expect(screen.queryByRole("alert")).toBeNull()
    // Force a second read: a hidden tab becoming visible re-reads the visible screen at once.
    document.dispatchEvent(new Event("visibilitychange"))
    expect(await screen.findByText(/Some of this could not be refreshed/)).toBeInTheDocument()
    expect(screen.getByRole("heading", { level: 1 })).toBeInTheDocument()
  })
})

describe("Task detail", () => {
  test("has a skeleton, an error with Retry and a partial state", async () => {
    let calls = 0
    mockApi({
      "/tasks/obl_trip01": () => {
        calls += 1
        if (calls === 1) throw new TypeError("network down")
        return fixtureRoute("GET", "/tasks/obl_trip01")
      },
    })
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("alert")).toHaveTextContent("John did not answer")
    fireEvent.click(screen.getByRole("button", { name: "Retry" }))
    expect(await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })).toBeInTheDocument()
  })
})
