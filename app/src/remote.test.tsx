import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, expect, test, vi } from "vitest"
import { RemoteCard } from "@/components/RemoteCard"
import { I18nProvider } from "@/i18n"
import { mockApi, ok } from "@/test/helpers"

afterEach(() => vi.restoreAllMocks())

const base = { installed: true, signed_in: true, https_enabled: true, name: "pc.tail1.ts.net", on: false }

function show() {
  render(
    <I18nProvider language="en" zone="Europe/Brussels">
      <RemoteCard />
    </I18nProvider>,
  )
}

test("turning on shows the exact command and runs it only after Run it", async () => {
  const command = "tailscale serve --bg --https=443 http://127.0.0.1:8766"
  const { calls } = mockApi({
    "GET /setup/remote": ok(base),
    "POST /setup/remote/on": { status: 202, body: { schema: 1, confirmation_id: "abc", command } },
    "POST /setup/remote/confirm": ok({ schema: 1, on: true }),
  })
  show()
  fireEvent.click(await screen.findByRole("button", { name: "Turn on" }))
  expect(await screen.findByText(command)).toBeInTheDocument()
  expect(calls.some((c) => c.path === "/setup/remote/confirm")).toBe(false)
  fireEvent.click(screen.getByRole("button", { name: "Run it" }))
  await waitFor(() =>
    expect(calls.find((c) => c.path === "/setup/remote/confirm")?.body).toEqual({ confirmation_id: "abc" }),
  )
})

test("Turn on is disabled until Tailscale is installed, signed in and has HTTPS", async () => {
  mockApi({ "GET /setup/remote": ok({ ...base, signed_in: false }) })
  show()
  expect(await screen.findByRole("button", { name: "Turn on" })).toBeDisabled()
})
