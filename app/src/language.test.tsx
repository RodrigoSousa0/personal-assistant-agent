import { screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { me } from "@/api/fixtures"
import { mockApi, ok, renderApp } from "@/test/helpers"
import { en } from "@/i18n/en"
import { pt } from "@/i18n/pt"

// Acceptance 8: the chrome follows /me.language; English when it is null.

describe("language", () => {
  test("pt shows the Portuguese chrome", async () => {
    mockApi({ "/me": ok({ ...me, language: "pt" }) })
    renderApp("#/today")
    const nav = await screen.findByRole("navigation", { name: /Áreas principais/ })
    expect(within(nav).getByRole("link", { name: /^Hoje/ })).toBeInTheDocument()
    expect(within(nav).getByRole("link", { name: /^Tarefas/ })).toBeInTheDocument()
    expect(within(nav).getByRole("link", { name: /^Memória/ })).toBeInTheDocument()
    expect(await screen.findByRole("heading", { level: 2, name: "Precisa de ti" })).toBeInTheDocument()
  })

  test("en shows English, and so does a null language", async () => {
    for (const language of ["en", null] as const) {
      mockApi({ "/me": ok({ ...me, language }) })
      const view = renderApp("#/today")
      const nav = await screen.findByRole("navigation", { name: "Main places" })
      expect(within(nav).getByRole("link", { name: /^Today/ })).toBeInTheDocument()
      expect(within(nav).getByRole("link", { name: /^Tasks/ })).toBeInTheDocument()
      expect(within(nav).getByRole("link", { name: /^Memory/ })).toBeInTheDocument()
      view.unmount()
    }
  })

  test("server text is shown as it comes, whatever the language", async () => {
    mockApi({ "/me": ok({ ...me, language: "pt" }) })
    renderApp("#/today")
    expect(await screen.findByText("Gmail: sign-in expired")).toBeInTheDocument()
  })

  test("both tables have the same keys", () => {
    expect(Object.keys(pt).sort()).toEqual(Object.keys(en).sort())
  })
})
