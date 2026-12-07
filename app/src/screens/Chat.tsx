import { ArrowUp, ListChecks, Quote } from "lucide-react"
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react"
import { history, isFinal } from "@/api/harness"
import type { Activity, Turn, TurnsPage } from "@/api/types"
import { useResource } from "@/api/useResource"
import { ChatControls } from "@/components/ChatControls"
import { ConfirmationCard } from "@/components/ConfirmationCard"
import { Waiting } from "@/components/Waiting"
import { Details, InterfaceBadge, Text, Tip } from "@/components/ui"
import { useI18n, type Key, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatInstant } from "@/lib/format"
import { lookup } from "@/lib/lookup"
import { unreachableKey } from "@/lib/reach"
import { budgetLine } from "@/lib/proof"
import { hrefFor } from "@/lib/route"
import { MAX_LINE, refusedLine, useChat, type LocalEntry } from "@/state/chat"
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
export function activityLine(t: T, activity: Activity, earlierAhead = true): string {
  const stage =
    activity.stage === "waiting"
      ? t(earlierAhead ? "actWaiting" : "actStarting")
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
export function merge(lists: Turn[][]): Turn[] {
  const byId = new Map<string, Turn>()
  for (const turn of lists.flat()) {
    const have = byId.get(turn.turn_id)
    // Erased beats every other state: "Show earlier" pages are never re-read, so a turn loaded
    // before /forget chat would otherwise stay readable.
    if (have?.state === "erased") continue
    if (have === undefined || turn.state === "erased" || (isFinal(turn.state) && !isFinal(have.state)) || (isFinal(turn.state) === isFinal(have.state) && turn.activity)) {
      byId.set(turn.turn_id, turn)
    }
  }
  return [...byId.values()].sort(byTime)
}

function Reply({ turn, earlierAhead }: { turn: Turn; earlierAhead: boolean }) {
  const { t } = useI18n()
  const { me } = useApp()
  if (turn.state === "queued") {
    return (
      <div className="jc-answer" data-testid="turn-queued">
        <span className="hy-msg__mark grid place-items-center" aria-hidden="true">
          J
        </span>
        <div className="hy-stack min-w-0 gap-1">
          <span className="hy-typing" role="status" aria-label={t("typing")}>
            <i />
            <i />
            <i />
          </span>
          {turn.activity ? (
            <p className="hy-meta hy-num" data-testid="activity">
              {/* What John is doing, in words; steps and seconds are under Details once it answers. */}
              {activityLine(t, { ...turn.activity, calls_used: null, calls_cap: null, seconds: null }, earlierAhead)}
            </p>
          ) : null}
          {/* Only the first turn in line can be waiting for the model itself. */}
          {!earlierAhead && turn.activity?.stage === "waiting" && me.data?.model && me.data.model !== "resident" ? (
            <p className="hy-meta" role="status" data-testid="model-state" data-model={me.data.model}>
              {t(me.data.model === "unavailable" ? "modelDown" : "modelLoading")}
            </p>
          ) : null}
        </div>
      </div>
    )
  }
  const text =
    turn.state === "answered" || turn.state === "expired" || turn.state === "stopped"
      ? (turn.reply?.text ?? "")
      : turn.state === "refused"
        ? refusedLine(t, turn.category)
        : t("turnErased")
  return (
    <div className="jc-answer" data-state={turn.state}>
      <span className="hy-msg__mark grid place-items-center" aria-hidden="true">
        J
      </span>
      <div className="hy-stack min-w-0 gap-2.5">
        <p className={`break-words whitespace-pre-wrap${turn.state === "answered" ? " text-ink" : " text-ink-muted"}`}>
          <bdi>{text}</bdi>
        </p>
        {turn.state === "answered" && turn.reply && turn.reply.citations.length > 0 ? (
          <ul className="flex flex-wrap gap-1.5" aria-label={t("citations")}>
            {turn.reply.citations.map((citation, index) => (
              <li key={index}>
                {citation.kind === "task" && citation.task_id ? (
                  <a href={hrefFor("tasks", citation.task_id)} className="jc-cite">
                    <ListChecks aria-hidden="true" />
                    <Text value={citation.label} />
                  </a>
                ) : (
                  <span className="jc-cite">
                    <Quote aria-hidden="true" />
                    <Text value={citation.label} />
                  </span>
                )}
              </li>
            ))}
          </ul>
        ) : null}
        {turn.state === "answered" && turn.activity ? (
          <Details>
            <p className="hy-num" data-testid="budget-line">
              {/* shortcut: a turn carries no provider, so this is the provider John runs now; upgrade when the API returns one per turn. */}
              {budgetLine(t, turn.activity, me.data?.provider, me.data?.origin === "lan")}
            </p>
          </Details>
        ) : null}
      </div>
    </div>
  )
}

/** A command typed in the composer and the router's reply. Once the held change it made is decided
 * or expired, its card leaves the list; the line saying so stays. */
function LocalReply({ entry }: { entry: LocalEntry }) {
  const { t } = useI18n()
  const { confirmations } = useApp()
  const held = entry.heldId ? confirmations.data?.items.find((i) => i.id === entry.heldId) : undefined
  return (
    <div className="hy-stack gap-3" data-testid="local-entry">
      <div className="jc-bubble break-words whitespace-pre-wrap">
        <bdi>{entry.text}</bdi>
      </div>
      <div className="jc-answer">
        <span className="hy-msg__mark grid place-items-center" aria-hidden="true">
          J
        </span>
        <div className="hy-stack min-w-0 gap-3">
          <p className={`break-words whitespace-pre-wrap${entry.executed ? "" : " text-ink-muted"}`}>
            <bdi>{entry.heldId && !held && confirmations.data ? t("refAlreadyDecided") : entry.reply}</bdi>
          </p>
          {held ? <ConfirmationCard item={held} /> : null}
        </div>
      </div>
    </div>
  )
}

function Asked({ turn }: { turn: Turn }) {
  const { t, language, zone } = useI18n()
  return (
    <div className="flex flex-col items-end gap-1">
      <div className="jc-bubble break-words whitespace-pre-wrap">
        {turn.question === null ? <span className="text-ink-muted">{t("turnErased")}</span> : <bdi>{turn.question}</bdi>}
      </div>
      <p className="jc-asked-meta">
        <InterfaceBadge
          iface={turn.interface}
          label={turn.interface === "telegram" ? t("fromTelegram") : turn.interface === "terminal" ? t("fromTerminal") : undefined}
        />
        <span>{formatInstant(turn.asked_at, zone, language)}</span>
      </p>
    </div>
  )
}

/** The chat (Hyaline OwnerChat): the owner-wide conversation from all three interfaces, the
 * composer, and the answer John writes. Nothing is stored in the browser. */
/** An empty thread opens on John itself, centred, like a messenger's first screen: who answers, then why it is quiet. */
function Welcome({ children }: { children: ReactNode }) {
  const { t } = useI18n()
  return (
    <div className="jc-welcome">
      <span className="john-mark jc-welcome__mark" aria-hidden="true">
        J
      </span>
      <p className="jc-welcome__title">{t("chatWelcome")}</p>
      {children}
    </div>
  )
}

export function ChatScreen() {
  const { t, language } = useI18n()
  const { features } = useFeatures()
  const chat = useChat()
  const { confirmations, tasks } = useApp()
  const on = features.chat === "on"
  const page = useResource<TurnsPage>(on ? "/chat/turns?limit=20" : null)
  const [earlier, setEarlier] = useState<{ turns: Turn[]; more: boolean } | null>(null)
  useEffect(() => setEarlier(null), [chat.epoch])
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [earlierFailed, setEarlierFailed] = useState(false)
  const [text, setText] = useState("")
  const box = useRef<HTMLTextAreaElement>(null)
  const log = useRef<HTMLDivElement>(null)
  // The thread follows the newest message while the owner is at (or near) the bottom, and always
  // after the owner sends; scrolled up to read, it stays where it is.
  const near = useRef(true)
  const stick = useRef(false)
  useLayoutEffect(() => {
    const el = log.current
    if (el && (near.current || stick.current)) {
      el.scrollTop = el.scrollHeight
      stick.current = false
    }
  })
  // The box itself changes height too (the phone keyboard and tab bar come and go).
  useEffect(() => {
    const el = log.current
    if (!el || typeof ResizeObserver === "undefined") return
    const keep = new ResizeObserver(() => {
      if (near.current) el.scrollTop = el.scrollHeight
    })
    keep.observe(el)
    return () => keep.disconnect()
  }, [])

  useEffect(() => {
    if (chat.focusRequested && box.current) {
      box.current.focus()
      chat.clearFocus()
    }
  }, [chat, chat.focusRequested, on])

  const turns = merge([earlier?.turns ?? [], page.data?.turns ?? [], chat.turns])
  // Commands and questions in the order the owner sent them.
  const when = (item: Turn | LocalEntry) => ("turn_id" in item ? item.asked_at : item.at)
  const thread = [...turns, ...chat.local].sort((a, b) => when(a).localeCompare(when(b)))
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
    stick.current = true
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
    <section className="john-chat jc-chat" aria-label={t("chatTitle")}>
      <div
        ref={log}
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
        onScroll={(event) => {
          const el = event.currentTarget
          near.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
        }}
        role="log"
        aria-live="polite"
        aria-label={t("chatThread")}
      >
        <div className="jc-thread mx-auto w-full max-w-3xl">
          {!on ? (
            <Welcome>
              <Waiting feature="chat" id={note} className="max-w-lg" />
            </Welcome>
          ) : (
            <>
              {more ? (
                <div className="flex justify-center">
                  <button type="button" className="hy-btn hy-btn--sm min-h-12 md:min-h-8" disabled={loadingEarlier} onClick={() => void showEarlier()}>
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
                  {t(unreachableKey(page.error))}
                </p>
              ) : null}
              {turns.length === 0 && page.status === "ready" && chat.local.length === 0 ? (
                <Welcome>
                  <p className="hy-secondary">{t("chatEmpty")}</p>
                </Welcome>
              ) : null}
              {thread.map((item, index) =>
                "turn_id" in item ? (
                  <div key={item.turn_id} className="hy-stack gap-3" data-testid="turn" data-turn={item.turn_id}>
                    <Asked turn={item} />
                    <Reply turn={item} earlierAhead={thread.slice(0, index).some((x) => "turn_id" in x && !isFinal(x.state))} />
                  </div>
                ) : (
                  <LocalReply key={item.id} entry={item} />
                ),
              )}
            </>
          )}
        </div>
      </div>
      <div className="hy-stack mx-auto w-full max-w-3xl gap-2 pt-2">
        <ChatControls answering={turns.some((turn) => !isFinal(turn.state))} />
        {chat.notice?.kind === "commands" ? (
          <Waiting feature="commands" handle={first?.handle} />
        ) : chat.notice ? (
          <p className="hy-banner hy-banner--warning" role="alert">
            <span className="hy-banner__body">{chat.notice.text}</span>
            {chat.notice.retryable ? (
              <button type="button" className="hy-btn hy-btn--sm" onClick={() => void chat.retry().then((ok) => ok && setText(""))}>
                {t("retry")}
              </button>
            ) : null}
          </p>
        ) : null}
        {/* KokonutUI AI composer: suggestions in a quiet frame, the field on the card inside it. */}
        <div className="jc-composer-tray">
          <div className="jc-suggest" role="group" aria-label={t("chatSuggestions")}>
            {chips.map((key) => (
              <button
                key={key}
                type="button"
                className="shrink-0"
                disabled={!on || chat.sending}
                aria-describedby={on ? undefined : note}
                onClick={() => {
                  stick.current = true
                  void chat.send(t(key), "chip")
                }}
              >
                {t(key)}
              </button>
            ))}
          </div>
          <form className="jc-composer" onSubmit={(event) => void submit(event)}>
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
              className="min-h-11 md:min-h-12"
              autoComplete="off"
              onChange={(event) => {
                setText(event.target.value)
                grow(event.target)
              }}
              onKeyDown={onKey}
            />
            <div className="jc-composer__bar">
              <span className="hy-meta hidden md:inline">{t("composerHint")}</span>
              <Tip label={t("send")} shortcut="Enter" align="end" side="top">
                <button
                  type="submit"
                  className="hy-btn hy-btn--primary jc-send"
                  disabled={!on || chat.sending || text.trim() === ""}
                  aria-describedby={on ? undefined : note}
                  aria-label={t("send")}
                  // Keep focus in the box on a touch press: a blur closes the phone keyboard, the
                  // page grows, the button moves away from the finger and the tap is lost.
                  onPointerDown={(event) => {
                    if (event.pointerType !== "mouse") event.preventDefault()
                  }}
                >
                  <ArrowUp aria-hidden="true" />
                </button>
              </Tip>
            </div>
          </form>
        </div>
      </div>
    </section>
  )
}

/** The composer grows with its text up to its max height (KokonutUI's auto-growing textarea). */
function grow(box: HTMLTextAreaElement) {
  box.style.height = "auto"
  box.style.height = `${Math.min(box.scrollHeight, 180)}px`
}
