import type { ChatAnswer } from "../types"

// APP-7a fixtures: what the router answers to the Tools and Sources command lines, in the words of
// its own text replies (tools_text.py, bare_commands.py). Every name is invented.

const reply = (text: string): ChatAnswer => ({
  schema: 1,
  kind: "command",
  executed: true,
  category: null,
  reason: null,
  repeated: false,
  reply: text,
})

export const heldAnswer: ChatAnswer = {
  schema: 1,
  kind: "held",
  confirmation_id: "cnf_code01",
  repeated: false,
  reply: "Confirm it on the card with a code.",
}

/** A held command, as the router's table decides it (held_commands.py): these ask for a code. */
const HELD = [/^\/memory forget \S+ confirm$/, /^\/skills enable /, /^\/skills learning on$/, /^\/sites (add|remove|refresh)/, /^\/sources include-sender /]

const lists: Record<string, string> = {
  "/workflows": "Workflows John learned:\nweekly-digest · reads · on\nbook-gym · changes · off",
  "/workflows all": "Workflows John learned:\nweekly-digest · reads · on\nbook-gym · changes · off\nold-trip · reads · archived",
  "/sites": "Trusted sites:\nexample.org · read 2 days ago\ntransit.example.net · never read",
  "/mcp": "MCP servers John AI may use:\npa-context-v1: built in, 6 tools\nnotes-demo: ready, 2 tools",
  "/sources senders": "Excluded senders (1):\n@newsletters.example.com",
  "/pause": "Send /pause <connection id> to stop John AI reading a source.\n\n/pause conn_gmail01 · Gmail\n/pause conn_cal01 · Google Calendar",
  "/resume": "Send /resume <connection id> to let John AI read a paused source again.\n\n/resume conn_tg01 · Telegram",
}

/** The answer to a `/` line of the Tools screen or the Sources controls, or null for any other. */
export function toolAnswer(text: string): ChatAnswer | null {
  if (HELD.some((pattern) => pattern.test(text))) return heldAnswer
  const list = lists[text]
  if (list !== undefined) return reply(list)
  if (/^\/(skills|workflows|mcp|sources|pause|resume|sites)\b/.test(text)) return reply("Done.")
  return null
}
