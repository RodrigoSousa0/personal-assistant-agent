import { skillName } from "@/lib/labels"
import type { ChatAnswer, ConfirmationItem, Turn } from "../types"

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

export const heldAnswer: Extract<ChatAnswer, { kind: "held" }> = {
  schema: 1,
  kind: "held",
  confirmation_id: "cnf_code01",
  repeated: false,
  reply: "Confirm it on the card with a code.",
}

/** The cards the held skill and sender lines made, so the card matches the change that was asked for. */
export const toolHeld: ConfirmationItem[] = []

export function resetToolHeld(): void {
  toolHeld.length = 0
}

function heldFor(text: string): ChatAnswer {
  const skill = /^\/skills enable (\S+)$/.exec(text)
  const sender = /^\/sources include-sender (\S+)$/.exec(text)
  const learning = text === "/skills learning on"
  const refresh = /^\/sites refresh(?: (\S+))?$/.exec(text)
  if (!skill && !sender && !learning && !refresh) return heldAnswer
  const id = `cnf_tool${toolHeld.length + 1}`
  const preview: ConfirmationItem["preview"] = skill
    ? [{ t: "fixed", origin: null, text: "Turn on the skill: ", altered: false }, { t: "quoted", origin: "owner", text: skillName(skill[1] ?? ""), altered: false }]
    : sender
      ? [{ t: "fixed", origin: null, text: "Read mail from this sender again: ", altered: false }, { t: "quoted", origin: "owner", text: sender[1] ?? "", altered: false }]
      : refresh
        ? refresh[1]
          ? [{ t: "fixed", origin: null, text: "Read trusted sites again soon: ", altered: false }, { t: "quoted", origin: "owner", text: refresh[1], altered: false }]
          : [{ t: "fixed", origin: null, text: "Read trusted sites again soon: all trusted sites", altered: false }]
        : [{ t: "fixed", origin: null, text: "Let John draft new routines from what you do", altered: false }]
  toolHeld.push({
    id,
    kind: "setup",
    confirm_with: "code",
    asked_in: "app",
    turn_id: null,
    task_id: null,
    preview,
    digest: `sha256:${"d4".repeat(31)}${(toolHeld.length + 1).toString(16).padStart(2, "0")}`,
    // The card must not open already expired: ten minutes from the moment it was asked for.
    expires_at: new Date(Date.now() + 10 * 60_000).toISOString().replace(/\.\d+Z$/, "Z"),
  })
  return { ...heldAnswer, confirmation_id: id }
}

/** A held command, as the router's table decides it (held_commands.py): these ask for a code. */
const HELD = [/^\/memory forget \S+ confirm$/, /^\/skills enable /, /^\/skills learning on$/, /^\/sites (add|remove|refresh)/, /^\/sources include-sender /]

const CONNECTIONS: Record<string, string> = { conn_gmail01: "Gmail", conn_cal01: "Google Calendar", conn_tg01: "Telegram" }
const SOURCE_NAMES: Record<string, string> = { google_calendar: "Google Calendar", whatsapp: "WhatsApp" }

const WF_HEAD = "Workflows · routines John AI learned from what you asked\n\n✓ 2 learned, 1 on."
const WF_FOOT = "/workflows <name> shows one; /workflows off|on|delete|pin|unpin <name> changes it."

const lists: Record<string, string> = {
  // The router's fixed replies (conversation_text.py, bare_commands.py): a command that is not a
  // task verb must not answer with the task fixture's "Done: Pay the electricity bill.".
  "/new": "Started a new conversation. I still remember what you told me before.",
  "/stop": "Nothing is running.",
  "/help": "Ask me anything, or send /tasks, /memory, /new or /stop.",
  "/memory": "Memory: 4 notes. Open the Memory page to read them.",
  // The router's real row shape (action_workflows/commands_service.py `render`).
  "/workflows": `${WF_HEAD}\n  weekly-digest · reads · active · last used 3 Dec · 4 uses\n  book-gym · changes · off · last used never · 0 uses\n\n${WF_FOOT}`,
  "/workflows all": `${WF_HEAD}\n  weekly-digest · reads · active · last used 3 Dec · 4 uses\n  book-gym · changes · off · last used never · 0 uses\n  old-trip · reads · archived · last used 1 Oct · 2 uses\n\n${WF_FOOT}`,
  "/sites": "Trusted sites:\nexample.org · read 2 days ago\ntransit.example.net · never read",
  "/mcp": "MCP servers John AI may use:\npa-context-v1: built in, 6 tools\nnotes-demo: ready, 2 tools",
  "/sources senders": "Excluded senders (1):\n@newsletters.example.com",
  "/pause": "Send /pause <connection id> to stop John AI reading a source.\n\n/pause conn_gmail01 · Gmail\n/pause conn_cal01 · Google Calendar",
  "/resume": "Send /resume <connection id> to let John AI read a paused source again.\n\n/resume conn_tg01 · Telegram",
}

/** The answer to a `/` line of the Tools screen or the Sources controls, or null for any other. */
export function toolAnswer(text: string): ChatAnswer | null {
  if (HELD.some((pattern) => pattern.test(text))) return heldFor(text)
  const list = lists[text]
  if (list !== undefined) return reply(list)
  // Gmail is signed out in these fixtures, so its test fails the way the real one says it does.
  const test = /^\/sources test (\S+)$/.exec(text)
  if (test?.[1] === "gmail") return reply("Gmail: the test failed. The sign-in expired. Sign in to Gmail again from Setup.")
  if (test) return reply(`${SOURCE_NAMES[test[1] ?? ""] ?? skillName(test[1] ?? "")}: the test passed. John can read it.`)
  const pause = /^\/pause (conn_\S+)$/.exec(text)
  if (pause) return reply(`John AI stopped reading ${CONNECTIONS[pause[1] ?? ""] ?? "that source"}. Send /resume ${pause[1]} to read it again.`)
  if (/^\/plan \S+/.test(text)) return reply("John is working out the next step for this task. It shows on the task when it is ready.")
  if (/^\/(skills|workflows|mcp|sources|pause|resume|sites)\b/.test(text)) return reply("Done.")
  return null
}

/** Questions the fixture server took, by turn id: each send is its own turn, so it shows up in the
 * thread (one fixed `turn_216` for every send hid the second behind the first). */
const asked = new Map<string, { question: string; at: string }>()

export function fixtureQuestion(question: string): ChatAnswer {
  const turn_id = `turn_${300 + asked.size}`
  asked.set(turn_id, { question, at: new Date().toISOString() })
  return { schema: 1, kind: "question", turn_id, state: "queued", repeated: false, poll_after_ms: 600 }
}

let fresh = false

/** `/new` on the fixture server: like the real one, the list now shows only the new conversation. */
export function newFixtureConversation(): void {
  fresh = true
  asked.clear()
}

/** The turns the list shows after a `/new`, or null while the sample history still applies. */
export function freshTurns(): Turn[] | null {
  return fresh ? [...asked.keys()].flatMap((id) => fixtureTurn(id) ?? []) : null
}

/** The turn behind `fixtureQuestion`, answered on first read, or null for any other id. */
export function fixtureTurn(turnId: string): Turn | null {
  const found = asked.get(turnId)
  if (!found) return null
  return {
    turn_id: turnId,
    interface: "app",
    asked_at: found.at,
    question: found.question,
    state: "answered",
    category: null,
    reply: { at: found.at, text: "Sample answer: the fixture server has no model.", citations: [] },
    activity: null,
    poll_after_ms: null,
  }
}
