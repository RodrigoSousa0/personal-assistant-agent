import {
  Brain,
  CornerDownLeft,
  Ellipsis,
  ListChecks,
  LogOut,
  MessageCircle,
  MessageSquareText,
  Palette as PaletteIcon,
  RefreshCw,
  Search,
  ShieldCheck,
  StickyNote,
  Sun,
  type LucideIcon,
} from "lucide-react"
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react"
import type { Memory } from "@/api/types"
import { refreshAll, useResource } from "@/api/useResource"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { hrefFor, navigate, type Place } from "@/lib/route"
import { useChat } from "@/state/chat"
import { useFeatures } from "@/state/features"

interface Entry {
  id: string
  group: Key
  /** Shown and searched as text: titles and notes come from other people and are never markup. */
  label: string
  icon: LucideIcon
  run: () => void
}

const places: { place: Place; label: Key; icon: LucideIcon }[] = [
  { place: "today", label: "today", icon: Sun },
  { place: "chat", label: "chat", icon: MessageCircle },
  { place: "tasks", label: "tasks", icon: ListChecks },
  { place: "memory", label: "memory", icon: Brain },
  { place: "more", label: "more", icon: Ellipsis },
]

const LIMIT = 6

/**
 * Ctrl or Cmd + K (or the Search button): places, app commands, and what is loaded (tasks,
 * approvals, notes), filtered by substring. Free text is never read as a command: there is no
 * `/` line from here, so there is no Done or Snooze either (those are on the task itself). With no match and chat on, the text can be asked of John as a question.
 * A modal dialog: focus starts in the input, Tab stays inside, Escape closes and gives focus back
 * to what opened it.
 */
