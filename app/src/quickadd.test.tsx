import { fireEvent, screen, waitFor } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { answers, turnAnswered } from "@/api/fixtures"
import { mockApi, ok, posts, renderApp, withFeatures } from "@/test/helpers"

// Acceptance 19: the one-line quick add on Today. The owner's words go to John as a question.

const field = () => screen.getByRole("textbox", { name: "Tell or ask John" })

describe("quick add", () => {
  test("while the chat route is waiting it is disabled, with the chat line", async () => {
    const { calls } = mockApi()
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    expect(field()).toBeDisabled()
    expect(field()).toHaveAccessibleDescription(/Chat in the app arrives with the next John update/)
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
    expect(posts(calls)).toEqual([])
  })

  test("while on, the words are sent exactly as typed, and no local task appears", async () => {
    const { calls } = mockApi({
      ...withFeatures(["chat"]),
      "POST /chat/messages": ok({ ...answers.question, poll_after_ms: 5 }),
      "/chat/turns/turn_216": ok({ ...turnAnswered, turn_id: "turn_216", question: "Call the dentist tomorrow 18:00", reply: { at: "2026-11-24T07:20:09Z", text: "I added a reminder for tomorrow at 18:00.", citations: [] } }),
    })
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    await waitFor(() => expect(field()).toBeEnabled())
    fireEvent.change(field(), { target: { value: "Call the dentist tomorrow 18:00" } })
    fireEvent.submit(field().closest("form") as HTMLElement)
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect((posts(calls)[0]?.body as { text: string }).text).toBe("Call the dentist tomorrow 18:00")
    // John's reply comes back as a toast with a way to the chat. Nothing was added here.
    const toast = await screen.findByText("I added a reminder for tomorrow at 18:00.", {}, { timeout: 3000 })
    expect(toast.closest("[role=status]")?.querySelector("a")).toHaveAttribute("href", "#/chat")
    expect(screen.queryByText("Call the dentist tomorrow 18:00")).toBeNull()
    await waitFor(() => expect(field()).toHaveValue(""))
  })

  test("the placeholder suggests a phrasing and nothing is parsed", async () => {
    mockApi(withFeatures(["chat"]))
    renderApp("#/today")
    await screen.findByTestId("focus-card")
    expect(field()).toHaveAttribute("placeholder", "Remind me to call the dentist tomorrow at 18:00")
  })
})
