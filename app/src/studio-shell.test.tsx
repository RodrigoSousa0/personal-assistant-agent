import { fireEvent, screen, within } from "@testing-library/react"
import { afterEach, describe, expect, test, vi } from "vitest"
import { inbox, me, sources, tasks } from "@/api/fixtures"
import { setViewport } from "@/test/environment"
import { mockApi, ok, renderApp } from "@/test/helpers"

// Acceptance 1: the Studio shell on the existing read API.

afterEach(() => {
  vi.useRealTimers()
})

describe("shell and header", () => {
  test("at 375px: five places, Search, no bell and nothing wider than the screen", async () => {
    setViewport(375)
    mockApi()
    renderApp("#/today")
    const shell = await screen.findByTestId("shell")
    const bar = screen.getByRole("navigation", { name: "Main places" })
    expect(within(bar).getAllByRole("link").map((a) => a.textContent)).toEqual([
      "Today",
      "Tasks",
      "Chat",
      "Memory",
      "More",
    ])
    const tools = screen.getByRole("toolbar", { name: "Tools" })
    // A phone's bar holds at most two actions (MobileShell); the theme is in More > Settings.
    expect(within(tools).getAllByRole("button").map((b) => b.getAttribute("aria-label"))).toEqual(["Search"])
    expect(screen.queryByRole("button", { name: /bell|remind|notification/i })).toBeNull()
    expect(shell).toHaveClass("w-full", "max-w-full", "overflow-x-clip")
    // Tap targets of 48px on a phone.
    for (const button of within(tools).getAllByRole("button")) expect(button.className).toMatch(/min-h-12|size-12/)
  })

  test("at 1280px the places are in the sidebar and the tools are in the header", async () => {
    setViewport(1280)
    mockApi()
    const { container } = renderApp("#/today")
    await screen.findByTestId("shell")
    expect(container.querySelector(".hy-sidebar")).not.toBeNull()
    expect(container.querySelector(".hy-tabbar")).toBeNull()
    expect(within(screen.getByTestId("header")).getByRole("button", { name: "Search" })).toBeInTheDocument()
    // The shortcut hint is part of the Search button on a desktop.
    expect(within(screen.getByTestId("header")).getByText(/^(Ctrl K|⌘K)$/)).toBeInTheDocument()
  })

  test("the greeting follows the owner-zone hour: 21:30Z on 24 Nov is 22:30 in Brussels", async () => {
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date("2026-11-24T21:30:00Z"))
    mockApi()
    const first = renderApp("#/today")
    expect(await screen.findByText("Good evening")).toBeInTheDocument()
    first.unmount()

    mockApi({ "/me": ok({ ...me, language: "pt" }) })
    renderApp("#/today")
    expect(await screen.findByText("Boa noite")).toBeInTheDocument()
  })

  test("a morning in the zone says morning, even when the browser's own hour is another", async () => {
    // 07:30Z is 08:30 in Brussels.
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date("2026-11-24T07:30:00Z"))
    mockApi()
    renderApp("#/today")
    expect(await screen.findByText("Good morning")).toBeInTheDocument()
  })

  test("the title says how many things need the owner and the tab title carries the count", async () => {
    mockApi()
    const first = renderApp("#/today")
    expect(await screen.findByRole("heading", { level: 1, name: "3 things need you" })).toBeInTheDocument()
    expect(document.title).toBe("(3) John AI")
    first.unmount()

    // The count is the length of the Needs you list: nothing waiting means none.
    mockApi({
      "/inbox": ok({ ...inbox, items: [] }),
      "/tasks": ok({ ...tasks, tasks: [] }),
      "/sources": ok({ ...sources, sources: [] }),
    })
    renderApp("#/today")
    expect(await screen.findByRole("heading", { level: 1, name: "You are all caught up" })).toBeInTheDocument()
    expect(document.title).toBe("John AI")
  })

  test("the header shows the date in the owner's zone and John's state", async () => {
    mockApi()
    renderApp("#/today")
    const header = await screen.findByTestId("header")
    expect(await within(header).findByText("Tue 24 Nov")).toBeInTheDocument()
    expect(within(header).getByText(/John is running · on this computer/)).toBeInTheDocument()
  })

  test("the theme tool switches dusk and day and keeps the choice for this viewer", async () => {
    mockApi()
    renderApp("#/today")
    fireEvent.click(await screen.findByRole("button", { name: "Switch theme" }))
    expect(document.documentElement.dataset.theme).toBe("day")
    expect(window.localStorage.getItem("john.theme")).toBe("day")
  })

  test("Refresh in the search list reads the visible screen again; the header has no Refresh button", async () => {
    const { calls } = mockApi()
    renderApp("#/today")
    await screen.findByRole("heading", { level: 1, name: "3 things need you" })
    expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull()
    const before = calls.filter((c) => c.path === "/today").length
    fireEvent.keyDown(document.body, { key: "k", ctrlKey: true })
    fireEvent.click(await screen.findByRole("option", { name: "Refresh" }))
    await vi.waitFor(() => expect(calls.filter((c) => c.path === "/today").length).toBeGreaterThan(before))
  })

  test("a pushed screen hides the page title and keeps the tools", async () => {
    setViewport(375)
    mockApi()
    renderApp("#/tasks/obl_trip01")
    await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1)
    expect(screen.getByRole("button", { name: "Search" })).toBeInTheDocument()
  })
})
