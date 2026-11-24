import { render, screen } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { App } from "@/App"
import { startSession } from "@/api/session"
import { taskDetails, tasks } from "@/api/fixtures"
import { ErrorBoundary } from "@/components/ErrorBoundary"
import { parseRoute } from "@/lib/route"
import { phasesOn } from "@/screens/TaskDetail"
import { mockApi, ok, renderApp } from "@/test/helpers"

// Fixes after review of APP-2.

describe("login fragment robustness", () => {
  test("a malformed code is removed, never posted, and shows the signed-out screen", async () => {
    window.history.replaceState(null, "", "/#login=%E0%A4%A")
    const { calls } = mockApi()
    render(<App bootstrap={startSession()} />)
    expect(await screen.findByText("john app")).toBeInTheDocument()
    expect(window.location.hash).toBe("")
    expect(calls.filter((c) => c.method === "POST")).toEqual([])
  })

  test.each(["#login=abc&x=1", "#login=a/b", "#login=", "#login", "#login=abc#more"])(
    "%s is stripped from the address and posts nothing",
    async (hash) => {
      window.history.replaceState(null, "", `/${hash}`)
      const { calls } = mockApi()
      await expect(startSession()).resolves.toBe("rejected")
      expect(window.location.hash).toBe("")
      expect(calls.filter((c) => c.method === "POST")).toEqual([])
    },
  )

  test("a bootstrap promise that rejects still renders the signed-out screen", async () => {
    mockApi()
    render(<App bootstrap={Promise.reject(new Error("boom"))} />)
    expect(await screen.findByText("john app")).toBeInTheDocument()
  })
})

describe("broken addresses and crashes", () => {
  test("a malformed task id falls back to the list", () => {
    expect(parseRoute("#/tasks/%E0")).toEqual({ place: "tasks", sub: null })
    expect(parseRoute("#/tasks/obl_x")).toEqual({ place: "tasks", sub: "obl_x" })
  })

  test("the app renders the task list for #/tasks/%E0 instead of a white screen", async () => {
    mockApi()
    renderApp("#/tasks/%E0")
    expect(await screen.findByText("Christmas trip to Lisbon")).toBeInTheDocument()
  })

  test("the boundary shows a calm screen with a Reload button and no error text", () => {
    function Boom(): never {
      throw new Error("secret internal detail")
    }
    const quiet = console.error
    console.error = () => undefined
    try {
      render(
        <ErrorBoundary>
          <Boom />
        </ErrorBoundary>,
      )
    } finally {
      console.error = quiet
    }
    expect(screen.getByText("Something went wrong. Reload John AI.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Reload John AI" })).toBeInTheDocument()
    expect(document.body.textContent).not.toContain("secret internal detail")
  })

  test("a screen that throws on bad data lands on the boundary", async () => {
    const quiet = console.error
    console.error = () => undefined
    mockApi({ "/tasks": ok({ ...tasks, tasks: "not a list" }) })
    try {
      renderApp("#/tasks")
      expect(await screen.findByText("Something went wrong. Reload John AI.")).toBeInTheDocument()
    } finally {
      console.error = quiet
    }
  })
})

describe("phase strip", () => {
  const base = taskDetails.obl_rep01!

  test("not sent is not acted; unknown is; verified needs confirmed", () => {
    const withAction = (outcome: "confirmed" | "known_not_sent" | "unknown" | null) => ({
      ...base,
      actions: [{ ...base.actions[0]!, outcome }],
    })
    expect(phasesOn(withAction("known_not_sent"))).toEqual([true, true, true, false, false])
    expect(phasesOn(withAction("unknown"))).toEqual([true, true, true, true, false])
    expect(phasesOn(withAction("confirmed"))).toEqual([true, true, true, true, true])
    expect(phasesOn(withAction(null))).toEqual([true, true, true, false, false])
  })

  test("is contiguous: a later phase is not lit when an earlier one is empty", () => {
    expect(phasesOn({ ...base, preparation: null })).toEqual([true, true, false, false, false])
    expect(phasesOn({ ...base, history: [], preparation: null })).toEqual([true, false, false, false, false])
  })

  test("the proposed Christmas task has no confirmed action", () => {
    expect(taskDetails.obl_trip01!.actions.some((a) => a.outcome === "confirmed")).toBe(false)
  })
})

describe("tasks in a state with no group", () => {
  test("a closed task is shown under Other on desktop and on a phone", async () => {
    const closed = { ...tasks.tasks[1]!, id: "obl_closed", state: "closed" as const, title: "Old finished thing" }
    mockApi({ "/tasks": ok({ ...tasks, tasks: [...tasks.tasks, closed] }) })
    const view = renderApp("#/tasks")
    const card = await screen.findByText("Old finished thing")
    expect(card.closest("section")).toHaveTextContent("Other")
    expect(screen.getByRole("heading", { level: 2, name: "Other" })).toBeInTheDocument()
    view.unmount()
  })
})
