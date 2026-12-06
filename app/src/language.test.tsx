import { screen, waitFor, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { me } from "@/api/fixtures"
import { ALL, mockApi, ok, renderApp, withFeatures } from "@/test/helpers"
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
    expect(await screen.findByRole("heading", { level: 2, name: /^Precisa de ti/ })).toBeInTheDocument()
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
    expect(await screen.findByText("Renew the library card")).toBeInTheDocument()
  })

  test("both tables have the same keys", () => {
    expect(Object.keys(pt).sort()).toEqual(Object.keys(en).sort())
  })

  test("every screen's chrome is Portuguese with language pt, waiting or working", async () => {
    // A long English chrome string that the Portuguese table words differently must not show up.
    const english = Object.entries(en)
      // ("on this computer" is also inside a fixture's server-written fix sentence, shown as it comes.)
      .filter(([key, value]) => value.length >= 12 && !value.includes("{") && value !== "on this computer" && (pt as Record<string, string>)[key] !== value)
      .map(([, value]) => value)
    const hashes = [
      "#/today",
      "#/chat",
      "#/tasks",
      "#/tasks/obl_trip01",
      "#/memory",
      "#/more",
      "#/more/status",
      "#/more/sources",
      "#/more/agents",
      "#/more/settings",
      "#/more/browser",
      "#/more/about",
    ]
    for (const features of [[], ALL]) {
      for (const hash of hashes) {
        mockApi(features.length ? withFeatures(features, { language: "pt" }) : { "/me": ok({ ...me, language: "pt" }) })
        const view = renderApp(hash)
        // Settled: the Portuguese chrome is up (language arrives with /me) and no skeleton is left.
        await screen.findByRole("navigation", { name: "Áreas principais" })
        await waitFor(() => expect(screen.queryByRole("status", { name: /^(Loading|A carregar)$/ })).toBeNull())
        const text = document.body.textContent ?? ""
        for (const phrase of english) expect(text, `${hash}: ${phrase}`).not.toContain(phrase)
        view.unmount()
      }
    }
  }, 30_000)
})
