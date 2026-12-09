import { fireEvent, screen, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { inbox, sources, tasks, today } from "@/api/fixtures"
import type { Today } from "@/api/types"
import { setViewport } from "@/test/environment"
import { mockApi, ok, renderApp } from "@/test/helpers"

// DESKUX (owner, 9 Dec 2026): the desktop Today follows the phone's order in one column, and Memory's
// sections fold from their headings and stay folded across visits.

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] })
  vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
})
afterEach(() => {
  vi.useRealTimers()
})

const none = { ...inbox, items: [] }
const healthy = { ...sources, sources: [] }
const sectionsOf = (patch: Record<string, Today["sections"][number]["items"]>): Today => ({
  ...today,
  sections: today.sections.map((s) => ({ ...s, items: patch[s.kind] ?? [] })),
})
const overdueItem = { text: "Renew the passport", task_id: null, action_id: null, at: null }
const dueItem = { text: "Water the plants", task_id: null, action_id: null, at: null }
const heading = (name: RegExp) => screen.getByRole("heading", { name })
const section = (name: RegExp) => heading(name).closest("section") as HTMLElement

describe("desktop Today", () => {
  test("is one column at 1440: no inspector, the focus card first, then Needs you, then the day", async () => {
    setViewport(1440)
    mockApi()
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(screen.queryByTestId("inspector")).toBeNull()
    const column = screen.getByTestId("today-desk")
    const needs = section(/^Needs you/)
    const rail = screen.getByTestId("today-rail")
    for (const part of [card, needs, rail]) expect(column).toContainElement(part)
    expect(card.compareDocumentPosition(needs) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(needs.compareDocumentPosition(rail) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(rail).getByTestId("timeline")).toBeInTheDocument()
  })

  test("a proposal in the focus card says 'coming in the next update' once, not again under Needs you", async () => {
    setViewport(1440)
    mockApi({ "/inbox": ok(none) })
    renderApp("#/today")
    const card = await screen.findByTestId("focus-card")
    expect(card).toHaveAttribute("data-focus", "proposal")
    expect(screen.getAllByText("Some buttons are coming in the next update.")).toHaveLength(1)
    expect(within(card).getByText("Some buttons are coming in the next update.")).toBeInTheDocument()
  })

  test("Overdue and Due today fold from their headings, with counts, and stay folded on the next visit", async () => {
    setViewport(1440)
    mockApi({ "/inbox": ok(none), "/tasks": ok({ ...tasks, tasks: [] }), "/sources": ok(healthy), "/today": ok(sectionsOf({ overdue: [overdueItem, overdueItem], due_today: [dueItem] })) })
    const first = renderApp("#/today")
    await screen.findByTestId("focus-card")
    // The first overdue is in the focus card; the section lists the rest and counts them.
    const overdue = within(section(/^Overdue/)).getByRole("button", { name: /^Overdue/ })
    expect(heading(/^Overdue/)).toHaveTextContent("Overdue1")
    expect(heading(/^Due today/)).toHaveTextContent("Due today1")
    expect(overdue).toHaveAttribute("aria-expanded", "true")
    const body = document.getElementById(overdue.getAttribute("aria-controls") ?? "")
    expect(body).toHaveTextContent("Renew the passport")

    fireEvent.click(overdue)
    expect(overdue).toHaveAttribute("aria-expanded", "false")
    expect(overdue).not.toHaveAttribute("aria-controls")
    expect(within(section(/^Overdue/)).queryByRole("listitem")).toBeNull()
    // Due today is its own fold and stays open.
    expect(within(section(/^Due today/)).getByText("Water the plants")).toBeInTheDocument()
    // Only a section word is kept, never the item's text.
    expect(window.localStorage.getItem("john.folds")).toBe('["today.overdue"]')
    first.unmount()

    renderApp("#/today")
    await screen.findByTestId("focus-card")
    const again = within(section(/^Overdue/)).getByRole("button", { name: /^Overdue/ })
    expect(again).toHaveAttribute("aria-expanded", "false")
    fireEvent.click(again)
    expect(again).toHaveAttribute("aria-expanded", "true")
    expect(within(section(/^Overdue/)).getByText("Renew the passport")).toBeInTheDocument()
    expect(window.localStorage.getItem("john.folds")).toBeNull()
  })

  test("stored folds that are not section words are ignored", async () => {
    window.localStorage.setItem("john.folds", JSON.stringify(["today.overdue", "<script>", 7]))
    setViewport(1440)
    mockApi({ "/inbox": ok(none), "/tasks": ok({ ...tasks, tasks: [] }), "/sources": ok(healthy), "/today": ok(sectionsOf({ overdue: [overdueItem, overdueItem], due_today: [dueItem] })) })
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    expect(within(section(/^Overdue/)).getByRole("button", { name: /^Overdue/ })).toHaveAttribute("aria-expanded", "false")
    fireEvent.click(within(section(/^Due today/)).getByRole("button", { name: /^Due today/ }))
    expect(JSON.parse(window.localStorage.getItem("john.folds") ?? "[]")).toEqual(["today.due", "today.overdue"])
  })
})

describe("Memory sections fold", () => {
  const names = [/^About you/, /^Things to remember/, /^People/, /^Plans/, /^Other things John noted/, /^Facts John keeps/, /^Skills John learned/]

  test("on a desktop every section heading is a disclosure button with a count", async () => {
    setViewport(1440)
    mockApi()
    renderApp("#/memory")
    await screen.findByRole("heading", { level: 2, name: /^About you/ })
    for (const name of names) {
      const button = within(heading(name)).getByRole("button")
      expect(button).toHaveAttribute("aria-expanded", "true")
      expect(heading(name).querySelector(".john-count")).not.toBeNull()
    }
  })

  test("folding hides the rows and is remembered; a search opens every section", async () => {
    setViewport(1440)
    mockApi()
    const first = renderApp("#/memory")
    await screen.findByRole("heading", { level: 2, name: /^About you/ })
    const about = within(heading(/^About you/)).getByRole("button")
    expect(within(section(/^About you/)).getByText("Lives in Kortrijk")).toBeInTheDocument()
    fireEvent.click(about)
    expect(about).toHaveAttribute("aria-expanded", "false")
    expect(within(section(/^About you/)).queryByText("Lives in Kortrijk")).toBeNull()
    expect(window.localStorage.getItem("john.folds")).toBe('["memory.about"]')
    first.unmount()

    renderApp("#/memory")
    await screen.findByRole("heading", { level: 2, name: /^About you/ })
    expect(within(heading(/^About you/)).getByRole("button")).toHaveAttribute("aria-expanded", "false")
    // A match inside a folded section would read as no match: a search shows it, with a plain heading.
    fireEvent.change(screen.getByRole("searchbox", { name: "Search what John knows" }), { target: { value: "Kortrijk" } })
    expect(within(section(/^About you/)).getByText("Lives in Kortrijk")).toBeInTheDocument()
    expect(within(heading(/^About you/)).queryByRole("button")).toBeNull()
    // Clearing the search brings the owner's fold back.
    fireEvent.change(screen.getByRole("searchbox", { name: "Search what John knows" }), { target: { value: "" } })
    expect(within(heading(/^About you/)).getByRole("button")).toHaveAttribute("aria-expanded", "false")
  })

  test("on a phone the sections fold the same way", async () => {
    setViewport(390)
    mockApi()
    renderApp("#/memory")
    await screen.findByRole("heading", { level: 2, name: /^About you/ })
    const people = within(heading(/^People/)).getByRole("button")
    expect(people).toHaveAttribute("aria-expanded", "true")
    expect(within(section(/^People/)).getByText("Lotte")).toBeInTheDocument()
    fireEvent.click(people)
    expect(people).toHaveAttribute("aria-expanded", "false")
    expect(within(section(/^People/)).queryByText("Lotte")).toBeNull()
    expect(window.localStorage.getItem("john.folds")).toBe('["memory.people"]')
  })
})
