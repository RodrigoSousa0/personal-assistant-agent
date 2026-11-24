import { render, screen, waitFor } from "@testing-library/react"
import { StrictMode } from "react"
import { describe, expect, test } from "vitest"
import { App } from "@/App"
import { startSession } from "@/api/session"
import { failure, mockApi } from "@/test/helpers"

// Acceptance 3: the one-time login fragment, and what a 401 leads to.

describe("sign-in", () => {
  test("a #login fragment is posted exactly once and removed from the address", async () => {
    window.history.replaceState(null, "", "/#login=abc")
    const { calls } = mockApi()
    // StrictMode renders effects twice; the exchange still happens once, before React renders.
    render(
      <StrictMode>
        <App bootstrap={startSession()} />
      </StrictMode>,
    )
    await screen.findByTestId("shell")
    const posts = calls.filter((c) => c.method === "POST")
    expect(posts).toEqual([{ method: "POST", path: "/session", body: { code: "abc" } }])
    expect(window.location.hash).toBe("")
    expect(window.location.href).not.toContain("login")
  })

  test("the fragment is removed even when the code is refused", async () => {
    window.history.replaceState(null, "", "/#login=old")
    mockApi({ "/session": failure(401, "permission_denied", "Sign in with john app.") })
    render(<App bootstrap={startSession()} />)
    expect(await screen.findByText("john app")).toBeInTheDocument()
    expect(window.location.hash).toBe("")
  })

  test("the fragment is removed even when the server cannot be reached", async () => {
    window.history.replaceState(null, "", "/#login=abc")
    mockApi({
      "/session": () => {
        throw new TypeError("network down")
      },
    })
    render(<App bootstrap={startSession()} />)
    expect(await screen.findByText("john app")).toBeInTheDocument()
    expect(window.location.hash).toBe("")
  })

  test("no fragment means no post", async () => {
    const { calls } = mockApi()
    render(<App bootstrap={startSession()} />)
    await screen.findByTestId("shell")
    expect(calls.filter((c) => c.method === "POST")).toEqual([])
  })

  test("a 401 from any later call shows the 'run john app' screen with no form", async () => {
    mockApi({ "/tasks": failure(401, "permission_denied", "Sign in with john app.") })
    window.location.hash = "#/tasks"
    render(<App />)
    const body = await screen.findByText("john app")
    expect(body.closest("p")).toHaveTextContent("Open John AI from your computer: run john app.")
    expect(document.querySelector("form, input, textarea")).toBeNull()
    await waitFor(() => expect(screen.queryByTestId("shell")).toBeNull())
  })
})
