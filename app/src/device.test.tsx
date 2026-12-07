import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, describe, expect, test, vi } from "vitest"
import { bytesToHex } from "@noble/hashes/utils.js"
import { api } from "@/api/client"
import { deviceKey, pairProof, readDevice, signature, toBase64url, writeDevice } from "@/api/device"
import { devices, me, pairing } from "@/api/fixtures"
import { PairRoute, parsePairLink, readPairFragment } from "@/screens/Pair"
import { failure, mockApi, ok, renderApp, withFeatures, ALL } from "@/test/helpers"

// Vitest's jsdom environment exposes its JSDOM instance: moving the page to a phone's address is
// the only way to make `window.location` say where a phone opens the app.
declare const jsdom: { reconfigure(options: { url: string }): void }
const COMPUTER = window.location.href
const PHONE = "http://192.168.1.20:48767"

function onPhoneAddress(): void {
  jsdom.reconfigure({ url: `${PHONE}/` })
}

afterEach(() => {
  if (window.location.href.startsWith(PHONE)) {
    window.localStorage.clear() // the phone address's own storage, before leaving it
    jsdom.reconfigure({ url: COMPUTER })
  }
})

// APP-4 group B (AD-39): the shared test vector, the phone's pairing page, the signing client, the
// "no longer paired" screen and More → Devices.

const SECRET = new Uint8Array(32).fill(1)
const VECTOR = {
  code: "ABC123",
  time: "2026-12-05T10:00:00Z",
  nonce: "AAAAAAAAAAAAAAAAAAAAAA",
  method: "POST",
  path: "/api/v1/chat/turns",
  body: '{"text":"hello"}',
}

function headersOf(init: RequestInit | undefined): Record<string, string> {
  return (init?.headers ?? {}) as Record<string, string>
}

describe("shared test vector (the server's tests pin the same values)", () => {
  test("key, proof and signature", () => {
    // Derived from the public test secret (32 bytes of 0x01), not credentials.
    const key = deviceKey(SECRET)
    expect(bytesToHex(key)).toBe("ab472a2375e6518a80c3f87d37306a84f636cb79bcf5ab314e302d1cf19a6ddf") // pragma: allowlist secret
    expect(toBase64url(key)).toBe("q0cqI3XmUYqAw_h9NzBqhPY2y3m89asxTjAtHPGabd8") // pragma: allowlist secret
    expect(pairProof(key, VECTOR.code, "Kitchen phone")).toBe("KhG1C0DLVF7TAVD9lnBiAtMc39AdMkOJRA5m3OOeZOQ") // pragma: allowlist secret
    expect(signature(key, VECTOR.method, VECTOR.path, VECTOR.time, VECTOR.nonce, VECTOR.body)).toBe(
      "WpY_fq82bJXpB7JdW0QaJoxb_lJTEXlUrOgji1HYkHY", // pragma: allowlist secret
    )
  })

  test("the signature covers the body bytes: one changed byte changes it", () => {
    const key = deviceKey(SECRET)
    const base = signature(key, VECTOR.method, VECTOR.path, VECTOR.time, VECTOR.nonce, VECTOR.body)
    expect(signature(key, VECTOR.method, VECTOR.path, VECTOR.time, VECTOR.nonce, '{"text":"hellO"}')).not.toBe(base)
    expect(signature(key, "DELETE", VECTOR.path, VECTOR.time, VECTOR.nonce, VECTOR.body)).not.toBe(base)
  })
})

describe("the pairing fragment", () => {
  test("is read once and removed from the address bar", () => {
    window.history.replaceState(null, "", `/pair#c=ABC123&s=${toBase64url(SECRET)}`)
    const pair = readPairFragment()
    expect(pair?.code).toBe("ABC123")
    expect(pair?.secret).toEqual(SECRET)
    expect(window.location.hash).toBe("")
    expect(window.location.pathname).toBe("/pair")
  })

  test.each([
    ["no fragment", ""],
    ["no secret", "#c=ABC123"],
    ["short secret", "#c=ABC123&s=AQEB"],
    ["not base64url", "#c=ABC123&s=%2B%2B%2B"],
    ["odd code", `#c=AB%20C&s=${toBase64url(SECRET)}`],
    ["an extra key", `#c=ABC123&s=${toBase64url(SECRET)}&x=1`],
    ["a code twice", `#c=ABC123&c=XYZ789&s=${toBase64url(SECRET)}`],
  ])("%s is no code, and still cleared", (_name, hash) => {
    window.history.replaceState(null, "", `/pair${hash}`)
    expect(readPairFragment()).toBeNull()
    expect(window.location.hash).toBe("")
  })
})

