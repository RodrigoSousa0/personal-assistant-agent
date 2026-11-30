import { Brain, MessageCircle, Pin, Search } from "lucide-react"
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react"
import type { Memory, MemoryNote } from "@/api/types"
import { command } from "@/api/harness"
import { useResource } from "@/api/useResource"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, EmptyState, SectionTitle, Text } from "@/components/ui"
import { useI18n } from "@/i18n"
import { formatInstant } from "@/lib/format"
import { hrefFor } from "@/lib/route"
import { useActions } from "@/state/actions"
import { useChat } from "@/state/chat"

const small = "hy-btn hy-btn--sm min-h-12 min-w-12 md:min-h-9 md:min-w-0"

/**
 * Forget, asked once in place: the question names what happens and that it cannot be undone, the
 * destructive button says what it forgets, Cancel has the focus (the safe default) and Escape is
 * Cancel. The note itself is the row's title right above, so the question never loses its subject.
 */
function ForgetAsk(props: { onForget: () => void; onCancel: () => void; disabled: boolean }) {
  const { t } = useI18n()
  const cancel = useRef<HTMLButtonElement>(null)
  useEffect(() => cancel.current?.focus(), [])
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.stopPropagation()
      props.onCancel()
    }
  }
  return (
    <div className="hy-stack john-note w-full gap-2 rounded-lg p-3" role="group" aria-label={t("forgetAsk")} onKeyDown={onKey}>
      <p className="hy-label">{t("forgetAsk")}</p>
      <p className="hy-meta">{t("forgetBody")}</p>
      <div className="hy-row gap-2">
        <button type="button" className={`${small} hy-btn--danger`} disabled={props.disabled} onClick={props.onForget}>
          {t("forgetNote")}
        </button>
        <button ref={cancel} type="button" className={small} onClick={props.onCancel}>
          {t("cancel")}
        </button>
      </div>
    </div>
  )
}

function NoteRow({ note, hintId }: { note: MemoryNote; hintId: string }) {
  const { t, language, zone } = useI18n()
  const actions = useActions()
  const [asking, setAsking] = useState(false)
  const forgetRef = useRef<HTMLButtonElement>(null)
  const disabled = !actions.enabled || actions.busy
  const hint = actions.waiting ? hintId : undefined
  const cancel = () => {
    setAsking(false)
    // Focus goes back to the control that asked, as it does when an overlay closes.
    requestAnimationFrame(() => forgetRef.current?.focus())
  }
  return (
    <li className="hy-list__row flex-wrap items-center gap-x-4 gap-y-2 md:px-5" data-testid="note">
      <div className="hy-stack min-w-0 flex-1 basis-56 gap-1">
        <p className="john-row__title">
          <Text value={note.text} />
        </p>
        <p className="hy-meta flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>{note.source === "owner" ? t("youSaid") : t("johnNoted")}</span>
          <span aria-hidden="true">·</span>
          <span>
            {note.last_used_at
              ? t("lastUsed", { when: formatInstant(note.last_used_at, zone, language) })
              : t("neverUsed")}
          </span>
          {note.pinned ? (
            <span className="inline-flex items-center gap-1 text-ink">
              <Pin aria-hidden="true" className="size-3.5" />
              {t("pinned")}
            </span>
          ) : null}
        </p>
      </div>
      {actions.lan ? null : asking ? (
        <ForgetAsk
          disabled={disabled}
          onCancel={cancel}
          onForget={() => {
            setAsking(false)
            void actions.run(command.memoryForget(note.id))
          }}
        />
      ) : (
        <div className="hy-row gap-2">
          <button
            type="button"
            className={small}
            disabled={disabled}
            aria-describedby={hint}
            onClick={() => void actions.run(note.pinned ? command.memoryUnpin(note.id) : command.memoryPin(note.id))}
          >
            {note.pinned ? t("unpin") : t("pin")}
          </button>
          <button
            ref={forgetRef}
            type="button"
            className={small}
            disabled={disabled}
            aria-describedby={hint}
            onClick={() => setAsking(true)}
          >
            {t("forget")}
          </button>
        </div>
      )}
    </li>
  )
}

function Panel(props: { id: string; title: string; count?: number; children: ReactNode }) {
  return (
    <section className="hy-glass hy-glass--card john-panel" aria-labelledby={props.id}>
      <div className="px-4 pt-4 pb-3 md:px-5">
        <SectionTitle id={props.id} count={props.count}>
          {props.title}
        </SectionTitle>
      </div>
      {props.children}
    </section>
  )
}

