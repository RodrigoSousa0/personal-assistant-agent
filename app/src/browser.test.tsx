import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { beforeEach, describe, expect, test } from "vitest"
import { me, resetSetupFixtures, setupHeld } from "@/api/fixtures"
import { setupTiming } from "@/api/setup"
import { mockApi, ok, posts, renderApp, type Call } from "@/test/helpers"

// BROWSER-2 (AD-42): the Setup screen for sites John watches, against the fixtures.

const held = { "/confirmations": () => ok({ schema: 1, items: [...setupHeld] }) }
const setupCalls = (calls: Call[]) => calls.filter((c) => c.path.startsWith("/setup"))
const row = async (id: string) => within(await screen.findByTestId(`site-${id}`))

beforeEach(() => {
  resetSetupFixtures()
  setupTiming.pollMs = 1
})

describe("the sites list", () => {
  test("the Setup hub has the fifth row apart from the four essentials", async () => {
    mockApi()
    renderApp("#/more/setup")
    const nav = await screen.findByRole("navigation", { name: "School and other sites" })
    expect(within(nav).getByRole("link", { name: /School and other sites/ })).toHaveAttribute("href", "#/more/setup/browser")
    expect(within(await screen.findByTestId("setup-essentials")).queryByText("School and other sites")).toBeNull()
  })

  test("only a site whose page changed tells the owner the next step", async () => {
    mockApi()
    renderApp("#/more/setup/browser")
    const planner = await row("site_planner")
    expect(planner.getByTestId("site-changed-next")).toHaveTextContent("Save the page (Ctrl+S, 'Webpage, complete') and send it to the developer")
    expect(planner.getByTestId("site-changed-next")).toHaveTextContent("keeps trying at each pass")
    for (const id of ["site_leho", "site_portal", "site_thesis"]) expect((await row(id)).queryByTestId("site-changed-next")).toBeNull()
  })

  test("each site shows its name, host and one plain line for its state, with the four controls", async () => {
    mockApi()
    renderApp("#/more/setup/browser")
    const leho = await row("site_leho")
    expect(leho.getByText("Leho")).toBeInTheDocument()
    expect(leho.getByText("leho.howest.be")).toBeInTheDocument()
    expect(leho.getByTestId("site-status").textContent).toMatch(/^Reading fine · 6 deadlines · checked \d\d:\d\d$/)
    for (const name of ["Sign in: Leho", "Check now: Leho", "Remove: Leho"]) expect(leho.getByRole("button", { name })).toBeEnabled()
    expect(leho.getByRole("switch", { name: /Watch for deadlines/ })).toBeChecked()
    expect((await row("site_portal")).getByTestId("site-status")).toHaveTextContent("Signed out — sign in again")
    expect((await row("site_planner")).getByTestId("site-status")).toHaveTextContent("The page changed — John can't read it yet")
    const thesis = await row("site_thesis")
    expect(thesis.getByTestId("site-status")).toHaveTextContent("Not read yet")
    expect(thesis.getByRole("switch")).not.toBeChecked()
    // One accent: only the next thing to do (sign in again) is primary, besides adding a site.
    expect(document.querySelectorAll(".hy-btn--primary")).toHaveLength(2)
    // John never asks for the password, said once.
    expect(screen.getAllByText("John never asks for your password. You sign in yourself.")).toHaveLength(1)
  })
})

describe("adding a site", () => {
  test("opens the card with one plain sentence above it, and nothing is sent before Yes", async () => {
    const { calls } = mockApi(held)
    renderApp("#/more/setup/browser")
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Notes site" } })
    const address = screen.getByLabelText("Web address")
    expect(address).toHaveAttribute("placeholder", "e.g. leho.howest.be")
    expect(screen.getByText("John reads the deadlines on this site and adds them to your tasks")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Add this site" })).toBeDisabled()
    fireEvent.change(address, { target: { value: " notes.example.org " } })
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Add this site" }))
    })
    expect(await screen.findByTestId("confirmation-card")).toHaveTextContent("notes.example.org")
    expect(screen.getByTestId("held-what")).toHaveTextContent("John will open notes.example.org on this computer")
    expect(posts(calls).map((c) => [c.path, c.body])).toEqual([
      ["/setup/browser/sites", { name: "Notes site", host: "notes.example.org", family: "course_deadlines" }],
    ])
    expect(screen.queryByText("Notes site", { selector: "b" })).toBeNull()
  })
})

