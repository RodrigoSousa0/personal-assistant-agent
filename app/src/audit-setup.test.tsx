import { act, fireEvent, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, test } from "vitest"
import { pairDevice } from "@/api/client"
import { fixtureRoute, pairing, resetSetupFixtures, setupHeld } from "@/api/fixtures"
import { readDevice } from "@/api/device"
import { setupTiming } from "@/api/setup"
import { valueText } from "@/lib/format"
import { failure, mockApi, ok, posts, renderApp, type Call } from "@/test/helpers"

// The setup, devices and task detail audit: the failure paths each fix closes.

const held = { "/confirmations": () => ok({ schema: 1, items: [...setupHeld] }) }
const polls = (calls: Call[]) => calls.filter((c) => c.path.startsWith("/setup/jobs/"))

beforeEach(() => {
  resetSetupFixtures()
  setupTiming.pollMs = 1
})

describe("pairing keeps what it had when it fails", () => {
  test("a refused /pair leaves the older token in place and stores no device", async () => {
    window.localStorage.setItem("john_session_token", "tok_older")
    mockApi({ "POST /pair": failure(400, "invalid_input", "No.") })
    await expect(pairDevice("ABC123", new Uint8Array(32).fill(1), "Phone")).rejects.toBeTruthy()
    expect(window.localStorage.getItem("john_session_token")).toBe("tok_older")
    expect(readDevice()).toBeNull()
  })

  test("an answer without a token is a failure even when storage holds an older one", async () => {
    window.localStorage.setItem("john_session_token", "tok_older")
    mockApi({ "POST /pair": ok({ schema: 1, device_id: "dev_new01" }) })
    await expect(pairDevice("ABC123", new Uint8Array(32).fill(1), "Phone")).rejects.toBeTruthy()
    expect(readDevice()).toBeNull()
  })

  test("leaving Devices with a code open ends it on the server", async () => {
    const { calls } = mockApi({ "POST /devices/pairing": ok(pairing) })
    const view = renderApp("#/more/devices")
    fireEvent.click(await screen.findByRole("button", { name: "Pair a phone" }))
    await screen.findByTestId("pairing")
    view.unmount()
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE" && c.path === "/devices/pairing")).toBe(true))
  })

  test("leaving Devices with no code open sends no DELETE", async () => {
    const { calls } = mockApi()
    const view = renderApp("#/more/devices")
    await screen.findByRole("button", { name: "Pair a phone" })
    view.unmount()
    await act(async () => new Promise((resolve) => window.setTimeout(resolve, 20)))
    expect(calls.some((c) => c.method === "DELETE")).toBe(false)
  })

  test("no home-network address says so, not that John is not running", async () => {
    mockApi({ "POST /devices/pairing": failure(503, "source_unavailable", "No home network.") })
    renderApp("#/more/devices")
    fireEvent.click(await screen.findByRole("button", { name: "Pair a phone" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("not on a home network")
    expect(screen.queryByText(/Check that John is running/)).toBeNull()
  })

  test("a pairing that fails for another reason still says to check John", async () => {
    mockApi({ "POST /devices/pairing": failure(409, "invalid_input", "Too many.") })
    renderApp("#/more/devices")
    fireEvent.click(await screen.findByRole("button", { name: "Pair a phone" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("Check that John is running")
  })

  test("two quick taps on Pair a phone start one pairing", async () => {
    const { calls } = mockApi({ "POST /devices/pairing": ok(pairing) })
    renderApp("#/more/devices")
    const button = await screen.findByRole("button", { name: "Pair a phone" })
    act(() => {
      fireEvent.click(button)
      fireEvent.click(button)
    })
    await screen.findByTestId("pairing")
    expect(posts(calls).filter((c) => c.path === "/devices/pairing")).toHaveLength(1)
  })
})

describe("a setup job survives a dropped poll", () => {
  test("one failed poll, then good ones: the job still finishes", async () => {
    let failedOnce = false
    const { calls } = mockApi({
      "/setup/jobs/job_doctor_1": (call) => {
        if (!failedOnce) {
          failedOnce = true
          return failure(503, "source_unavailable", "")
        }
        return fixtureRoute(call.method, call.path, call.body)
      },
    })
    renderApp("#/more/setup/doctor")
    fireEvent.click(await screen.findByRole("button", { name: "Run the checks" }))
    expect(await screen.findByRole("list", { name: "Check results" })).toBeInTheDocument()
    expect(screen.queryByRole("alert")).toBeNull()
    expect(polls(calls).length).toBeGreaterThan(1)
  })

  test("three failed polls in a row give up and say so", async () => {
    const { calls } = mockApi({ "/setup/jobs/job_doctor_1": failure(503, "source_unavailable", "") })
    renderApp("#/more/setup/doctor")
    fireEvent.click(await screen.findByRole("button", { name: "Run the checks" }))
    expect(await screen.findByRole("alert")).toBeInTheDocument()
    const sent = polls(calls).length
    await act(async () => new Promise((resolve) => window.setTimeout(resolve, 30)))
    expect(polls(calls).length).toBe(sent)
    expect(screen.queryByRole("list", { name: "Check results" })).toBeNull()
  })
})

describe("setup forms send once and say what is wrong", () => {
  test("a double submit of Add a program sends one POST", async () => {
    const { calls } = mockApi(held)
    renderApp("#/more/setup/mcp")
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "notes" } })
    fireEvent.change(screen.getByLabelText("Command"), { target: { value: "notes-server" } })
    const button = screen.getByRole("button", { name: "Add a program" })
    await act(async () => {
      fireEvent.click(button)
      fireEvent.click(button)
    })
    await screen.findByTestId("confirmation-card")
    expect(posts(calls).filter((c) => c.path.startsWith("/setup"))).toHaveLength(1)
  })

  test("the failing MCP field is the one marked invalid, and only it", async () => {
    const { calls } = mockApi(held)
    renderApp("#/more/setup/mcp")
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "notes" } })
    fireEvent.change(screen.getByLabelText("Command"), { target: { value: "" } })
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Add a program" }))
    })
    const command = screen.getByLabelText("Command")
    expect(command).toHaveAttribute("aria-invalid", "true")
    expect(screen.getByLabelText("Name")).not.toHaveAttribute("aria-invalid")
    const problem = document.getElementById(command.getAttribute("aria-describedby")?.split(" ").find((d) => d.endsWith("-invalid")) ?? "")
    expect(problem?.textContent).not.toBe("")
    expect(posts(calls).filter((c) => c.path.startsWith("/setup"))).toEqual([])
  })

  test("more than three other addresses: the screen says how many are left out", async () => {
    mockApi()
    renderApp("#/more/setup/browser")
    fireEvent.change(await screen.findByLabelText("Other addresses (optional)"), { target: { value: "a.example b.example c.example d.example e.example" } })
    expect(screen.getByTestId("assets-left-out")).toHaveTextContent("2 more will be left out")
  })

  test("three addresses or fewer: no warning", async () => {
    mockApi()
    renderApp("#/more/setup/browser")
    fireEvent.change(await screen.findByLabelText("Other addresses (optional)"), { target: { value: "a.example b.example" } })
    expect(screen.queryByTestId("assets-left-out")).toBeNull()
  })

  test("the disconnect sentence keeps what was asked when the checkbox changes after", async () => {
    mockApi(held)
    renderApp("#/more/setup/google")
    const box = await screen.findByLabelText("Also remove the Google sign-in from this computer")
    fireEvent.click(box)
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }))
    await screen.findByTestId("confirmation-card")
    fireEvent.click(box)
    expect(screen.getByTestId("held-what")).toHaveTextContent("removes the Google sign-in from this computer")
  })
})

describe("small display fixes", () => {
  test("a timed value reads as day and time, never raw ISO", () => {
    const text = valueText("2026-12-24T14:00:00Z", "Europe/Brussels")
    expect(text).toBe("Thu 24 Dec, 15:00")
    expect(valueText("2026-12-24", "Europe/Brussels")).toBe("Thu 24 Dec")
    expect(valueText("Lisbon", "Europe/Brussels")).toBe("Lisbon")
  })
})
