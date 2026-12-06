import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, expect, test, vi } from "vitest"
import { RemoteCard } from "@/components/RemoteCard"
import { I18nProvider } from "@/i18n"
import { mockApi, ok, renderApp } from "@/test/helpers"

afterEach(() => vi.restoreAllMocks())

const base = { installed: true, signed_in: true, https_enabled: true, name: "pc.tail1.ts.net", on: false }

function show() {
  render(
    <I18nProvider language="en" zone="Europe/Brussels">
      <RemoteCard />
    </I18nProvider>,
  )
}

test("turning on opens the confirmation card with the exact command and sends nothing else", async () => {
  const command = "tailscale serve --bg --https=443 http://127.0.0.1:8766"
  const item = {
    id: "set_abc",
    kind: "command",
    confirm_with: "code",
    asked_in: "app",
    turn_id: null,
    task_id: null,
    preview: [
      { t: "fixed", origin: null, text: "Turn remote access on by running: ", altered: false },
      { t: "quoted", origin: "owner", text: command, altered: false },
    ],
    digest: `sha256:${"c3".repeat(32)}`,
    expires_at: "2099-01-01T00:00:00Z",
  }
  const { calls } = mockApi({
    "GET /setup/remote": ok(base),
    "POST /setup/remote/on": { status: 202, body: { schema: 1, confirmation_id: "set_abc" } },
    "GET /confirmations": ok({ schema: 1, items: [item] }),
  })
  renderApp("#/more/setup")
  fireEvent.click(await screen.findByRole("button", { name: /Advanced/ }))
  fireEvent.click(await screen.findByRole("button", { name: "Turn on" }))
  expect(await screen.findByTestId("held-card")).toBeInTheDocument()
  expect(await screen.findByText(command)).toBeInTheDocument()
  expect(calls.some((c) => c.path.includes("confirm") && c.method === "POST")).toBe(false)
})

test("Turn on is disabled until Tailscale is installed, signed in and has HTTPS", async () => {
  mockApi({ "GET /setup/remote": ok({ ...base, signed_in: false }) })
  show()
  expect(await screen.findByRole("button", { name: "Turn on" })).toBeDisabled()
})