function MemoryBody({ data }: { data: Memory }) {
  const { t, language, zone } = useI18n()
  const [query, setQuery] = useState("")
  const needle = query.trim().toLowerCase()
  const match = (text: string | null) => needle === "" || (text ?? "").toLowerCase().includes(needle)
  const about = data.notes.filter((n) => n.kind === "profile" && match(n.text))
  const remember = data.notes.filter((n) => n.kind !== "profile" && match(n.text))
  const skills = data.skills.filter((s) => match(s.name))
  const facts = data.facts.filter((f) => match(f.label))
  const nothing = about.length + remember.length + skills.length + facts.length === 0
  const note = "memory-actions-note"
  const actions = useActions()
  const chat = useChat()
  const turns =
    data.conversation_turns === 1 ? t("turnsReadOne") : t("turnsRead", { n: data.conversation_turns })

  return (
    <>
      <div className="hy-glass hy-glass--card hy-stack gap-3 p-4 md:p-5">
        <div className="hy-stack gap-1.5">
          <label className="hy-label text-ink-muted" htmlFor="memory-search">
            {t("memorySearch")}
          </label>
          <div className="hy-search">
            <Search aria-hidden="true" />
            <input
              id="memory-search"
              className="hy-input h-12 w-full md:h-11"
              type="search"
              placeholder={t("memorySearchHint")}
              autoComplete="off"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <p className="hy-meta">{turns}</p>
          <button
            type="button"
            className="hy-btn hy-btn--sm min-h-12 md:min-h-9"
            onClick={() => {
              chat.requestFocus()
              window.location.hash = hrefFor("chat")
            }}
          >
            <MessageCircle aria-hidden="true" />
            {t("tellJohn")}
          </button>
        </div>
        {actions.lan ? (
          <Waiting feature="lan" />
        ) : actions.waiting && data.notes[0] ? (
          <Waiting feature="memory" command={command.memoryForget(data.notes[0].id)} id={note} />
        ) : null}
      </div>

      {nothing && needle !== "" ? (
        <EmptyState icon={Search} title={t("noResultsTitle", { q: query.trim() })} body={t("noResultsBody")}>
          <button type="button" className="hy-btn min-h-12 md:min-h-10" onClick={() => setQuery("")}>
            {t("clearSearch")}
          </button>
        </EmptyState>
      ) : null}

      {about.length > 0 ? (
        <Panel id="mem-about" title={t("aboutYou")}>
          <ul className="hy-list">
            {about.map((n) => (
              <NoteRow key={n.id} note={n} hintId={note} />
            ))}
          </ul>
        </Panel>
      ) : null}
      {remember.length > 0 ? (
        <Panel id="mem-notes" title={t("thingsToRemember")}>
          <ul className="hy-list">
            {remember.map((n) => (
              <NoteRow key={n.id} note={n} hintId={note} />
            ))}
          </ul>
        </Panel>
      ) : null}
      {skills.length > 0 ? (
        <Panel id="mem-skills" title={t("skillsLearned")}>
          <ul className="hy-list">
            {skills.map((s) => (
              <li key={s.name} className="hy-list__row items-center md:px-5">
                <div className="hy-list__body">
                  <p className="font-mono text-sm text-ink" translate="no">
                    {s.name}
                  </p>
                  {s.learned_at ? (
                    <p className="hy-meta">{t("learned", { when: formatInstant(s.learned_at, zone, language) })}</p>
                  ) : null}
                </div>
                <Badge tone={s.state === "on" ? "positive" : undefined}>
                  {s.state === "on" ? t("skillOn") : s.state === "off" ? t("skillOff") : s.state}
                </Badge>
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}
      {facts.length > 0 ? (
        <Panel id="mem-facts" title={t("alsoRemembered")}>
          <dl className="hy-kv border-t border-line px-4 md:px-5">
            {facts.map((f) => (
              <div key={f.label} className="contents">
                <dt>{f.label}</dt>
                <dd className="hy-num font-mono">{f.count}</dd>
              </div>
            ))}
          </dl>
        </Panel>
      ) : null}
    </>
  )
}

export function MemoryScreen() {
  const { t } = useI18n()
  const chat = useChat()
  const resource = useResource<Memory>("/memory")
  return (
    <>
      <DataView
        resource={resource}
        isEmpty={(d) => d.notes.length + d.skills.length + d.facts.length === 0}
        empty={
          <EmptyState icon={Brain} title={t("memoryEmptyTitle")} body={t("memoryEmptyBody")}>
            <button
              type="button"
              className="hy-btn min-h-12 md:min-h-10"
              onClick={() => {
                chat.requestFocus()
                window.location.hash = hrefFor("chat")
              }}
            >
              <MessageCircle aria-hidden="true" />
              {t("tellJohn")}
            </button>
          </EmptyState>
        }
      >
        {(data) => <MemoryBody data={data} />}
      </DataView>
    </>
  )
}
