import { hmac } from "@noble/hashes/hmac.js"
import { sha256 } from "@noble/hashes/sha2.js"
import { bytesToHex, utf8ToBytes } from "@noble/hashes/utils.js"

// The paired phone (AD-39). The phone reaches John over plain HTTP, so there is no secure context
// and no `crypto.subtle`: HMAC-SHA256 comes from @noble/hashes. Encodings both sides use: the
// secret in the QR fragment, the proof, the nonce and the signature are base64url without padding;
// the body digest inside the signed text is lowercase hex.

export const DEVICE_KEY = "john_device"
const UNPAIRED_KEY = "john_device_unpaired"
/** What this phone approved (lib/witness.ts); it goes with the device. */
export const WITNESS_KEY = "john_approved"

export function toBase64url(bytes: Uint8Array): string {
  let text = ""
  for (const byte of bytes) text += String.fromCharCode(byte)
  return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")
}

/** Null for anything that is not base64url. */
export function fromBase64url(text: string): Uint8Array | null {
  if (!/^[A-Za-z0-9_-]*$/.test(text)) return null
  try {
    const binary = atob(text.replace(/-/g, "+").replace(/_/g, "/"))
    return Uint8Array.from(binary, (c) => c.charCodeAt(0))
  } catch {
    return null
  }
}

/** `key = HMAC-SHA256(secret, "john-device-key-v1")`: the key never crosses the network. */
export function deviceKey(secret: Uint8Array): Uint8Array {
  return hmac(sha256, secret, utf8ToBytes("john-device-key-v1"))
}

/** `proof = HMAC-SHA256(key, "pair:" + code + "\n" + label)`, base64url: the label is signed too. */
export function pairProof(key: Uint8Array, code: string, label: string): string {
  return toBase64url(hmac(sha256, key, utf8ToBytes(`pair:${code}\n${label}`)))
}

/** base64url `HMAC-SHA256(key, method \n path \n time \n nonce \n hex(sha256(body)))`, over the exact
 * body bytes sent (the empty string for none). */
export function signature(key: Uint8Array, method: string, path: string, time: string, once: string, body: string): string {
  const digest = bytesToHex(sha256(utf8ToBytes(body)))
  return toBase64url(hmac(sha256, key, utf8ToBytes(`${method}\n${path}\n${time}\n${once}\n${digest}`)))
}

interface Device {
  id: string
  key: Uint8Array
}

/** The paired device kept in this origin's `localStorage`, or null (never paired, or storage off). */
export function readDevice(): Device | null {
  try {
    const raw = window.localStorage.getItem(DEVICE_KEY)
    const held = raw === null ? null : (JSON.parse(raw) as { id?: unknown; key?: unknown })
    const key = typeof held?.key === "string" ? fromBase64url(held.key) : null
    return typeof held?.id === "string" && key !== null && key.length === 32 ? { id: held.id, key } : null
  } catch {
    return null
  }
}

export function writeDevice(id: string, key: Uint8Array): void {
  try {
    window.localStorage.setItem(DEVICE_KEY, JSON.stringify({ id, key: toBase64url(key) }))
    window.localStorage.removeItem(UNPAIRED_KEY)
  } catch {
    // storage unavailable: the phone stays unpaired
  }
}

/** Forgets the device after the server refused it, and remembers that it was paired, so the phone
 * says "no longer paired" instead of "sign in from your computer". */
export function forgetDevice(): void {
  try {
    window.localStorage.removeItem(DEVICE_KEY)
    window.localStorage.removeItem(WITNESS_KEY)
    window.localStorage.setItem(UNPAIRED_KEY, "1")
  } catch {
    // nothing to forget
  }
}

export function wasUnpaired(): boolean {
  try {
    return window.localStorage.getItem(UNPAIRED_KEY) === "1"
  } catch {
    return false
  }
}

function freshValue(): string {
  const bytes = new Uint8Array(16)
  window.crypto.getRandomValues(bytes)
  return toBase64url(bytes)
}

/** The AD-39 headers for one request, or none when this browser is not a paired phone. */
export function signedHeaders(method: string, path: string, body: string): Record<string, string> {
  const device = readDevice()
  if (device === null) return {}
  const time = new Date().toISOString().replace(/\.\d{3}Z$/, "Z")
  const once = freshValue()
  return {
    "X-John-Device": device.id,
    "X-John-Time": time,
    "X-John-Nonce": once,
    "X-John-Signature": signature(device.key, method, path, time, once, body),
  }
}
