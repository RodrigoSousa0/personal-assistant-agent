import { Send } from "lucide-react"
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react"
import { history, isFinal } from "@/api/harness"
import type { Activity, Turn, TurnsPage } from "@/api/types"
import { useResource } from "@/api/useResource"
import { ConfirmationCard } from "@/components/ConfirmationCard"
import { Waiting } from "@/components/Waiting"
import { Text, Tip } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatInstant } from "@/lib/format"
import { lookup } from "@/lib/lookup"
import { hrefFor } from "@/lib/route"
import { MAX_LINE, refusedLine, useChat } from "@/state/chat"
import { useFeatures } from "@/state/features"

const toolKeys: Record<string, Key> = {
  calendar: "toolCalendar",
  tasks: "toolTasks",
  notes: "toolNotes",
  memory: "toolMemory",
  search: "toolSearch",
  web: "toolWeb",
  flights: "toolFlights",
  sites: "toolSites",
  skills: "toolSkills",
  other: "toolOther",
}

/** The sentence for the activity fields, written here in the app's language: "Reading your
 * calendar · 2 of 8 steps · 4 s". Nothing from a model or a tool is in it. */
export function activityLine(t: T, activity: Activity): string {
  const stage =
    activity.stage === "waiting"
      ? t("actWaiting")
      : activity.stage === "model"
        ? t("actModel")
        : activity.stage === "writing"
          ? t("actWriting")
          : t(lookup(toolKeys, activity.tool) ?? "toolOther")
  const parts = [stage]
  if (activity.calls_used !== null && activity.calls_cap !== null) {
    parts.push(t("steps", { used: activity.calls_used, cap: activity.calls_cap }))
  }
  if (activity.seconds !== null) parts.push(t("seconds", { n: Math.round(activity.seconds) }))
  return parts.join(" · ")
}

const num = (id: string) => Number(id.replace(/\D/g, "")) || 0

function byTime(a: Turn, b: Turn): number {
  return a.asked_at.localeCompare(b.asked_at) || num(a.turn_id) - num(b.turn_id)
}

/** One turn, from whichever list knows it best: a final state beats a queued one, and what
 * polling learned (the activity line) beats the history page. */
function merge(lists: Turn[][]): Turn[] {
  const byId = new Map<string, Turn>()
  for (const turn of lists.flat()) {
    const have = byId.get(turn.turn_id)
    if (have === undefined || (isFinal(turn.state) && !isFinal(have.state)) || (isFinal(turn.state) === isFinal(have.state) && turn.activity)) {
      byId.set(turn.turn_id, turn)
    }
  }
  return [...byId.values()].sort(byTime)
}

