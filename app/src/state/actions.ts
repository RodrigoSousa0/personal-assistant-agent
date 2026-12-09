import { useCallback, useRef, useState } from "react"
import { ApiError } from "@/api/client"
import { clientId, sendLine } from "@/api/harness"
import { refusalText } from "@/api/refusals"
import type { ChatAnswer } from "@/api/types"
import { refreshAll } from "@/api/useResource"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { useFeatures } from "./features"
import { useToasts } from "./toasts"

export interface RunOptions {
  /** The caller shows the answer itself (inline reply or card): no toast for it. Failures still toast. */
  quiet?: boolean
  /** What the toast says when the command ran, in the app's words: the router's own reply is
   * Telegram's line (an emoji and a task handle), which is not for the app. A refusal still shows
   * the router's sentence. */
  success?: string
}

export interface Actions {
  /** The commands route answers and this session may act. */
  enabled: boolean
  /** The route is not built yet: controls show the commands line instead. */
  waiting: boolean
  /** A `lan` session never acts. */
  lan: boolean
  busy: boolean
  /** Sends one command line built by `harness.command`. Never called while `enabled` is false. */
  run: (text: string, id?: string, options?: RunOptions) => Promise<ChatAnswer | null>
}

/**
 * Every task and memory action is the router command, sent through the chat route, so Telegram
 * and the terminal give the same answer (AD-38 R4). The reply is shown in a toast as text, then
 * every open screen re-reads, so nothing shows the old state.
 */
export function useActions(): Actions {
  const { features } = useFeatures()
  const { lan } = useApp()
  const { t } = useI18n()
  const toasts = useToasts()
  const [busy, setBusy] = useState(false)
  const running = useRef(false)
  const enabled = features.commands === "on" && !lan

  const run = useCallback(
    async (text: string, id: string = clientId(), options: RunOptions = {}): Promise<ChatAnswer | null> => {
      if (!enabled || running.current) return null
      running.current = true
      setBusy(true)
      try {
        const answer = await sendLine(text, id)
        // A quiet caller shows a written reply itself; a reply-less answer still gets the plain line.
        const shownByCaller = options.quiet && (answer.kind === "held" || (answer.kind === "command" && answer.reply))
        if (shownByCaller) {
          // no toast: the caller renders it
        } else if (answer.kind === "command") {
          // A replayed command has no reply text (the server keeps none): say it plainly.
          const line = (answer.executed ? options.success : undefined) ?? answer.reply ?? (answer.executed ? t("doneLine") : t("couldNotLine"))
          toasts.push({ text: line, tone: answer.executed ? "default" : "danger" })
        } else if (answer.kind === "held") {
          toasts.push({ text: answer.reply ?? t("heldLine") })
        }
        refreshAll()
        return answer
      } catch (error) {
        const api = error instanceof ApiError ? error : new ApiError(0, "source_unavailable", "")
        // The app never repeats a command by itself. After a lost answer or a 503 the owner taps
        // Retry, which sends the same `client_id`: if the first one did arrive, its outcome returns.
        const again = api.status === 0 || api.status === 503
        toasts.push({
          text: refusalText(t, api),
          tone: "danger",
          action: again ? { label: t("retry"), onClick: () => void run(text, id, options) } : undefined,
        })
        return null
      } finally {
        running.current = false
        setBusy(false)
      }
    },
    [enabled, t, toasts],
  )

  return { enabled, waiting: features.commands !== "on", lan, busy, run }
}
