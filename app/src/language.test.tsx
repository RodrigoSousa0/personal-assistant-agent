import { screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { me } from "@/api/fixtures"
import { mockApi, ok, renderApp } from "@/test/helpers"

// The app speaks English only, whatever language /me stores for the server's own replies.

describe("language", () => {
  test("the chrome is English for en, null and a stored pt", async () => {
    for (const language of ["en", null, "pt"] as const) {
      mockApi({ "/me": ok({ ...me, language }) })
      const view = renderApp("#/today")
      const nav = await screen.findByRole("navigation", { name: "Main places" })
      expect(within(nav).getByRole("link", { name: /^Today/ })).toBeInTheDocument()
      expect(within(nav).getByRole("link", { name: /^Tasks/ })).toBeInTheDocument()
      expect(within(nav).getByRole("link", { name: /^Memory/ })).toBeInTheDocument()
      view.unmount()
    }
  })

  test("server text is shown as it comes", async () => {
    mockApi({ "/me": ok({ ...me, language: "pt" }) })
    renderApp("#/today")
    expect(await screen.findByText("Renew the library card")).toBeInTheDocument()
  })
})
