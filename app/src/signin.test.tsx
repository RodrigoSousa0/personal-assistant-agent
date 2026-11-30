import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { StrictMode } from "react"
import { describe, expect, test } from "vitest"
import { App } from "@/App"
import { startSession } from "@/api/session"
import { me } from "@/api/fixtures"
import { failure, mockApi, ok, renderApp, withFeatures } from "@/test/helpers"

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

  test("a refused login link keeps a token the browser already holds", async () => {
    window.localStorage.setItem("john_session_token", "still-valid")
    window.history.replaceState(null, "", "/#login=old")
    const { calls } = mockApi({ "POST /session": failure(401, "permission_denied", "Sign in with john app.") })
    render(<App bootstrap={startSession()} />)
    await screen.findByTestId("shell")
    expect(screen.queryByText("john app")).toBeNull()
    expect(window.localStorage.getItem("john_session_token")).toBe("still-valid")
    // The reads still go out with that token.
    expect(calls.some((c) => c.path === "/today")).toBe(true)
  })

  test("a refused login link with no token shows the sign-in screen", async () => {
    window.history.replaceState(null, "", "/#login=old")
    mockApi({ "POST /session": failure(401, "permission_denied", "Sign in with john app.") })
    render(<App bootstrap={startSession()} />)
    expect(await screen.findByText("john app")).toBeInTheDocument()
  })

  test("a #login hashchange in a loaded tab is exchanged once and removed", async () => {
    const { calls } = mockApi({ "POST /session": ok({ schema: 1, token: "new-token" }) })
    renderApp("#/today")
    await screen.findByTestId("shell")
    window.location.hash = "#login=fresh-code"
    await waitFor(() => expect(calls.filter((c) => c.method === "POST")).toHaveLength(1))
    await waitFor(() => expect(window.location.hash).toBe(""))
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/session", body: { code: "fresh-code" } },
    ])
    expect(window.localStorage.getItem("john_session_token")).toBe("new-token")
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1)
  })

  test("a login link used in a loaded, signed-out tab signs it in again", async () => {
    let signedOut = true
    mockApi({
      "/me": () => (signedOut ? failure(401, "permission_denied", "Sign in with john app.") : ok(me)),
      "POST /session": () => {
        signedOut = false
        return ok({ schema: 1, token: "t" })
      },
    })
    renderApp("#/today")
    expect(await screen.findByText("john app")).toBeInTheDocument()
    window.location.hash = "#login=fresh"
    expect(await screen.findByTestId("shell")).toBeInTheDocument()
  })

  test("a 401 from a write shows the sign-in screen", async () => {
    mockApi({
      ...withFeatures(["chat", "commands"]),
      "POST /chat/messages": failure(401, "permission_denied", "Sign in with john app."),
    })
    renderApp("#/tasks")
    fireEvent.click((await screen.findAllByRole("button", { name: "Mark done" }))[0] as HTMLElement)
    expect(await screen.findByText("john app")).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByTestId("shell")).toBeNull())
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
