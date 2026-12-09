import { ArrowUp, ListChecks, Quote, TriangleAlert } from "lucide-react"
import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react"
import { history, isFinal } from "@/api/harness"
import type { Activity, Citation, Turn, TurnsPage } from "@/api/types"
import { useResource } from "@/api/useResource"
import { ChatControls, ChatOptionsToggle } from "@/components/ChatControls"
import { ConfirmationCard } from "@/components/ConfirmationCard"
import AITextLoading from "@/components/kokonutui/ai-text-loading"
import { Waiting } from "@/components/Waiting"
import { Details, InterfaceBadge, Text, Tip } from "@/components/ui"
import { useLayout } from "@/lib/layout"
import * as kit from "@/phone/ui"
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

// A phone's thread, on the kit: the owner's words in a filled bubble on the right, John's answer
// as plain text beside a small mark, sources as quiet chips.
const k = {
  bubble: "max-w-[85%] rounded-kit-lg rounded-br-kit-sm bg-kit-primary px-3.5 py-2 text-[16px] leading-snug text-kit-primary-fg break-words whitespace-pre-wrap",
  answer: "flex items-start gap-2.5",
  mark: "grid size-7 shrink-0 place-items-center rounded-full bg-kit-muted text-[14px] font-semibold text-kit-fg",
  cite: "inline-flex min-h-8 items-center gap-1.5 rounded-full bg-kit-muted px-3 text-[14px] text-kit-fg [&>svg]:size-3.5",
  meta: `text-[14px] ${kit.muted}`,
}

/** Identical citations are one chip with a count: a reply that read the calendar eight times shows
 * one "Google Calendar, 8 Nov ×8", not eight. Equal means the same kind, task and label. */
function groupCitations(citations: Citation[]): { citation: Citation; count: number }[] {
  const groups = new Map<string, { citation: Citation; count: number }>()
  for (const citation of citations) {
    const key = JSON.stringify([citation.kind, citation.task_id, citation.label])
    const found = groups.get(key)
    if (found) found.count += 1
    else groups.set(key, { citation, count: 1 })
  }
  return [...groups.values()]
}

/** The sources behind a reply, folded away until asked for: most replies need no proof on screen. */
function Sources({ citations, phone }: { citations: Citation[]; phone: boolean }) {
  const { t } = useI18n()
  const groups = groupCitations(citations)
  return (
    <details className="jc-details hy-meta" data-testid="sources">
      <summary>{t("chatSources", { n: groups.length })}</summary>
      <ul className="mt-1.5 flex flex-wrap gap-1.5" aria-label={t("citations")}>
        {groups.map(({ citation, count }, index) => (
          <li key={index}>
            {citation.kind === "task" && citation.task_id ? (
              <a href={hrefFor("tasks", citation.task_id)} className={phone ? k.cite : "jc-cite"}>
                <ListChecks aria-hidden="true" />
                <Text value={citation.label} />
                {count > 1 ? <span className="tabular-nums"> ×{count}</span> : null}
              </a>
            ) : (
              <span className={phone ? k.cite : "jc-cite"}>
                <Quote aria-hidden="true" />
                <Text value={citation.label} />
                {count > 1 ? <span className="tabular-nums"> ×{count}</span> : null}
              </span>
            )}
          </li>
        ))}
      </ul>
    </details>
  )
}

