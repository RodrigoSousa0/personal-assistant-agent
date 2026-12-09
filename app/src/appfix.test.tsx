import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { beforeEach, describe, expect, test } from "vitest"
import { agents, status, turnAnswered, turnsPage } from "@/api/fixtures"
import { resetSetupFixtures } from "@/api/fixtures"
import { setupTiming } from "@/api/setup"
import { hostOf } from "@/screens/setup/Browser"
import { mockApi, ok, posts, renderApp, withFeatures } from "@/test/helpers"

// APPFIX: the screen errors from the live user test (acceptance 3 to 7 and 9, and the app side of 1
// and 2).

beforeEach(() => {
  resetSetupFixtures()
  setupTiming.pollMs = 1
})

const sections = (whatsapp: "done" | "todo", telegram: "done" | "todo") =>
  ok({
    schema: 1,
    sections: [
      { name: "settings", title: "Settings file", state: "done", next: null },
      { name: "telegram", title: "Telegram", state: telegram, next: null },
      { name: "model", title: "Local model", state: "done", next: null },
      { name: "google", title: "Gmail and Google Calendar", state: "done", next: null },
      { name: "whatsapp", title: "WhatsApp", state: whatsapp, next: null },
    ],
  })

describe("Status never prints a code", () => {
  test("a code the app has no words for reads as a plain sentence, never as the raw code", async () => {
    mockApi({
      "/status": ok({
        ...status,
        problems: [
          { area: "model", code: "hosted_key_unreadable", fix: [] },
          { area: "brand_new_area", code: "brand_new_code", fix: [] },
        ],
      }),
    })
    renderApp("#/more/status")
    expect(await screen.findByText("The Claude key is not checked on this screen")).toBeInTheDocument()
    expect(screen.getByText("Something needs a look on the computer")).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/hosted_key_unreadable|brand_new_code|brand_new_area/)
  })
})

describe("Status notes", () => {
  test("an unchecked Claude key is a neutral 'Not checked here' row, not a problem", async () => {
    mockApi({ "/status": ok({ ...status, problems: [], notes: [{ area: "model", code: "hosted_key_unchecked", fix: [] }] }) })
    renderApp("#/more/status")
    const group = await screen.findByRole("region", { name: "Not checked here" })
    expect(within(group).getByText("The Claude key is not checked on this screen")).toBeInTheDocument()
    expect(screen.queryByRole("region", { name: "To fix" })).toBeNull()
    expect(document.body.textContent).not.toMatch(/hosted_key_unchecked/)
  })
})

describe("Setup follows the same truth", () => {
  test("WhatsApp and Telegram connected: no To do for them and no Link WhatsApp call to action", async () => {
    mockApi({ "/setup/onboarding": sections("done", "done") })
    renderApp("#/more/setup")
    const list = await screen.findByTestId("setup-essentials")
    expect(within(list).queryByText("To do")).toBeNull()
    expect(within(list).queryByRole("link", { name: "Link WhatsApp" })).toBeNull()
    expect(within(list).queryByRole("link", { name: "Link Telegram" })).toBeNull()
    expect(within(list).getByRole("link", { name: "Change: Link WhatsApp" })).toBeInTheDocument()
  })

  test("neither connected: both are offered", async () => {
    mockApi({ "/setup/onboarding": sections("todo", "todo") })
    renderApp("#/more/setup")
    const list = await screen.findByTestId("setup-essentials")
    expect(within(list).getByRole("link", { name: "Link WhatsApp" })).toBeInTheDocument()
    expect(within(list).getByRole("link", { name: "Link Telegram" })).toBeInTheDocument()
  })
})

