import { screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { setViewport } from "@/test/environment"
import { mockApi, renderApp } from "@/test/helpers"

// Acceptance 2: the same components lay out as a tab bar on a phone and a sidebar on a desktop.

const places = ["Today", "Chat", "Tasks", "Memory", "More"] // the desktop and tablet order

describe("shell layout", () => {
  test("at 375px the tab bar shows four places and the chat as its centre action, and no sidebar", async () => {
    setViewport(375)
    mockApi()
    const { container } = renderApp("#/today")
    const shell = await screen.findByTestId("shell")
    expect(shell).toHaveAttribute("data-layout", "phone")
    const bar = screen.getByRole("navigation", { name: "Main places" })
    expect(bar).toHaveClass("hy-tabbar")
    expect(within(bar).getAllByRole("link").map((a) => a.textContent)).toEqual(["Today", "Tasks", "Chat", "Memory", "More"])
    expect(within(bar).getByRole("link", { name: "Chat" })).toHaveClass("jc-tab-action")
    expect(container.querySelector(".hy-sidebar")).toBeNull()
    expect(container.querySelector(".hy-nav")).toBeNull()
    // The shell never grows wider than the viewport, so nothing scrolls sideways.
    expect(shell).toHaveClass("w-full", "max-w-full", "overflow-x-clip")
    // Tap targets of 48px: every tab carries the 48px minimum.
    for (const link of within(bar).getAllByRole("link")) expect(link).toHaveClass("min-h-12")
  })

  test("at 1280px the sidebar shows the five places and there is no tab bar", async () => {
    setViewport(1280)
    mockApi()
    const { container } = renderApp("#/today")
    const shell = await screen.findByTestId("shell")
    expect(shell).toHaveAttribute("data-layout", "desktop")
    const side = screen.getByRole("navigation", { name: "Main places" })
    expect(side.closest("aside")).toHaveClass("hy-sidebar")
    expect(within(side).getAllByRole("link").map((a) => a.textContent?.replace(/\d+$/, ""))).toEqual(places)
    expect(container.querySelector(".hy-tabbar")).toBeNull()
  })

  test("between 720px and 1023px a nav bar carries the five places", async () => {
    setViewport(800)
    mockApi()
    const { container } = renderApp("#/today")
    const shell = await screen.findByTestId("shell")
    expect(shell).toHaveAttribute("data-layout", "tablet")
    const bar = screen.getByRole("navigation", { name: "Main places" })
    expect(bar).toHaveClass("hy-nav")
    expect(within(bar).getAllByRole("link")).toHaveLength(5)
    expect(container.querySelector(".hy-sidebar, .hy-tabbar")).toBeNull()
  })

  test("the current place is marked and Today shows what needs attention", async () => {
    mockApi()
    renderApp("#/tasks")
    const side = await screen.findByRole("navigation", { name: "Main places" })
    expect(within(side).getByRole("link", { name: /^Tasks/ })).toHaveAttribute("aria-current", "page")
    expect(await within(side).findByText("3")).toHaveClass("hy-sidebar__count")
  })

  test("the shell reduces motion by the user's setting and is not reduced by default", async () => {
    mockApi()
    renderApp("#/chat")
    const shell = await screen.findByTestId("shell")
    expect(shell).toHaveAttribute("data-motion", "user")
    expect(shell).toHaveAttribute("data-reduced-motion", "false")
  })

  test("a phone can reach a task as a pushed screen with a way back", async () => {
    setViewport(375)
    mockApi()
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })).toBeInTheDocument()
    const back = within(document.getElementById("main") as HTMLElement).getByRole("link", { name: "Tasks" })
    expect(back).toHaveAttribute("href", "#/tasks")
    // Only the detail is on screen; the list is not.
    expect(screen.queryByText("Pay the electricity bill")).toBeNull()
  })

  test("a desktop opens a task as the list's sub-page, as a phone does", async () => {
    mockApi()
    renderApp("#/tasks/obl_trip01")
    expect(await screen.findByRole("heading", { level: 1, name: "Christmas trip to Lisbon" })).toBeInTheDocument()
    expect(screen.queryByText("Pay the electricity bill")).toBeNull()
  })

  test("a tablet-width Today is the computer's: one setup line and one page heading", async () => {
    setViewport(800)
    mockApi()
    renderApp("#/today")
    expect(await screen.findAllByTestId("setup-banner")).toHaveLength(1)
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1)
  })
})
