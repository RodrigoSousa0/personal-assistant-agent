import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react"
import { ApiError } from "@/api/client"
import { clientId, isFinal, pollTurn, secretShaped, sendLine } from "@/api/harness"
import { refusalText } from "@/api/refusals"
import type { ChatAnswer, Turn } from "@/api/types"
import { toolLine } from "@/api/toolLines"
import { refreshAll } from "@/api/useResource"
import { useI18n, type Key, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { lookup } from "@/lib/lookup"
import { useFeatures } from "./features"
import { useToasts } from "./toasts"

/** Where a line came from: only the chat composer shows a failure under itself and a command's
 * reply in the thread; the others answer with a toast. */
export type Source = "chat" | "quick" | "palette" | "chip"

export interface LocalEntry {
  id: string
  /** The command the owner typed. */
  text: string
  reply: string
  executed: boolean
  /** The confirmation a `held` command made, shown inline as a card. */
  heldId: string | null
  /** When the owner sent it (ISO), so the thread puts it among the turns, not after them. */
  at: string
}

export interface Notice {
  kind: "error" | "commands"
  text: string
  /** A lost answer or a 503: the same `client_id` can be sent again. */
  retryable: boolean
}

interface ChatValue {
  /** Turns this app sent or is following, newest state from polling. */
  turns: Turn[]
  /** Commands typed in the composer, with the router's reply; not part of the stored conversation. */
  local: LocalEntry[]
  notice: Notice | null
  sending: boolean
  /** Sends one line from the owner. Resolves true when the server took it. */
  send: (text: string, source: Source) => Promise<boolean>
  /** Sends the failed line again; resolves to the line when the server took it, else null. */
  retry: () => Promise<string | null>
  clearNotice: () => void
  /** "Tell John something" opens Chat and asks for the composer to take focus. */
  focusRequested: boolean
  requestFocus: () => void
  clearFocus: () => void
  /** Bumped when a new conversation starts, so the screen drops the older pages it loaded. */
  epoch: number
  /** A new conversation started (the server lists only its turns now): forget the old thread. */
  startNew: () => void
}

const Context = createContext<ChatValue | null>(null)

export const MAX_LINE = 4096

const refusedKeys: Record<string, Key> = {
  budget_exhausted: "turnBudget",
  source_unavailable: "turnModel",
  verifier_failed: "turnUnreliable",
}

/** The fixed line for a turn that ended without an answer. Code-written, so the app writes it. */
export function refusedLine(t: T, category: string | null): string {
  return t(lookup(refusedKeys, category) ?? "turnRefused")
}

/**
 * The chat the whole app shares: one send path (so the quick add, the palette and the chips are
 * the same owner turn as the composer), and one poller that follows the oldest unanswered turn.
 * John answers one turn at a time in the order they were stored, so following the oldest is
 * following the one that is running. Nothing here is kept in the browser.
 */
export function ChatProvider({ children }: { children: ReactNode }) {
  const { t } = useI18n()
  const { features } = useFeatures()
  const { lan } = useApp()
  const toasts = useToasts()
  const [known, setKnown] = useState<Record<string, Turn>>({})
  const [local, setLocal] = useState<LocalEntry[]>([])
  const [notice, setNotice] = useState<Notice | null>(null)
  const [sending, setSending] = useState(false)
  const [focusRequested, setFocusRequested] = useState(false)
  const [epoch, setEpoch] = useState(0)
  const startNew = useCallback(() => {
    setKnown({})
    setLocal([])
    setEpoch((n) => n + 1)
    refreshAll()
  }, [])
  const sources = useRef<Record<string, Source>>({})
  const failed = useRef<{ id: string; text: string; source: Source } | null>(null)
  const busy = useRef(false)
  const tRef = useRef(t)
  tRef.current = t

  const handle = useCallback((answer: ChatAnswer, text: string, source: Source, id: string) => {
    if (answer.kind === "question") {
      sources.current[answer.turn_id] = source
      const turn: Turn = {
        turn_id: answer.turn_id,
        interface: "app",
        asked_at: new Date().toISOString(),
        question: text,
        state: answer.state,
        category: null,
        reply: null,
        activity: null,
        poll_after_ms: answer.poll_after_ms,
      }
      // A repeated question returns its turn as it already is: keep what polling learned.
      setKnown((now) => ({ ...now, [answer.turn_id]: now[answer.turn_id] ?? turn }))
      return
    }
    const executed = answer.kind === "command" ? answer.executed : true
    const tr = tRef.current
    // A replay after a restart answers `permission_denied` with `repeated`: the command may have run.
    const replayed = answer.kind === "command" && answer.repeated && !answer.executed
    const reply =
      answer.reply ??
      (answer.kind === "held"
        ? tr("heldLine")
        : executed
          ? tr("doneLine")
          : replayed && answer.category === "permission_denied"
            ? tr("refAlreadyDecided")
            : tr("couldNotLine"))
    // A command the server refused as not allowed (a secret shape it caught that the app did not)
    // is never shown back: the thread keeps a fixed placeholder, not what was typed.
    const hidden =
      answer.kind === "command" && !answer.executed && !answer.repeated && answer.category === "permission_denied"
    if (answer.kind === "command" && executed && text.trim() === toolLine.newChat()) {
      startNew()
      setLocal([{ id, text, reply, executed, heldId: null, at: new Date().toISOString() }])
      return
    }
    setLocal((now) => [
      ...now.filter((entry) => entry.id !== id),
      {
        id,
        text: hidden ? tr("lineHidden") : text,
        reply,
        executed,
        heldId: answer.kind === "held" ? answer.confirmation_id : null,
        at: new Date().toISOString(),
      },
    ])
    refreshAll()
  }, [startNew])

  const attempt = useCallback(
    async (text: string, source: Source, id: string): Promise<boolean> => {
      if (busy.current) return false
      busy.current = true
      setSending(true)
      setNotice(null)
      try {
        const answer = await sendLine(text, id)
        failed.current = null
        handle(answer, text, source, id)
        return true
      } catch (caught) {
        const error = caught instanceof ApiError ? caught : new ApiError(0, "source_unavailable", "")
        const retryable = error.status === 0 || error.status === 503
        failed.current = retryable ? { id, text, source } : null
        const line = refusalText(tRef.current, error)
        setNotice({ kind: "error", text: line, retryable })
        if (source !== "chat") toasts.push({ text: line, tone: "danger" })
        return false
      } finally {
        busy.current = false
        setSending(false)
      }
    },
    [handle, toasts],
  )

  const send = useCallback(
    async (text: string, source: Source): Promise<boolean> => {
      const body = text.trim()
      if (body === "" || body.length > MAX_LINE || features.chat !== "on") return false
      // A line with the shape of a secret never leaves the app: refused here, nothing is sent,
      // stored or echoed, and the field is cleared (the line is taken, so the caller clears it).
      if (secretShaped(body)) {
        const line = tRef.current("refCodeLike")
        setNotice({ kind: "error", text: line, retryable: false })
        if (source !== "chat") toasts.push({ text: line, tone: "danger" })
        return true
      }
      // A `lan` session reads and asks; it never runs a command.
      if (lan && body.startsWith("/")) {
        const line = tRef.current("refLan")
        setNotice({ kind: "error", text: line, retryable: false })
        if (source !== "chat") toasts.push({ text: line, tone: "danger" })
        return false
      }
      // A `/` line is a command. It is sent only while the commands route answers: before that,
      // it would reach the model as a question (gap G6).
      if (body.startsWith("/") && features.commands !== "on") {
        setNotice({ kind: "commands", text: "", retryable: false })
        return false
      }
      return attempt(body, source, clientId())
    },
    [attempt, features.chat, features.commands, lan, toasts],
  )

  const retry = useCallback(async (): Promise<string | null> => {
    const last = failed.current
    return last !== null && (await attempt(last.text, last.source, last.id)) ? last.text : null
  }, [attempt])

  // Follow the oldest turn still queued.
  const oldest = useMemo(
    () =>
      Object.values(known)
        .filter((turn) => !isFinal(turn.state))
        .sort((a, b) => a.asked_at.localeCompare(b.asked_at) || a.turn_id.localeCompare(b.turn_id))[0]?.turn_id,
    [known],
  )
  const knownRef = useRef(known)
  knownRef.current = known

  useEffect(() => {
    if (oldest === undefined) return
    const controller = new AbortController()
    void pollTurn(oldest, knownRef.current[oldest]?.poll_after_ms ?? null, {
      signal: controller.signal,
      onTurn: (turn) => {
        // The server drops the activity line once a turn is final; keep the last one polling saw,
        // so the reply can say what it cost.
        setKnown((now) => ({
          ...now,
          [turn.turn_id]: isFinal(turn.state) && !turn.activity ? { ...turn, activity: now[turn.turn_id]?.activity ?? null } : turn,
        }))
        if (!isFinal(turn.state)) return
        // A final answer may have made a held change or an approval: read everything again.
        refreshAll()
        const source = sources.current[turn.turn_id]
        delete sources.current[turn.turn_id]
        if (source !== undefined && source !== "chat") {
          const tr = tRef.current
          const text =
            turn.state === "answered" || turn.state === "expired" || turn.state === "stopped"
              ? (turn.reply?.text ?? "")
              : turn.state === "refused"
                ? refusedLine(tr, turn.category)
                : ""
          if (text !== "") toasts.push({ text, action: { label: tr("openChat"), href: "#/chat" } })
        }
      },
      onGone: () =>
        setKnown((now) => {
          const next = { ...now }
          delete next[oldest]
          return next
        }),
    })
    return () => controller.abort()
  }, [oldest, toasts])

  const value = useMemo<ChatValue>(
    () => ({
      turns: Object.values(known),
      local,
      notice,
      sending,
      send,
      retry,
      clearNotice: () => setNotice(null),
      focusRequested,
      requestFocus: () => setFocusRequested(true),
      clearFocus: () => setFocusRequested(false),
      epoch,
      startNew,
    }),
    [known, local, notice, sending, send, retry, focusRequested, epoch, startNew],
  )
  return <Context.Provider value={value}>{children}</Context.Provider>
}

export function useChat(): ChatValue {
  const value = useContext(Context)
  if (!value) throw new Error("useChat needs the ChatProvider")
  return value
}