describe("Chat sources", () => {
  const calendar = { kind: "reference" as const, label: "Google Calendar, 8 Nov", task_id: null }
  const note = { kind: "note" as const, label: "Prefers morning flights", task_id: null }

  test("eight identical chips are one chip with a count, behind a collapsed Sources disclosure", async () => {
    const turn = { ...turnAnswered, reply: { ...turnAnswered.reply!, citations: [...Array.from({ length: 8 }, () => calendar), note] } }
    mockApi({ ...withFeatures(["chat"]), "/chat/turns?limit=20": ok({ ...turnsPage, turns: [turn], more: false }) })
    renderApp("#/chat")
    const sources = await screen.findByTestId("sources")
    expect(sources).not.toHaveAttribute("open")
    expect(within(sources).getByText("Sources (2)")).toBeInTheDocument()
    fireEvent.click(within(sources).getByText("Sources (2)"))
    expect(sources).toHaveAttribute("open")
    const chips = within(sources).getAllByRole("listitem")
    expect(chips.map((c) => c.textContent?.replace(/\s+/g, " ").trim())).toEqual(["Google Calendar, 8 Nov ×8", "Prefers morning flights"])
  })
})

describe("More", () => {
  test("every row link has its visible title as its accessible name", async () => {
    mockApi({ "/setup/onboarding": sections("done", "done") })
    renderApp("#/more")
    const nav = await screen.findByRole("navigation", { name: "More" })
    await within(nav).findByText("Devices")
    const links = within(nav).getAllByRole("link")
    expect(links.length).toBeGreaterThanOrEqual(9)
    for (const link of links) {
      const title = link.querySelector(".font-medium")?.textContent
      expect(title).toBeTruthy()
      expect(link).toHaveAccessibleName(title as string)
    }
  })
})

describe("Devices", () => {
  test("the Android heading is inside its card and the three cards share one width class", async () => {
    mockApi()
    renderApp("#/more/devices")
    const card = await screen.findByRole("region", { name: "Get the Android app" })
    const heading = within(card).getByRole("heading", { name: "Get the Android app" })
    expect(card.contains(heading)).toBe(true)
    expect(heading.closest("section")).toBe(card)
    // The heading sits in a padded head, not on the card's own border.
    expect(heading.parentElement).not.toBe(card)
    const list = await screen.findByRole("region", { name: "Paired devices" })
    const network = screen.getByTestId("network")
    for (const each of [card, list, network]) {
      expect(each.classList.contains("w-full")).toBe(true)
      expect(each.classList.contains("max-w-3xl")).toBe(true)
    }
  })
})

describe("the Browser site form", () => {
  test("hostOf reduces a pasted address to its host and keeps a bare host", () => {
    expect(hostOf("https://leho.example/path")).toBe("leho.example")
    expect(hostOf(" https://leho.example/ ")).toBe("leho.example")
    expect(hostOf("leho.example")).toBe("leho.example")
    expect(hostOf("leho.example/some/page")).toBe("leho.example")
    expect(hostOf("not an address !")).toBe("not an address !")
  })

  test("a typed address is sent as its host; a bare host is sent as is", async () => {
    const { calls } = mockApi({ "POST /setup/browser/sites": ok({ confirmation_id: "conf_1" }) })
    renderApp("#/more/setup/browser")
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Notes site" } })
    fireEvent.change(screen.getByLabelText("Web address"), { target: { value: "https://leho.example/path" } })
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Add this site" }))
    })
    await waitFor(() => expect(posts(calls)).toHaveLength(1))
    expect(posts(calls)[0]?.body).toMatchObject({ host: "leho.example" })
  })
})

describe("What John did", () => {
  test("the header says what the two numbers count, from the strings file", async () => {
    mockApi({
      "/agents": ok({ ...agents, runs: agents.runs.map((r) => ({ ...r, provider: "anthropic" as const })) }),
    })
    renderApp("#/more/agents")
    const line = await screen.findByTestId("privacy-line")
    expect(line).toHaveTextContent("Today: 3 runs, 3 sent to Claude, 0 on this computer")
    expect(line.textContent).not.toMatch(/left this computer/)
  })
})