function Reply({ turn, earlierAhead }: { turn: Turn; earlierAhead: boolean }) {
  const { t } = useI18n()
  const { me } = useApp()
  const phone = useLayout() === "phone"
  if (turn.state === "queued") {
    // With the model down nothing is being written: the note under the activity line says why,
    // so the writing animation would contradict it.
    // A turn the worker has not picked up yet has no activity at all: it waits the same way.
    const waiting = turn.activity == null || turn.activity.stage === "waiting"
    const modelDown = !earlierAhead && waiting && me.data?.model === "unavailable"
    // Behind another question, one with no activity yet still says what it waits for.
    const activity = turn.activity ?? (earlierAhead ? { stage: "waiting" as const, tool: null, calls_used: null, calls_cap: null, seconds: null, since: null } : null)
    return (
      <div className={phone ? k.answer : "jc-answer"} data-testid="turn-queued">
        <span className={phone ? k.mark : "hy-msg__mark grid place-items-center"} aria-hidden="true">
          J
        </span>
        <div className="hy-stack min-w-0 gap-1">
          {/* BigBrainUI's AI text loading (KokonutUI, unchanged): one phrase with a letter wave, since
              the activity line under it already says what John is doing. Its own <output> is the
              one live region: this wrapper names the state but is not live, so it is read once. */}
          {modelDown ? null : (
            <span role="status" aria-label={t("typing")} aria-live="off" className="flex min-h-7 items-center">
              <AITextLoading
                texts={[t("typing")]}
                label={t("typing")}
                className={phone ? "justify-start text-[16px] font-normal text-kit-muted-fg dark:text-kit-muted-fg" : "justify-start text-[15px] font-normal text-ink-muted dark:text-ink-muted"}
              />
            </span>
          )}
          {activity ? (
            <p className={phone ? k.meta : "hy-meta hy-num"} data-testid="activity">
              {/* What John is doing, in words; steps and seconds are under Details once it answers. */}
              {activityLine(t, { ...activity, calls_used: null, calls_cap: null, seconds: null }, earlierAhead)}
            </p>
          ) : null}
          {/* Only the first turn in line can be waiting for the model itself. */}
          {!earlierAhead && waiting && me.data?.model && me.data.model !== "resident" ? (
            <p className={phone ? k.meta : "hy-meta"} role="status" data-testid="model-state" data-model={me.data.model}>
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
    <div className={phone ? k.answer : "jc-answer"} data-state={turn.state}>
      <span className={phone ? k.mark : "hy-msg__mark grid place-items-center"} aria-hidden="true">
        J
      </span>
      <div className="hy-stack min-w-0 gap-2.5">
        <p
          className={
            phone
              ? `pt-0.5 text-[16px] leading-6 break-words whitespace-pre-wrap ${turn.state === "answered" ? kit.strong : kit.muted}`
              : `break-words whitespace-pre-wrap${turn.state === "answered" ? " text-ink" : " text-ink-muted"}`
          }
        >
          <bdi>{text}</bdi>
        </p>
        {turn.state === "answered" && turn.reply && turn.reply.citations.length > 0 ? (
          <Sources citations={turn.reply.citations} phone={phone} />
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
  const phone = useLayout() === "phone"
  return (
    <div className={phone ? "flex flex-col gap-3" : "hy-stack gap-3"} data-testid="local-entry">
      <div className={phone ? `${k.bubble} self-end` : "jc-bubble break-words whitespace-pre-wrap"}>
        <bdi>{entry.text}</bdi>
      </div>
      <div className={phone ? k.answer : "jc-answer"}>
        <span className={phone ? k.mark : "hy-msg__mark grid place-items-center"} aria-hidden="true">
          J
        </span>
        <div className="hy-stack min-w-0 gap-3">
          <p className={phone ? `pt-0.5 text-[16px] leading-6 break-words whitespace-pre-wrap ${entry.executed ? kit.strong : kit.muted}` : `break-words whitespace-pre-wrap${entry.executed ? "" : " text-ink-muted"}`}>
            <bdi>{entry.heldId && !held && confirmations.data ? t("refAlreadyDecided") : entry.reply}</bdi>
          </p>
          {held ? <ConfirmationCard item={held} /> : null}
        </div>
      </div>
    </div>
  )
}

function Asked({ turn }: { turn: Turn }) {
  const { t, zone } = useI18n()
  const phone = useLayout() === "phone"
  return (
    <div className="flex flex-col items-end gap-1">
      <div className={phone ? k.bubble : "jc-bubble break-words whitespace-pre-wrap"}>
        {turn.question === null ? <span className="opacity-70">{t("turnErased")}</span> : <bdi>{turn.question}</bdi>}
      </div>
      <p className={phone ? `flex items-center gap-1.5 text-[12px] ${kit.muted}` : "jc-asked-meta"}>
        <InterfaceBadge
          iface={turn.interface}
          label={turn.interface === "telegram" ? t("fromTelegram") : turn.interface === "terminal" ? t("fromTerminal") : undefined}
        />
        <span>{formatInstant(turn.asked_at, zone)}</span>
      </p>
    </div>
  )
}

/** The chat (Hyaline OwnerChat): the owner-wide conversation from all three interfaces, the
 * composer, and the answer John writes. Nothing is stored in the browser. */
/** An empty thread opens on John itself, centred, like a messenger's first screen: who answers, then why it is quiet. */
function Welcome({ children }: { children: ReactNode }) {
  const { t } = useI18n()
  if (useLayout() === "phone")
    return (
      <div className="flex flex-col items-center gap-3 px-6 pt-16 pb-6 text-center">
        <span className="grid size-12 place-items-center rounded-full bg-kit-primary text-[18px] font-semibold text-kit-primary-fg" aria-hidden="true">
          J
        </span>
        <p className={`text-[17px] font-semibold ${kit.strong}`}>{t("chatWelcome")}</p>
        <div className={`text-[14px] ${kit.muted}`}>{children}</div>
      </div>
    )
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
  const phone = useLayout() === "phone"
  const { t } = useI18n()
  const { features } = useFeatures()
  const chat = useChat()
  const [options, setOptions] = useState(false)
  const menu = useId()
  const { confirmations, tasks } = useApp()
  const on = features.chat === "on"
  const page = useResource<TurnsPage>(on ? "/chat/turns?limit=20" : null)
  const [earlier, setEarlier] = useState<{ turns: Turn[]; more: boolean } | null>(null)
  useEffect(() => setEarlier(null), [chat.epoch])
  // The newest page read before a new conversation started still lists the old thread until the
  // re-read lands: neither show it nor page back from it.
  const epoch = useRef(chat.epoch)
  epoch.current = chat.epoch
  const [pageEpoch, setPageEpoch] = useState(chat.epoch)
  useEffect(() => setPageEpoch(epoch.current), [page.data])
  const latest = pageEpoch === chat.epoch ? (page.data ?? null) : null
  const latestRef = useRef(latest)
  latestRef.current = latest
  // The newest page is a sliding window: once earlier pages are loaded, keep every turn it has
  // listed, or the turns that slide out of it (more than a page arriving) leave a gap.
  useEffect(() => {
    if (latest) setEarlier((now) => (now ? { turns: merge([now.turns, latest.turns]), more: now.more } : now))
  }, [latest])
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

  const turns = merge([earlier?.turns ?? [], latest?.turns ?? [], chat.turns])
  // Commands and questions in the order the owner sent them.
  const when = (item: Turn | LocalEntry) => ("turn_id" in item ? item.asked_at : item.at)
  const thread = [...turns, ...chat.local].sort((a, b) => when(a).localeCompare(when(b)))
  const more = earlier ? earlier.more : (latest?.more ?? false)

  const showEarlier = async () => {
    const oldest = turns[0]
    if (!oldest || loadingEarlier) return
    const at = chat.epoch
    setLoadingEarlier(true)
    setEarlierFailed(false)
    try {
      const older = await history(oldest.turn_id)
      // A page asked for before a new conversation started belongs to the old one.
      if (epoch.current !== at) return
      setEarlier((now) => ({ turns: merge([older.turns, now?.turns ?? [], latestRef.current?.turns ?? []]), more: older.more }))
    } catch {
      setEarlierFailed(true)
    } finally {
      setLoadingEarlier(false)
    }
  }

  // The owner may type on while a line is sent: clear the box only if it still holds that line.
  const clearIf = (sent: string) => setText((now) => (now.trim() === sent.trim() ? "" : now))
  const submit = async (event?: FormEvent) => {
    event?.preventDefault()
    if (!on || chat.sending || text.trim() === "") return
    stick.current = true
    const sent = text
    if (await chat.send(sent, "chat")) clearIf(sent)
  }
  const retry = () => void chat.retry().then((sent) => sent !== null && clearIf(sent))
  // Height follows the text however it changed (typed, or cleared after a send).
  useLayoutEffect(() => {
    if (box.current) grow(box.current)
  }, [text])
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
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain [scrollbar-gutter:stable] [scrollbar-width:thin] [scrollbar-color:var(--line)_transparent] [mask-image:linear-gradient(to_bottom,transparent,#000_24px)]"
        onScroll={(event) => {
          const el = event.currentTarget
          near.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
        }}
        role="log"
        // Only new turns are read out, never the whole thread again on a poll.
        aria-live="polite"
        aria-relevant="additions"
        aria-label={t("chatThread")}
        // Focusable so a keyboard can scroll the thread.
        tabIndex={0}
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
                  <button type="button" className={phone ? `h-11 rounded-full bg-kit-muted px-4 text-[14px] font-medium transition-colors active:bg-kit-border disabled:opacity-40 ${kit.strong}` : "hy-btn hy-btn--sm min-h-12 lg:min-h-8"} disabled={loadingEarlier} onClick={() => void showEarlier()}>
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
        <ChatControls answering={turns.some((turn) => !isFinal(turn.state))} open={options} onClose={() => setOptions(false)} menu={menu} />
        {chat.notice?.kind === "commands" ? (
          <Waiting feature="commands" handle={first?.handle} />
        ) : chat.notice && phone ? (
          <kit.Note icon={TriangleAlert} tone="warning" role="alert">
            <span className="flex flex-wrap items-center gap-2">
              {chat.notice.text}
              {chat.notice.retryable ? (
                <button type="button" className={kit.btn.secondary} onClick={retry}>
                  {t("retry")}
                </button>
              ) : null}
            </span>
          </kit.Note>
        ) : chat.notice ? (
          <p className="hy-banner hy-banner--warning" role="alert">
            <span className="hy-banner__body">{chat.notice.text}</span>
            {chat.notice.retryable ? (
              <button type="button" className="hy-btn hy-btn--sm" onClick={retry}>
                {t("retry")}
              </button>
            ) : null}
          </p>
        ) : null}
        {/* KokonutUI AI composer: suggestions in a quiet frame, the field on the card inside it. */}
        <div className={phone ? "flex flex-col gap-2" : "jc-composer-tray"}>
          <div className={phone ? "-mx-4 flex gap-2 overflow-x-auto px-4 [scrollbar-width:none]" : "jc-suggest"} role="group" aria-label={t("chatSuggestions")}>
            {chips.map((key) => (
              <button
                key={key}
                type="button"
                className={phone ? `h-11 shrink-0 rounded-full border border-kit-border bg-kit-card px-3.5 text-[14px] whitespace-nowrap transition-colors active:bg-kit-muted disabled:opacity-40 ${kit.strong}` : "shrink-0"}
                disabled={!on || chat.sending}
                aria-describedby={on ? undefined : note}
                onClick={() => {
                  stick.current = true
                  void chat.send(t(key), "chat")
                }}
              >
                {t(key)}
              </button>
            ))}
          </div>
          <form
            className={phone ? `${kit.card} flex items-end gap-1 rounded-kit-xl p-1.5 transition-colors focus-within:border-kit-ring` : "jc-composer"}
            data-composer=""
            onSubmit={(event) => void submit(event)}
          >
            {phone ? <ChatOptionsToggle open={options} onToggle={() => setOptions(!options)} menu={menu} /> : null}
            <textarea
              ref={box}
              aria-label={t("chatInput")}
              placeholder={t("chatPlaceholder")}
              rows={1}
              maxLength={MAX_LINE}
              value={text}
              disabled={!on}
              aria-describedby={on ? undefined : note}
              className={phone ? `min-h-11 flex-1 resize-none bg-transparent px-2 py-2.5 text-[16px] outline-none placeholder:text-kit-muted-fg ${kit.strong}` : "min-h-11 lg:min-h-12"}
              autoComplete="off"
              onChange={(event) => setText(event.target.value)}
              onKeyDown={onKey}
            />
            <div className={phone ? "contents" : "jc-composer__bar"}>
              {phone ? null : <ChatOptionsToggle open={options} onToggle={() => setOptions(!options)} menu={menu} />}
              <span className="hy-meta hidden md:inline">{t("composerHint")}</span>
              <Tip label={t("send")} shortcut="Enter" align="end" side="top">
                <button
                  type="submit"
                  className={phone ? "grid size-11 shrink-0 place-items-center rounded-full bg-kit-primary text-kit-primary-fg transition-transform active:scale-95 disabled:opacity-30 [&>svg]:size-4" : "hy-btn hy-btn--primary jc-send"}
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
