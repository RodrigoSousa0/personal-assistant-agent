import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { approvalCard } from "@/api/fixtures"
import { setViewport } from "@/test/environment"
import { ALL, mockApi, ok, posts, renderApp, withFeatures } from "@/test/helpers"

// APP-9 change 7: Today has one count, one "Ask John" button instead of a second composer, and on a
// phone the decisions come before the glance and an approval opens as a full-height sheet.

describe("Ask John on Today", () => {
  test("a desktop has no Ask John button on Today: the sidebar and the Chat tab are the way", async () => {
    setViewport(1280)
    mockApi(withFeatures(["chat"]))
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    expect(screen.queryByRole("button", { name: "Ask John" })).toBeNull()
    expect(screen.getByRole("button", { name: /Ask John something/ })).toBeInTheDocument()
  })

  test("on a phone the tab bar's centre action opens the chat with its box focused, and sends nothing by itself", async () => {
    setViewport(390)
    const { calls } = mockApi(withFeatures(["chat"]))
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    expect(screen.queryByRole("textbox")).toBeNull()
    expect(screen.queryByRole("button", { name: "Ask John" })).toBeNull()
    const bar = screen.getByRole("navigation", { name: "Main places" })
    const action = within(bar).getByRole("link", { name: "Chat" })
    expect(action).toHaveAttribute("href", "#/chat")
    fireEvent.click(action)
    // jsdom does not follow a hash link; the browser would, so the test does.
    window.location.hash = "#/chat"
    expect(window.location.hash).toBe("#/chat")
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Message John" })).toHaveFocus())
    expect(posts(calls)).toEqual([])
  })
})

describe("Today on a phone", () => {
  test("the decision comes first, then what is coming up, and no full timeline", async () => {
    setViewport(390)
    mockApi()
    renderApp("#/today")
    const focus = await screen.findByTestId("focus-card")
    const coming = await screen.findByRole("region", { name: "Coming up" })
    expect(focus.compareDocumentPosition(coming) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // A glance, not a feed: no full timeline and at most three timed rows.
    expect(screen.queryByTestId("timeline")).toBeNull()
    expect(within(coming).queryAllByRole("listitem").length).toBeLessThanOrEqual(3)
  })

  test("an approval opens as a full-height sheet, not inside the focus card, and Escape closes it", async () => {
    setViewport(390)
    mockApi({ ...withFeatures(ALL), "/approvals/act_demo01": ok(approvalCard) })
    renderApp("#/today")
    const focus = await screen.findByTestId("focus-card")
    fireEvent.click(within(focus).getByRole("button", { name: /^Answer/ }))
    const sheet = await screen.findByTestId("approval-sheet")
    expect(sheet).toHaveAttribute("role", "dialog")
    expect(await within(sheet).findByTestId("approval-card")).toBeInTheDocument()
    expect(within(focus).queryByTestId("approval-card")).toBeNull()
    fireEvent.keyDown(sheet, { key: "Escape" })
    expect(screen.queryByTestId("approval-sheet")).toBeNull()
  })
})
