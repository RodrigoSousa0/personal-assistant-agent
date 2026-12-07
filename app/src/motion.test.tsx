import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { sources } from "@/api/fixtures"
import { navigate, hrefFor } from "@/lib/route"
import { setViewport } from "@/test/environment"
import { mockApi, ok, renderApp } from "@/test/helpers"

// UI-MOTION: the motion adapted from ObsidianUI (active-sessions, status-bars, dashboard-shell).
// jsdom has no layout, so these pin the structure the motion relies on and the focus it moves.

describe("the active-place indicator", () => {
  test("the sidebar has one pill, inside the current place, and it follows the route", async () => {
    mockApi()
    renderApp("#/today")
    const nav = await screen.findByRole("navigation", { name: "Main places" })
    const pills = () => nav.querySelectorAll(".jc-nav-pill")
    expect(pills()).toHaveLength(1)
    expect(pills()[0]?.closest("a")).toHaveAttribute("aria-current", "page")
    expect(pills()[0]?.closest("a")).toHaveAttribute("href", "#/today")
    act(() => navigate(hrefFor("tasks")))
    await waitFor(() => expect(pills()[0]?.closest("a")).toHaveAttribute("href", "#/tasks"))
    expect(pills()).toHaveLength(1)
  })

  test("the phone tab bar has one pill, behind the current tab's icon", async () => {
    setViewport(375)
    mockApi()
    renderApp("#/tasks")
    const nav = await screen.findByRole("navigation", { name: "Main places" })
    const pills = nav.querySelectorAll(".jc-tab-pill")
    expect(pills).toHaveLength(1)
    const tab = pills[0]?.closest("a")
    expect(tab).toHaveAttribute("aria-current", "page")
    expect(tab).toHaveAccessibleName("Tasks")
    expect(pills[0]).toHaveAttribute("aria-hidden", "true")
  })
})

describe("Sources health", () => {
  test("one segment per source, grouped by state, and the counts in words", async () => {
    mockApi()
    renderApp("#/more/sources")
    const health = await screen.findByTestId("source-health")
    const bar = health.querySelector(".jc-health__bar") as HTMLElement
    expect(bar).toHaveAttribute("aria-hidden", "true")
    const states = [...bar.children].map((seg) => seg.getAttribute("data-state"))
    expect(states).toEqual(["ok", "paused", "failing"])
    expect(within(health).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Working · 1",
      "Paused · 1",
      "Needs fixing · 1",
    ])
  })

  test("a state with no source is left out of the legend", async () => {
    mockApi({ "/sources": ok({ ...sources, sources: sources.sources.map((s) => ({ ...s, state: "ok" })) }) })
    renderApp("#/more/sources")
    const health = await screen.findByTestId("source-health")
    expect(within(health).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Working · 3"])
  })
})

describe("Devices: the Remove question", () => {
  test("Remove moves focus to Cancel, and Cancel puts it back on Remove", async () => {
    mockApi()
    renderApp("#/more/devices")
    fireEvent.click(await screen.findByRole("button", { name: "Remove Old tablet" }))
    const confirm = screen.getByRole("group", { name: "Remove Old tablet" })
    expect(within(confirm).getByRole("button", { name: "Cancel" })).toHaveFocus()
    fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }))
    await waitFor(() => expect(screen.getByRole("button", { name: "Remove Old tablet" })).toHaveFocus())
  })
})

describe("Simpler look stills motion", () => {
  test("with Simpler look on, the shell runs with motion reduced even when the system does not ask", async () => {
    window.localStorage.setItem("john.solid", "1")
    try {
      mockApi()
      renderApp("#/today")
      const shell = await screen.findByTestId("shell")
      expect(shell).toHaveAttribute("data-motion", "always")
      expect(shell).toHaveAttribute("data-reduced-motion", "true")
    } finally {
      window.localStorage.removeItem("john.solid")
    }
  })

  test("without it, motion follows the system", async () => {
    mockApi()
    renderApp("#/today")
    const shell = await screen.findByTestId("shell")
    expect(shell).toHaveAttribute("data-motion", "user")
    expect(shell).toHaveAttribute("data-reduced-motion", "false")
  })
})