describe("signing in", () => {
  test("polls the job, says a window opened while it waits, and never asks for a password", async () => {
    setupTiming.pollMs = 15
    let polls = 0
    const { calls } = mockApi({
      "/setup/jobs/job_browser_sign_in_1": () => {
        polls += 1
        const done = polls > 4
        return ok({ schema: 1, job_id: "job_browser_sign_in_1", kind: "browser_sign_in", state: done ? "done" : "running", detail: null, result: done ? {} : null })
      },
    })
    renderApp("#/more/setup/browser")
    const portal = await row("site_portal")
    await act(async () => {
      fireEvent.click(portal.getByRole("button", { name: "Sign in: Course portal" }))
    })
    expect(portal.getByRole("button", { name: "Sign in: Course portal" })).toHaveTextContent("Opening the window…")
    expect(await portal.findByText("A window opened on your computer. Sign in there, then close it.")).toBeInTheDocument()
    expect(await portal.findByText(/The window is closed/)).toBeInTheDocument()
    expect(portal.queryByText("A window opened on your computer. Sign in there, then close it.")).toBeNull()
    expect(calls.filter((c) => c.path === "/setup/jobs/job_browser_sign_in_1").length).toBeGreaterThanOrEqual(5)
    expect(posts(calls).map((c) => [c.path, c.body])).toEqual([["/setup/browser/sites/site_portal/sign-in", undefined]])
    expect(document.querySelector("input[type=password]")).toBeNull()
  })
})

describe("watching and checking", () => {
  test("the switch sends {on}", async () => {
    const { calls } = mockApi()
    renderApp("#/more/setup/browser")
    const leho = await row("site_leho")
    await act(async () => {
      fireEvent.click(leho.getByRole("switch", { name: /Watch for deadlines/ }))
    })
    await waitFor(() => expect(leho.getByRole("switch")).not.toBeChecked())
    expect(posts(calls).map((c) => [c.path, c.body])).toEqual([["/setup/browser/sites/site_leho/watch", { on: false }]])
  })

  test("Check now shows the result, and the line follows it", async () => {
    mockApi()
    renderApp("#/more/setup/browser")
    const thesis = await row("site_thesis")
    await act(async () => {
      fireEvent.click(thesis.getByRole("button", { name: "Check now: Thesis desk" }))
    })
    expect(await thesis.findByText("Checked: 4 deadlines found")).toBeInTheDocument()
    await waitFor(() => expect(thesis.getByTestId("site-status").textContent).toMatch(/^Reading fine · 4 deadlines/))
  })

  test("a site that cannot be read says why, in the same plain words", async () => {
    mockApi()
    renderApp("#/more/setup/browser")
    const planner = await row("site_planner")
    await act(async () => {
      fireEvent.click(planner.getByRole("button", { name: "Check now: Study planner" }))
    })
    expect(await planner.findByRole("status")).toHaveTextContent("The page changed — John can't read it yet")
  })
})

describe("removing a site", () => {
  test("opens the card, and the site stays until Yes", async () => {
    const { calls } = mockApi(held)
    renderApp("#/more/setup/browser")
    const leho = await row("site_leho")
    await act(async () => {
      fireEvent.click(leho.getByRole("button", { name: "Remove: Leho" }))
    })
    expect(await screen.findByTestId("confirmation-card")).toHaveTextContent(/Remove the site.*Leho.*\(leho\.howest\.be\)/) // the origin line sits under the quote
    expect(screen.getByTestId("held-what")).toHaveTextContent("John stops reading Leho and deletes the sign-in it kept on this computer.")
    expect(calls.filter((c) => c.method === "DELETE").map((c) => c.path)).toEqual(["/setup/browser/sites/site_leho"])
    expect(posts(calls)).toEqual([])
    expect(screen.getByTestId("site-site_leho")).toBeInTheDocument()
  })
})

describe("on a paired phone", () => {
  test("the screen only says to do it on the computer, and no setup request is made", async () => {
    const { calls } = mockApi({ "/me": ok({ ...me, origin: "lan" }) })
    renderApp("#/more/setup/browser")
    expect(await screen.findByText("Do this on the computer. Setup only opens there.")).toBeInTheDocument()
    await act(async () => new Promise((resolve) => window.setTimeout(resolve, 50)))
    expect(screen.queryByRole("button", { name: /Sign in/ })).toBeNull()
    expect(screen.queryByRole("switch")).toBeNull()
    expect(setupCalls(calls)).toEqual([])
  })
})

describe("More → Sources", () => {
  test("a watched site is listed like any source, with a plain state", async () => {
    mockApi({
      "/sources": ok({
        schema: 1,
        sources: [
          { name: "Leho", state: "ok", last_sync_at: "2026-11-24T07:55:00Z", next_due_at: null, problem: null, fix: null },
          { name: "Course portal", state: "failing", last_sync_at: null, next_due_at: null, problem: "Signed out", fix: "Open Setup, School and other sites, and press Sign in." },
        ],
      }),
    })
    renderApp("#/more/sources")
    const list = within(await screen.findByRole("region", { name: "Sources" }))
    expect(list.getByText("Leho")).toBeInTheDocument()
    expect(list.getByText("Working")).toBeInTheDocument()
    expect(list.getByText("Signed out")).toBeInTheDocument()
  })
})
