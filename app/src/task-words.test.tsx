import { screen } from "@testing-library/react"
import { expect, test } from "vitest"
import { taskDetails } from "@/api/fixtures"
import { mockApi, ok, renderApp } from "@/test/helpers"

// The history reasons and reminder states are the backend's own codes; the page says them in words.
test("the history and reminders say what happened in words, never a code", async () => {
  const trip = taskDetails.obl_trip01!
  const detail = {
    ...trip,
    history: [
      { at: "2026-11-19T10:00:05Z", revision: 1, state: "proposed", reason: "created" },
      { at: "2026-11-19T11:00:00Z", revision: 2, state: "active", reason: "owner_accepted" },
      { at: "2026-11-19T12:00:00Z", revision: 3, state: "waiting", reason: "owner_waiting" },
      { at: "2026-11-19T13:00:00Z", revision: 4, state: "done", reason: "owner_completed" },
    ],
    reminders: [{ at: "2026-11-20T07:00:00Z", state: "done" }],
  }
  mockApi({ "/tasks/obl_trip01": ok(detail) })
  renderApp("#/tasks/obl_trip01")
  expect(await screen.findByText("You chose to track it")).toBeInTheDocument()
  expect(screen.getByText("You set it to wait")).toBeInTheDocument()
  expect(screen.getByText("You marked it done")).toBeInTheDocument()
  expect(screen.getByText("Reminder: Sent")).toBeInTheDocument()
  expect(screen.queryByText(/owner /)).toBeNull()
})

test("a sent notice proves Acted and Verified by its own date, not 'Not proven yet'", async () => {
  const trip = taskDetails.obl_trip01!
  const detail = {
    ...trip,
    preparation: null,
    actions: [
      { id: "act_1", label: "Tell you", state: "confirmed", outcome: "confirmed", at: "2026-11-20T08:31:45Z", receipt: "read back from the provider", payload_hash: "sha256:" + "a".repeat(64) },
    ],
  }
  mockApi({ "/tasks/obl_trip01": ok(detail) })
  renderApp("#/tasks/obl_trip01")
  await screen.findAllByText("Tell you")
  expect(screen.queryByText("Not proven yet")).toBeNull()
})

test("a finished or suggested task does not say John is keeping track of it", async () => {
  const trip = taskDetails.obl_trip01!
  mockApi({ "/tasks/obl_trip01": ok({ ...trip, why: { ...trip.why, state: "closed" } }) })
  renderApp("#/tasks/obl_trip01")
  expect(await screen.findByText("This is done")).toBeInTheDocument()
  expect(screen.queryByText("John is keeping track of this")).toBeNull()
})

test("an undated task says it has no date yet, in the app's words", async () => {
  const trip = taskDetails.obl_trip01!
  mockApi({ "/tasks/obl_trip01": ok({ ...trip, why: { ...trip.why, due: "" } }) })
  renderApp("#/tasks/obl_trip01")
  expect(await screen.findByText("No date yet")).toBeInTheDocument()
})