function Reply({ turn }: { turn: Turn }) {
  const { t } = useI18n()
  if (turn.state === "queued") {
    return (
      <div className="hy-msg" data-testid="turn-queued">
        <span className="hy-msg__mark" aria-hidden="true">
          J
        </span>
        <div className="hy-msg__body">
          <span className="hy-typing" role="status" aria-label={t("typing")}>
            <i />
            <i />
            <i />
          </span>
          {turn.activity ? (
            <p className="hy-meta" data-testid="activity">
              {activityLine(t, turn.activity)}
            </p>
          ) : null}
        </div>
      </div>
    )
  }
  const text =
    turn.state === "answered" || turn.state === "expired"
      ? (turn.reply?.text ?? "")
      : turn.state === "refused"
        ? refusedLine(t, turn.category)
        : t("turnErased")
  return (
    <div className="hy-msg" data-state={turn.state}>
      <span className="hy-msg__mark" aria-hidden="true">
        J
      </span>
      <div className="hy-msg__body">
        <p className={`break-words whitespace-pre-wrap${turn.state === "answered" ? "" : " text-ink-muted"}`}>
          <bdi>{text}</bdi>
        </p>
        {turn.state === "answered" && turn.reply && turn.reply.citations.length > 0 ? (
          <ul className="hy-row gap-2" aria-label={t("citations")}>
            {turn.reply.citations.map((citation, index) => (
              <li key={index}>
                {citation.kind === "task" && citation.task_id ? (
                  <a
                    href={hrefFor("tasks", citation.task_id)}
                    className="hy-meta inline-flex min-h-11 items-center rounded-md border border-line px-2.5 text-ink underline decoration-[color-mix(in_srgb,currentColor_35%,transparent)] underline-offset-4 md:min-h-8"
                  >
                    <Text value={citation.label} />
                  </a>
                ) : (
                  <span className="hy-meta inline-flex min-h-8 items-center rounded-md border border-dashed border-line px-2.5">
                    <Text value={citation.label} />
                  </span>
                )}
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  )
}

function Asked({ turn }: { turn: Turn }) {
  const { t, language, zone } = useI18n()
  return (
    <div className="hy-stack gap-1">
      <div className="hy-msg hy-msg--user">
        <div className="hy-msg__body break-words whitespace-pre-wrap">
          {turn.question === null ? <span className="text-ink-muted">{t("turnErased")}</span> : <bdi>{turn.question}</bdi>}
        </div>
      </div>
      <p className="hy-meta text-right">
        {turn.interface === "telegram" ? `${t("fromTelegram")} · ` : turn.interface === "terminal" ? `${t("fromTerminal")} · ` : ""}
        {formatInstant(turn.asked_at, zone, language)}
      </p>
    </div>
  )
}

/** The chat (Hyaline OwnerChat): the owner-wide conversation from all three interfaces, the
 * composer, and the answer John writes. Nothing is stored in the browser. */
export function ChatScreen() {
  const { t, language } = useI18n()
  const { features } = useFeatures()
  const chat = useChat()
  const { confirmations, tasks } = useApp()
  const on = features.chat === "on"
  const page = useResource<TurnsPage>(on ? "/chat/turns?limit=20" : null)
  const [earlier, setEarlier] = useState<{ turns: Turn[]; more: boolean } | null>(null)
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [earlierFailed, setEarlierFailed] = useState(false)
  const [text, setText] = useState("")
  const box = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    if (chat.focusRequested && box.current) {
      box.current.focus()
      chat.clearFocus()
    }
  }, [chat, chat.focusRequested, on])

  const turns = merge([earlier?.turns ?? [], page.data?.turns ?? [], chat.turns])
  const more = earlier ? earlier.more : (page.data?.more ?? false)

  const showEarlier = async () => {
    const oldest = turns[0]
    if (!oldest || loadingEarlier) return
    setLoadingEarlier(true)
    setEarlierFailed(false)
    try {
      const older = await history(oldest.turn_id)
      setEarlier((now) => ({ turns: [...older.turns, ...(now?.turns ?? [])], more: older.more }))
    } catch {
      setEarlierFailed(true)
    } finally {
      setLoadingEarlier(false)
    }
  }

  const submit = async (event?: FormEvent) => {
    event?.preventDefault()
    if (!on || chat.sending || text.trim() === "") return
    if (await chat.send(text, "chat")) setText("")
  }
  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      void submit()
    }
  }

  const chips: Key[] = ["chipToday", "chipNext", "chipDid"]
  const first = tasks.data?.tasks[0]
  const note = "chat-waiting-note"

  return (
    <section className="hy-glass hy-glass--card john-chat flex flex-col overflow-clip" aria-label={t("chatTitle")}>
      <header className="hy-cell border-b border-line px-4 py-2.5">
        <span className="hy-msg__mark" aria-hidden="true">
          J
        </span>
        <div className="hy-grow min-w-0">
          <p className="hy-label" translate="no">
            {t("appName")}
          </p>
          <p className="hy-meta">{on ? t("chatReady") : t("chatStatus")}</p>
        </div>
      </header>
      <div
        className="hy-thread min-h-0 flex-1 gap-5 overflow-y-auto overscroll-contain px-4 py-5 md:px-6 [&>*]:mx-auto [&>*]:w-full [&>*]:max-w-3xl"
        role="log"
        aria-live="polite"
        aria-label={t("chatThread")}
      >
        {!on ? (
          <div className="grid flex-1 place-items-center">
            <Waiting feature="chat" id={note} className="max-w-lg" />
          </div>
        ) : (
          <>
            {more ? (
              <div className="flex justify-center">
                <button type="button" className="hy-btn hy-btn--sm min-h-12 md:min-h-9" disabled={loadingEarlier} onClick={() => void showEarlier()}>
                  {t("showEarlier")}
                </button>
              </div>
            ) : null}
            {earlierFailed ? (
              <p className="hy-meta text-center" role="status">
                {t("errorPartial")}
              </p>
            ) : null}
            {page.status === "error" && turns.length === 0 ? (
              <p className="hy-secondary text-center" role="status">
                {t("errorBody")}
              </p>
            ) : null}
            {turns.length === 0 && page.status === "ready" && chat.local.length === 0 ? (
              <p className="hy-secondary text-center">{t("chatEmpty")}</p>
            ) : null}
            {turns.map((turn) => (
              <div key={turn.turn_id} className="hy-stack gap-3" data-testid="turn" data-turn={turn.turn_id}>
                <Asked turn={turn} />
                <Reply turn={turn} />
              </div>
            ))}
            {chat.local.map((entry) => {
              const held = entry.heldId ? confirmations.data?.items.find((i) => i.id === entry.heldId) : undefined
              return (
                <div key={entry.id} className="hy-stack gap-3" data-testid="local-entry">
                  <div className="hy-msg hy-msg--user">
                    <div className="hy-msg__body break-words whitespace-pre-wrap">
                      <bdi>{entry.text}</bdi>
                    </div>
                  </div>
                  <div className="hy-msg">
                    <span className="hy-msg__mark" aria-hidden="true">
                      J
                    </span>
                    <div className="hy-msg__body">
                      <p className={`break-words whitespace-pre-wrap${entry.executed ? "" : " text-ink-muted"}`}>
                        <bdi>{entry.reply}</bdi>
                      </p>
                      {held ? <ConfirmationCard item={held} /> : null}
                    </div>
                  </div>
                </div>
              )
            })}
          </>
        )}
      </div>
      <div className="hy-stack gap-2 border-t border-line p-3 md:px-6 [&>*]:mx-auto [&>*]:w-full [&>*]:max-w-3xl">
        <div className="flex gap-2 overflow-x-auto pb-0.5 md:flex-wrap md:overflow-visible" role="group" aria-label={t("chatSuggestions")}>
          {chips.map((key) => (
            <button
              key={key}
              type="button"
              className="hy-chip min-h-12 shrink-0 md:min-h-9"
              disabled={!on || chat.sending}
              aria-describedby={on ? undefined : note}
              onClick={() => void chat.send(t(key), "chip")}
            >
              {t(key)}
            </button>
          ))}
        </div>
        {chat.notice?.kind === "commands" ? (
          <Waiting feature="commands" handle={first?.handle} />
        ) : chat.notice ? (
          <p className="hy-banner hy-banner--warning" role="alert">
            <span className="hy-banner__body">{chat.notice.text}</span>
            {chat.notice.retryable ? (
              <button
                type="button"
                className="hy-btn hy-btn--sm"
                onClick={() => void chat.retry().then((ok) => ok && setText(""))}
              >
                {t("retry")}
              </button>
            ) : null}
          </p>
        ) : null}
        <form className="hy-glass hy-glass--2 hy-composer rounded-xl p-2" onSubmit={(event) => void submit(event)}>
          <div className="hy-composer__bar">
            <textarea
              ref={box}
              aria-label={t("chatInput")}
              placeholder={t("chatPlaceholder")}
              rows={1}
              maxLength={MAX_LINE}
              lang={language}
              value={text}
              disabled={!on}
              aria-describedby={on ? undefined : note}
              className="min-h-12 flex-1"
              autoComplete="off"
              onChange={(event) => setText(event.target.value)}
              onKeyDown={onKey}
            />
            <Tip label={t("send")} align="end">
              <button
                type="submit"
                className="hy-btn hy-btn--primary hy-btn--icon size-12"
                disabled={!on || chat.sending || text.trim() === ""}
                aria-describedby={on ? undefined : note}
                aria-label={t("send")}
              >
                <Send aria-hidden="true" />
              </button>
            </Tip>
          </div>
        </form>
      </div>
    </section>
  )
}