export function Palette(props: { onClose: () => void; opener: Element | null }) {
  const { t } = useI18n()
  const { tasks, inbox, theme, setTheme, signOut } = useApp()
  const { features } = useFeatures()
  const chat = useChat()
  const memory = useResource<Memory>("/memory")
  const [query, setQuery] = useState("")
  const [active, setActive] = useState(0)
  const dialog = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const listId = useId()
  const { onClose, opener } = props

  useEffect(() => {
    input.current?.focus()
    return () => {
      // An opener the chosen place took away cannot have the focus back: the page's main can.
      const restore = () => (opener instanceof HTMLElement && opener.isConnected ? opener : document.getElementById("main"))?.focus()
      restore()
      // A place change remounts the page after this cleanup: try again once it has.
      requestAnimationFrame(() => {
        if (document.activeElement === document.body) restore()
      })
    }
  }, [opener])

  const go = (hash: string) => {
    navigate(hash)
    onClose()
  }

  const entries: Entry[] = (() => {
    const needle = query.trim().toLowerCase()
    const match = (text: string | null) => needle !== "" && (text ?? "").toLowerCase().includes(needle)
    const base: Entry[] = [
      ...places
        .filter((p) => needle === "" || t(p.label).toLowerCase().includes(needle))
        .map((p): Entry => ({ id: `place-${p.place}`, group: "paletteGoTo", label: t(p.label), icon: p.icon, run: () => go(hrefFor(p.place)) })),
      ...(
        [
          { id: "theme", label: t("switchTheme"), icon: PaletteIcon, run: () => { setTheme(theme === "dusk" ? "day" : "dusk"); onClose() } },
          { id: "refresh", label: t("refresh"), icon: RefreshCw, run: () => { refreshAll(); onClose() } },
          { id: "signout", label: t("signOut"), icon: LogOut, run: () => { onClose(); void signOut() } },
        ] satisfies Omit<Entry, "group">[]
      )
        .filter((c) => needle === "" || c.label.toLowerCase().includes(needle))
        .map((c): Entry => ({ ...c, group: "paletteCommands" })),
    ]
    const found: Entry[] = []
    for (const task of (tasks.data?.tasks ?? []).filter((x) => match(x.title)).slice(0, LIMIT)) {
      found.push({ id: `task-${task.id}`, group: "paletteTasks", label: task.title ?? "", icon: ListChecks, run: () => go(hrefFor("tasks", task.id)) })
    }
    for (const approval of (inbox.data?.items ?? []).filter((x) => match(x.preview)).slice(0, LIMIT)) {
      found.push({ id: `approval-${approval.id}`, group: "paletteApprovals", label: approval.preview ?? "", icon: ShieldCheck, run: () => go(hrefFor("today")) })
    }
    for (const note of (memory.data?.notes ?? []).filter((x) => match(x.text)).slice(0, LIMIT)) {
      found.push({ id: `note-${note.id}`, group: "paletteNotes", label: note.text ?? "", icon: StickyNote, run: () => go(hrefFor("memory")) })
    }
    const all = [...base, ...found]
    // No match, chat on, and plain words: offer to ask John. A line that starts with `/` is a
    // command, and the palette never sends one.
    const text = query.trim()
    if (found.length + base.length === 0 && text !== "" && !text.startsWith("/") && features.chat === "on") {
      all.push({
        id: "ask",
        group: "paletteAsk",
        label: t("askJohn", { text }),
        icon: MessageSquareText,
        run: () => {
          void chat.send(text, "palette")
          go(hrefFor("chat"))
        },
      })
    }
    return all
  })()

  const current = Math.min(active, Math.max(0, entries.length - 1))

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault()
      onClose()
    } else if (event.key === "Tab") {
      const focusable = Array.from(dialog.current?.querySelectorAll<HTMLElement>("input, button") ?? [])
      if (focusable.length === 0) return
      const first = focusable[0] as HTMLElement
      const last = focusable[focusable.length - 1] as HTMLElement
      const here = document.activeElement
      if (event.shiftKey && here === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && here === last) {
        event.preventDefault()
        first.focus()
      }
    }
  }
  const onInputKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (entries.length === 0) return
    if (event.key === "ArrowDown") {
      event.preventDefault()
      setActive((current + 1) % entries.length)
    } else if (event.key === "ArrowUp") {
      event.preventDefault()
      setActive((current - 1 + entries.length) % entries.length)
    } else if (event.key === "Enter" && !event.nativeEvent.isComposing) {
      event.preventDefault()
      entries[current]?.run()
    }
  }

  let lastGroup: Key | null = null
  return (
    <div className="hy-scrim items-start pt-[12vh]" onMouseDown={onClose}>
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-label={t("paletteTitle")}
        className="hy-glass hy-glass--3 hy-cmd"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={onKeyDown}
      >
        <div className="hy-cmd__search">
          <Search aria-hidden="true" />
          <input
            ref={input}
            role="combobox"
            aria-expanded="true"
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={entries[current] ? `${listId}-${entries[current].id}` : undefined}
            aria-label={t("paletteInput")}
            placeholder={t("paletteInput")}
            autoComplete="off"
            spellCheck={false}
            value={query}
            onChange={(event) => {
              setQuery(event.target.value)
              setActive(0)
            }}
            onKeyDown={onInputKey}
          />
          <button type="button" className="hy-btn hy-btn--ghost hy-btn--sm min-h-11 lg:min-h-8" onClick={onClose}>
            {t("close")}
          </button>
        </div>
        <ul id={listId} role="listbox" aria-label={t("paletteTitle")} className="hy-cmd__list">
          {entries.length === 0 ? (
            <li role="presentation" className="hy-cmd__group">
              {t("noResultsPalette")}
            </li>
          ) : null}
          {entries.map((entry, index) => {
            const heading = entry.group !== lastGroup
            lastGroup = entry.group
            const Icon = entry.icon
            return (
              <li key={entry.id} role="presentation" className="contents">
                {heading ? <span className="hy-cmd__group">{t(entry.group)}</span> : null}
                <span
                  id={`${listId}-${entry.id}`}
                  role="option"
                  aria-selected={index === current}
                  className="hy-cmd__item"
                  onMouseMove={() => setActive(index)}
                  onClick={entry.run}
                >
                  <Icon aria-hidden="true" />
                  <span className="min-w-0 truncate">{entry.label}</span>
                  {index === current ? <CornerDownLeft aria-hidden="true" className="ml-auto" /> : null}
                </span>
              </li>
            )
          })}
        </ul>
        <p className="sr-only" role="status" aria-live="polite">
          {entries.length === 0 ? t("noResultsTitle", { q: query.trim() }) : entries.length === 1 ? t("paletteResultOne") : t("paletteResults", { n: entries.length })}
        </p>
        <div className="hy-cmd__foot">
          <span>{t("paletteHelp")}</span>
        </div>
      </div>
    </div>
  )
}