describe("the phone's pairing page", () => {
  test("sends code, label and the documented proof, never the secret; stores the device and opens Today", async () => {
    const { fetchMock } = mockApi({
      "POST /pair": ok({ schema: 1, device_id: "dev_new01", token: "tok_fixture" }),
      ...withFeatures(ALL, { origin: "lan" }),
    })
    window.history.replaceState(null, "", "/pair")
    render(<PairRoute pair={{ code: "ABC123", secret: SECRET }} />)
    fireEvent.change(screen.getByLabelText("Name of this phone"), { target: { value: " Kitchen phone " } })
    fireEvent.click(screen.getByRole("button", { name: "Pair" }))

    await screen.findByRole("navigation", { name: "Main places" })
    const [url, init] = fetchMock.mock.calls[0] ?? []
    expect(url).toBe("/api/v1/pair")
    const sent = String(init?.body)
    expect(JSON.parse(sent)).toEqual({ code: "ABC123", label: "Kitchen phone", proof: "KhG1C0DLVF7TAVD9lnBiAtMc39AdMkOJRA5m3OOeZOQ" }) // pragma: allowlist secret
    expect(sent).not.toContain(toBase64url(SECRET))
    expect(sent).not.toContain(toBase64url(deviceKey(SECRET)))
    expect(headersOf(init)).not.toHaveProperty("Authorization")
    expect(headersOf(init)).not.toHaveProperty("X-John-Signature")
    for (const [, other] of fetchMock.mock.calls) expect(String(other?.body ?? "")).not.toContain(toBase64url(SECRET))

    expect(readDevice()?.id).toBe("dev_new01")
    expect(readDevice()?.key).toEqual(deviceKey(SECRET))
    expect(window.localStorage.getItem("john_session_token")).toBe("tok_fixture")
    expect(window.location.pathname).toBe("/")
    expect(window.location.hash).toBe("#/today")
    // A paired lan session is not read-only: the reads after pairing carry the device token.
    const meCall = fetchMock.mock.calls.find(([u]) => u === "/api/v1/me")
    expect(headersOf(meCall?.[1]).Authorization).toBe("Bearer tok_fixture")
  })

  test.each([
    ["a wrong or used code", failure(400, "invalid_input", "No."), "That code did not work."],
    ["an expired code", failure(410, "approval_expired", "No."), "That code did not work."],
    ["a code burned by five misses", failure(401, "permission_denied", "No."), "That code did not work."],
  ])("%s is said in words and nothing is stored", async (_name, answer, words) => {
    mockApi({ "POST /pair": answer })
    render(<PairRoute pair={{ code: "ABC123", secret: SECRET }} />)
    fireEvent.change(screen.getByLabelText("Name of this phone"), { target: { value: "Phone" } })
    fireEvent.click(screen.getByRole("button", { name: "Pair" }))
    expect(await screen.findByRole("alert")).toHaveTextContent(words)
    expect(readDevice()).toBeNull()
    expect(window.localStorage.getItem("john_session_token")).toBeNull()
  })

  test("John not reachable says to check the Wi-Fi", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("offline"))))
    render(<PairRoute pair={{ code: "ABC123", secret: SECRET }} />)
    fireEvent.change(screen.getByLabelText("Name of this phone"), { target: { value: "Phone" } })
    fireEvent.click(screen.getByRole("button", { name: "Pair" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("same Wi-Fi")
  })

  test("without a code the page says where to get one, and sends nothing", () => {
    const { fetchMock } = mockApi()
    render(<PairRoute pair={null} />)
    expect(screen.getByRole("heading", { name: "Scan the code on your computer" })).toBeInTheDocument()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe("a pasted pairing link (a home-screen app on an iPhone cannot scan into itself)", () => {
  const LINK = `${PHONE}/pair#c=ABC123&s=${toBase64url(SECRET)}`

  test("this app's own link gives its code and secret, around spaces and a line break", () => {
    for (const text of [LINK, `  ${LINK}\n`]) {
      const pair = parsePairLink(text, PHONE)
      expect(pair?.code).toBe("ABC123")
      expect(pair?.secret).toEqual(SECRET)
    }
    expect(parsePairLink(`https://desk-pc.tail1a2b3c.ts.net/pair#c=ABC123&s=${toBase64url(SECRET)}`, "https://desk-pc.tail1a2b3c.ts.net")?.code).toBe("ABC123")
  })

  test.each([
    ["another host", LINK.replace("192.168.1.20", "192.168.1.99")],
    ["another port", LINK.replace(":48767", ":48768")],
    ["another scheme", LINK.replace("http:", "https:")],
    ["a javascript: link", `javascript:alert(1)//${LINK}`],
    ["a data: link", `data:text/html,${LINK}`],
    ["another path", LINK.replace("/pair#", "/today#")],
    ["a query", LINK.replace("/pair#", "/pair?x=1#")],
    ["a user and password", LINK.replace("http://", "http://a:b@")],
    ["no code", `${PHONE}/pair#s=${toBase64url(SECRET)}`],
    ["no secret", `${PHONE}/pair#c=ABC123`],
    ["no fragment", `${PHONE}/pair`],
    ["a short secret", `${PHONE}/pair#c=ABC123&s=AQEB`],
    ["an extra key", `${LINK}&x=1`],
    ["a second fragment", `${LINK}#more`],
    ["text before it", `Link: ${LINK}`],
    ["text after it", `${LINK} thanks`],
    ["not a link", "ABC123"],
    ["nothing", ""],
  ])("%s is refused", (_name, text) => {
    expect(parsePairLink(text, PHONE)).toBeNull()
  })
})

describe("an unpaired app on a phone's address", () => {
  const LINK = `${PHONE}/pair#c=ABC123&s=${toBase64url(SECRET)}`
  const lanMe = ok({ ...me, features: ALL, origin: "lan" })

  test("shows the pairing page with the paste field, never the computer's sign-in", async () => {
    onPhoneAddress()
    mockApi({ "/me": failure(401, "permission_denied", "") })
    renderApp("#/today")
    expect(await screen.findByRole("heading", { name: "Scan the code on your computer" })).toBeInTheDocument()
    expect(screen.getByLabelText("Or paste the pairing link")).toBeInTheDocument()
    expect(screen.queryByRole("heading", { name: "Sign in from your computer" })).toBeNull()
    expect(screen.queryByText("john app")).toBeNull()
  })

  test("a pasted link pairs with the same call (code, name, proof; never the secret) and opens Today at this address", async () => {
    onPhoneAddress()
    const { fetchMock } = mockApi({
      "POST /pair": ok({ schema: 1, device_id: "dev_new01", token: "tok_fixture" }),
      // Refused until the phone holds a device, as the server does.
      "/me": () => (readDevice() === null ? failure(401, "permission_denied", "") : lanMe),
    })
    renderApp("#/today")
    const field = await screen.findByLabelText("Or paste the pairing link")
    fireEvent.change(field, { target: { value: LINK } })
    fireEvent.click(screen.getByRole("button", { name: "Use this link" }))

    fireEvent.change(await screen.findByLabelText("Name of this phone"), { target: { value: "iPhone" } })
    fireEvent.click(screen.getByRole("button", { name: "Pair" }))
    await screen.findByRole("navigation", { name: "Main places" })

    const pairCall = fetchMock.mock.calls.find(([u]) => u === "/api/v1/pair")
    expect(JSON.parse(String(pairCall?.[1]?.body))).toEqual({ code: "ABC123", label: "iPhone", proof: pairProof(deviceKey(SECRET), "ABC123", "iPhone") })
    for (const [url, init] of fetchMock.mock.calls) {
      expect(String(url)).not.toContain(toBase64url(SECRET))
      expect(String(init?.body ?? "")).not.toContain(toBase64url(SECRET))
    }
    expect(readDevice()?.key).toEqual(deviceKey(SECRET))
    expect(window.location.origin).toBe(PHONE) // the pasted address was read, not opened
    expect(window.location.pathname).toBe("/")
    expect(window.location.hash).toBe("#/today")
  })

  test("a pasted code the server refuses goes back to the paste field with the reason, and stores nothing", async () => {
    onPhoneAddress()
    mockApi({ "/me": failure(401, "permission_denied", ""), "POST /pair": failure(401, "permission_denied", "No.") })
    renderApp("#/today")
    fireEvent.change(await screen.findByLabelText("Or paste the pairing link"), { target: { value: LINK } })
    fireEvent.click(screen.getByRole("button", { name: "Use this link" }))
    fireEvent.change(await screen.findByLabelText("Name of this phone"), { target: { value: "iPhone" } })
    fireEvent.click(screen.getByRole("button", { name: "Pair" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("That code did not work.")
    expect(screen.getByLabelText("Or paste the pairing link")).toHaveValue("")
    expect(screen.queryByLabelText("Name of this phone")).toBeNull()
    expect(readDevice()).toBeNull()
  })

  test("a link for anywhere else is refused in words, the field is emptied and nothing is sent", async () => {
    onPhoneAddress()
    const { fetchMock } = mockApi({ "/me": failure(401, "permission_denied", "") })
    renderApp("#/today")
    const field = await screen.findByLabelText("Or paste the pairing link")
    const before = fetchMock.mock.calls.length
    fireEvent.change(field, { target: { value: LINK.replace("192.168.1.20", "192.168.1.99") } })
    fireEvent.click(screen.getByRole("button", { name: "Use this link" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("That is not a pairing link for this John.")
    expect(field).toHaveValue("")
    expect(screen.queryByLabelText("Name of this phone")).toBeNull()
    expect(fetchMock.mock.calls.length).toBe(before)
    expect(window.location.origin).toBe(PHONE)
  })
})

describe("the signing client", () => {
  test("a paired phone signs every request over the exact body sent, reads included", async () => {
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date("2026-12-05T10:00:00.123Z"))
    try {
      writeDevice("dev_phone01", deviceKey(SECRET))
      window.localStorage.setItem("john_session_token", "tok_fixture")
      const { fetchMock } = mockApi({ "POST /chat/messages": ok({ kind: "question" }), "/devices/dev_x": { status: 204, body: null } })
      await api("/me")
      await api("/chat/messages", { method: "POST", json: { text: "hello" } })
      await api("/devices/dev_x", { method: "DELETE" })

      const [readUrl, readInit] = fetchMock.mock.calls[0] ?? []
      expect(readUrl).toBe("/api/v1/me")
      expect(headersOf(readInit).Authorization).toBe("Bearer tok_fixture")
      // A read is signed too (over the empty body), so a token copied off the Wi-Fi reads nothing.
      const read = headersOf(readInit)
      expect(read["X-John-Signature"]).toBe(
        signature(deviceKey(SECRET), "GET", "/api/v1/me", read["X-John-Time"] ?? "", read["X-John-Nonce"] ?? "", ""),
      )

      const write = headersOf(fetchMock.mock.calls[1]?.[1])
      const body = String(fetchMock.mock.calls[1]?.[1]?.body)
      expect(write.Authorization).toBe("Bearer tok_fixture")
      expect(write["X-John-Device"]).toBe("dev_phone01")
      expect(write["X-John-Time"]).toBe("2026-12-05T10:00:00Z")
      expect(write["X-John-Nonce"]).toMatch(/^[A-Za-z0-9_-]{22}$/)
      expect(write["X-John-Signature"]).toBe(
        signature(deviceKey(SECRET), "POST", "/api/v1/chat/messages", "2026-12-05T10:00:00Z", write["X-John-Nonce"] ?? "", body),
      )

      // A write without a body signs the empty string, and every write gets a fresh nonce.
      const del = headersOf(fetchMock.mock.calls[2]?.[1])
      expect(del["X-John-Signature"]).toBe(
        signature(deviceKey(SECRET), "DELETE", "/api/v1/devices/dev_x", "2026-12-05T10:00:00Z", del["X-John-Nonce"] ?? "", ""),
      )
      expect(del["X-John-Nonce"]).not.toBe(write["X-John-Nonce"])
    } finally {
      vi.useRealTimers()
    }
  })

  test("the computer (no paired device) sends no signing headers", async () => {
    window.localStorage.setItem("john_session_token", "tok_desktop")
    const { fetchMock } = mockApi({ "POST /chat/messages": ok({ kind: "question" }) })
    await api("/chat/messages", { method: "POST", json: { text: "hello" } })
    expect(Object.keys(headersOf(fetchMock.mock.calls[0]?.[1])).filter((h) => h.startsWith("X-John"))).toEqual([])
  })

  test("a sign-in 401 on a paired phone shows 'no longer paired' with how to pair again, and forgets the device", async () => {
    onPhoneAddress()
    writeDevice("dev_phone01", deviceKey(SECRET))
    window.localStorage.setItem("john_session_token", "tok_fixture")
    mockApi({ "/me": failure(401, "permission_denied", "Sign in with john app.") })
    renderApp("#/today")
    expect(await screen.findByRole("heading", { name: "This phone is no longer paired" })).toBeInTheDocument()
    expect(screen.getByText(/choose Pair a phone and scan the code/)).toBeInTheDocument()
    expect(screen.getByLabelText("Or paste the pairing link")).toBeInTheDocument() // and pair again from here
    expect(readDevice()).toBeNull()
    expect(window.localStorage.getItem("john_session_token")).toBeNull()
  })

  test("a signature 401 on a paired phone keeps the key and the token, and says to check the clock", async () => {
    writeDevice("dev_phone01", deviceKey(SECRET))
    window.localStorage.setItem("john_session_token", "tok_fixture")
    mockApi({ ...withFeatures(ALL), "POST /chat/messages": failure(401, "permission_denied", "This phone is not paired. Pair it again.", "device_signature") })
    renderApp("#/chat")
    const box = await screen.findByRole("textbox", { name: "Message John" })
    fireEvent.change(box, { target: { value: "hello" } })
    fireEvent.click(screen.getByRole("button", { name: "Send" }))
    expect(await screen.findByText(/Check that this phone sets its clock automatically/)).toBeInTheDocument()
    expect(readDevice()).not.toBeNull()
    expect(window.localStorage.getItem("john_session_token")).toBe("tok_fixture")
    expect(screen.queryByRole("heading", { name: "This phone is no longer paired" })).toBeNull()
  })

  test("a 401 on the computer is still the sign-in screen", async () => {
    window.localStorage.setItem("john_session_token", "tok_desktop")
    mockApi({ "/me": failure(401, "permission_denied", "") })
    renderApp("#/today")
    expect(await screen.findByRole("heading", { name: "Sign in from your computer" })).toBeInTheDocument()
    expect(screen.queryByLabelText("Or paste the pairing link")).toBeNull()
  })
})

describe("More → Devices", () => {
  test("lists each device with label, paired and last seen", async () => {
    mockApi()
    renderApp("#/more/devices")
    const list = await screen.findByRole("region", { name: "Paired devices" })
    expect(within(list).getByText("Pixel in the kitchen")).toBeInTheDocument()
    expect(within(list).getByText(/Paired Fri 20 Nov, 19:02 · last seen Tue 24 Nov, 08:40/)).toBeInTheDocument()
    expect(within(list).getByText(/not seen yet/)).toBeInTheDocument()
    expect(screen.getByText(/plain HTTP/)).toBeInTheDocument()
  })

  test("Pair a phone draws the QR code from the server's address and counts down", async () => {
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
    try {
      const { calls } = mockApi({ "POST /devices/pairing": ok(pairing) })
      renderApp("#/more/devices")
      fireEvent.click(await screen.findByRole("button", { name: "Pair a phone" }))
      const panel = await screen.findByTestId("pairing")
      expect(within(panel).getByRole("img", { name: "Pairing code for your phone" }).querySelector("path")?.getAttribute("d")).toMatch(/^M\d/)
      expect(within(panel).getByRole("timer")).toHaveTextContent("Works once, for 5:00")
      expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(["/devices/pairing"])
      // The address (and its secret) is in the code, never printed as text.
      expect(document.body.textContent).not.toContain("AQEBAQEB")
      expect(within(panel).queryByText(/Demo only/)).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  test("the demo's sample code says it does not open on a phone", async () => {
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date("2026-11-24T08:00:00Z"))
    window.history.replaceState(null, "", "/?fixtures=all")
    try {
      renderApp("#/more/devices")
      fireEvent.click(await screen.findByRole("button", { name: "Pair a phone" }))
      const panel = await screen.findByTestId("pairing")
      expect(within(panel).getByText(/Demo only: this sample code does not open on a phone/)).toBeInTheDocument()
    } finally {
      window.history.replaceState(null, "", "/")
      vi.useRealTimers()
    }
  })

  test("an expired code offers a new one", async () => {
    mockApi({ "POST /devices/pairing": ok({ ...pairing, expires_at: "2020-01-01T00:00:00Z" }) })
    renderApp("#/more/devices")
    fireEvent.click(await screen.findByRole("button", { name: "Pair a phone" }))
    expect(await screen.findByText("This code has expired.")).toBeInTheDocument()
    expect(screen.queryByRole("img", { name: "Pairing code for your phone" })).toBeNull()
    expect(screen.getByRole("button", { name: "New code" })).toBeInTheDocument()
  })

  test("a refused pairing start says so", async () => {
    mockApi({ "POST /devices/pairing": failure(503, "source_unavailable", "") })
    renderApp("#/more/devices")
    fireEvent.click(await screen.findByRole("button", { name: "Pair a phone" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("Pairing could not start.")
  })

  test("Remove asks first, then deletes that device", async () => {
    let list = devices
    const { calls } = mockApi({
      "/devices": () => ok(list),
      "DELETE /devices/dev_phone01": () => {
        list = { ...devices, devices: devices.devices.slice(1) }
        return { status: 204, body: null }
      },
    })
    renderApp("#/more/devices")
    fireEvent.click(await screen.findByRole("button", { name: "Remove Pixel in the kitchen" }))
    expect(calls.some((c) => c.method === "DELETE")).toBe(false)
    const confirm = screen.getByRole("group", { name: "Remove Pixel in the kitchen" })
    expect(confirm).toHaveTextContent("It stops working at once.")
    await act(async () => {
      fireEvent.click(within(confirm).getByRole("button", { name: "Remove" }))
    })
    expect(calls.filter((c) => c.method === "DELETE").map((c) => c.path)).toEqual(["/devices/dev_phone01"])
    await waitFor(() => expect(screen.queryByText("Pixel in the kitchen")).toBeNull())
  })

  test("Cancel keeps the device", async () => {
    const { calls } = mockApi()
    renderApp("#/more/devices")
    fireEvent.click(await screen.findByRole("button", { name: "Remove Old tablet" }))
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }))
    expect(calls.some((c) => c.method === "DELETE")).toBe(false)
    expect(screen.getByRole("button", { name: "Remove Old tablet" })).toBeInTheDocument()
  })

  test("no paired phone: an empty state with Pair a phone", async () => {
    mockApi({ "/devices": ok({ schema: 1, devices: [] }) })
    renderApp("#/more/devices")
    expect(await screen.findByRole("heading", { name: "No phone is paired" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Pair a phone" })).toBeInTheDocument()
  })

  test("a lan session at More → Devices is told to use the computer, with the way back (M12)", async () => {
    const { calls } = mockApi({ "/me": ok({ ...me, origin: "lan" }) })
    renderApp("#/more/devices")
    expect(await screen.findByText("Do this on the computer. Setup only opens there.")).toBeInTheDocument()
    expect(within(screen.getByRole("main")).getByRole("link", { name: "More" })).toHaveAttribute("href", "#/more")
    expect(calls.some((c) => c.path === "/devices")).toBe(false)
  })

  test("a lan session never shows Devices, nor reads them", async () => {
    const { calls } = mockApi({ "/me": ok({ ...me, origin: "lan" }) })
    renderApp("#/more")
    const nav = await screen.findByRole("navigation", { name: "More" })
    await waitFor(() => expect(calls.some((c) => c.path === "/me")).toBe(true))
    await act(async () => new Promise((resolve) => window.setTimeout(resolve, 50))) // /me applied
    expect(within(nav).queryByText("Devices")).toBeNull()
    expect(within(nav).getByText("Sources")).toBeInTheDocument()
    expect(calls.some((c) => c.path === "/devices")).toBe(false)
  })
})
